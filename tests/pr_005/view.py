"""What a black-box observer knows about one endpoint, and what that endpoint may then send."""

from dataclasses import dataclass, field

from tests.pr_005.model import PARITY, Message

OTHER = {"D": "S", "S": "D"}
WAY = {"D": "up", "S": "down"}


@dataclass
class View:
    """The conversation as one endpoint knows it, replayed from sent and accepted messages."""

    sid: str = ""
    frame: dict[str, int] = field(default_factory=dict)
    high: int = 0  # Last opened turn.
    turn: int = 0  # Active turn, or zero.
    opened: dict[str, int] = field(default_factory=lambda: {"up": 0, "down": 0})
    unacknowledged: set[str] = field(default_factory=set)  # Roles whose cancel is outstanding.
    acks: list[tuple[str, int]] = field(default_factory=list)
    phase: str = "idle"
    upload: int = 0
    mode: str = "auto"
    pre: int = 0
    packets: int = 0  # Current or latest stream of the turn, capture first and then playback.
    position: int = 0
    sealed: bool = False
    accepted: int = 0
    played: int = 0
    final_text: bool = False
    attempted: bool = False  # A playback stream was opened in the turn.
    spoke: bool = False
    playback: tuple[int, int] | None = None  # Latest (stream, played), also after a fence.

    def retire(self) -> None:
        self.turn, self.phase, self.upload, self.mode, self.pre = 0, "idle", 0, "auto", 0
        self.packets = self.position = self.accepted = self.played = 0
        self.sealed = self.final_text = self.attempted = self.spoke = False

    def _stream(self, way: str, stream: int) -> None:
        self.opened[way] = stream
        self.packets = self.position = self.accepted = self.played = 0
        self.sealed = False

    def apply(self, sender: str, m: Message) -> None:
        kind = m["type"]
        if kind in {"wake_event", "listen_open"} and m["turn"] > self.high:
            self.turn = self.high = m["turn"]
            self.playback = None
        match kind:
            case "wake_event":
                self.phase = "thinking" if m["greeting"] else "reserved"
            case "listen_open":
                self._stream("up", m["stream"])
                self.phase, self.upload = "capture", m["stream"]
                self.mode, self.pre = m["mode"], m["pre_samples"]
            case "media":
                self.packets, self.sealed = self.packets + 1, m["final"]
                self.position += 0 if m["final"] else self.frame[WAY[sender]]
            case "silence":
                self.position += m["samples"]
            case "listen_close" | "media_end":
                self.phase = "thinking" if kind == "listen_close" else "draining"
                self.packets, self.position, self.sealed = m["packets"], m["samples"], False
            case "transcript":
                self.final_text = m["final"]
            case "reply_begin":
                self.phase = "reply"
            case "media_begin":
                self._stream("down", m["stream"])
                self.phase, self.attempted, self.playback = "playing", True, (m["stream"], 0)
            case "playout":
                self.accepted, self.played = m["accepted"], m["played"]
                self.playback = (m["stream"], m["played"])
                if m["drained"]:
                    self.phase, self.spoke = "reply", self.spoke or m["played"] > 0
            case "turn_end":
                self.retire()
            case "cancel":
                self.unacknowledged.add(sender)
                if m["turn"] == self.turn:
                    self.retire()
            case "cancelled":
                self.unacknowledged.discard(OTHER[sender])
                self.acks.append((sender, m["turn"]))

    def settled(self) -> int:
        """Last turn the device may report as terminal when it resumes."""
        return self.high - (self.turn > 0 or "D" in self.unacknowledged)

    def outcomes(self) -> list[str]:
        """TRN-5: the outcomes that fit the turn so far, the usual one first."""
        silent = self.phase == "thinking" and self.upload > 0 and not self.final_text
        fits = {"ok": self.spoke, "empty": silent, "busy": self.spoke or not self.attempted}
        return [*[outcome for outcome, fit in fits.items() if fit], "failed"]

    def is_stale(self, sender: str, m: Message) -> bool:
        """Whether a conforming receiver has to discard this message."""
        if m["type"] in {"cancel", "cancelled"}:
            return False
        if m["type"] == "media":
            way, live = WAY[sender], {"D": "capture", "S": "playing"}[sender]
            return m["stream"] != self.opened[way] or self.phase != live
        if m["type"] in {"wake_event", "listen_open"} and m["turn"] == self.high + 1:
            return False
        if m["type"] in {"silence", "listen_close"} and sender == "D":
            return m["turn"] != self.turn or self.phase != "capture"
        return bool(m["turn"] != self.turn)

    def check_emission(self, role: str, m: Message) -> None:
        kind, turn = m["type"], m.get("turn", self.turn)
        if kind == "cancelled":
            assert turn == self.high and OTHER[role] in self.unacknowledged, "FEN-3: no cancel due"
            assert (role, turn) not in self.acks, "FEN-3: cancelled sent twice"
            report = (m["playback_stream"], m["played"]) if "playback_stream" in m else None
            latest = self.playback if role == "D" else None
            assert report == latest, f"FEN-3: reported {report}, last playback {latest}"
        elif kind in {"wake_event", "listen_open"} and turn != self.turn:
            assert turn == self.high + 1, "IDS-1: turn IDs are consecutive and never reused"
            assert not self.turn and not self.unacknowledged, "TRN-2: previous turn unsettled"
        else:
            assert self.turn and turn == self.turn, f"FEN-1: {kind} for a retired turn"
        if kind in {"listen_open", "media_begin"}:
            way = WAY[role]
            expected = self.opened[way] + 2 if self.opened[way] else 2 - PARITY[way]
            assert m["stream"] == expected, "IDS-2: stream IDs are consecutive and never reused"
        if kind == "media":
            live = self.phase == {"D": "capture", "S": "playing"}[role]
            assert live and m["stream"] == self.opened[WAY[role]], "IDS-3: media without a stream"
            assert not self.sealed, "MED-6: media after a padded frame"
            assert (m["seq"], m["sample"]) == (self.packets, self.position), "MED-4: clock jump"
        if kind in {"listen_close", "media_end"}:
            self._check_end(role, m)
        if kind == "turn_end":
            fits = self.phase in {"thinking", "reply"} and m["outcome"] in self.outcomes()
            assert fits, f"TRN-5: {m['outcome']} does not fit the turn"
        if kind == "playout":
            assert self.accepted <= m["accepted"] <= self.packets, "MED-9: accepted"
            assert self.played <= m["played"] <= self.position, "MED-9: played"
            done = self.phase == "draining" and m["played"] == self.position
            assert done or not m["drained"], "MED-9: drained before the end"

    def _check_end(self, role: str, m: Message) -> None:
        if m["type"] == "listen_close" and role == "S":
            counts = self.packets - self.sealed, self.position
            assert (m["packets"], m["samples"]) == counts, "CLO-2: not the accepted boundary"
            return
        extra = m["samples"] - self.position
        exact = 0 < extra < self.frame[WAY[role]] if self.sealed else extra == 0
        assert exact and m["packets"] == self.packets, "MED-8: end counts"
