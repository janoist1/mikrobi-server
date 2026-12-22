"""What a black-box observer knows about one endpoint, and what that endpoint may then send."""

from dataclasses import dataclass, field

from tests.pr_005.model import PARITY, RATE, Message

OTHER = {"D": "S", "S": "D"}
WAY = {"D": "up", "S": "down"}
OPENERS = {"wake_event", "notify", "listen_open"}
NEXT = ("idle", "listen", "sleep")


@dataclass
class View:
    """The conversation as one endpoint knows it, replayed from sent and accepted messages."""

    sid: str = ""
    frame: dict[str, int] = field(default_factory=dict)
    high: int = 0  # Last opened turn.
    turn: int = 0  # Active turn, or zero.
    opened: dict[str, int] = field(default_factory=lambda: {"up": 0, "down": 0})
    unacknowledged: set[str] = field(default_factory=set)  # Roles whose cancel is outstanding.
    closed: int = 0  # Latest turn that S has told D is over.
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
    opener: str = ""  # greeting, notice, or answer for a turn with an upload
    kind: str = ""  # Of the reply.
    role: str = ""  # Of the latest playback stream.
    spoke: bool = False  # The stream that carries the reply was heard.
    underruns: int = 0
    playback: int | None = None  # Latest accepted playback stream, also after a fence.
    # The phase that a cancel ended, or "?" once a late message may have moved it.
    interrupted: str = ""

    def retire(self) -> None:
        self.turn, self.phase, self.upload, self.mode, self.pre = 0, "idle", 0, "auto", 0
        self.packets = self.position = self.accepted = self.played = 0
        self.sealed = self.final_text = self.spoke = False
        self.opener = self.kind = self.role = ""
        self.underruns = 0

    def _stream(self, way: str, stream: int) -> None:
        self.opened[way] = stream
        self.packets = self.position = self.accepted = self.played = self.underruns = 0
        self.sealed = False

    def apply(self, sender: str, m: Message) -> None:
        kind = m["type"]
        if sender == "S" and kind in {"turn_end", "cancel", "cancelled"}:
            self.closed = max(self.closed, m["turn"])
        if kind in OPENERS and m["turn"] > self.high:
            self.turn = self.high = m["turn"]
            self.playback, self.opener, self.interrupted = None, "answer", ""
        match kind:
            case "wake_event":
                self.phase = "thinking" if m["greeting"] else "reserved"
                self.opener = "greeting" if m["greeting"] else "answer"
            case "notify":
                self.phase, self.opener = "thinking", "notice"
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
                self.phase, self.kind = "reply", m["kind"]
            case "media_begin":
                self._stream("down", m["stream"])
                self.phase, self.role, self.playback = "playing", m["role"], m["stream"]
            case "playout":
                self.accepted, self.played = m["accepted"], m["played"]
                self.underruns = m["underruns"]
                if m["drained"]:
                    self.phase = "reply"
                    self.spoke = self.role != "filler" and m["played"] > 0
            case "turn_end":
                self.retire()
            case "cancel":
                self.unacknowledged.add(sender)
                if m["turn"] == self.turn:
                    self.interrupted = self.interrupted or self.phase
                    self.retire()
            case "cancelled":
                self.unacknowledged.discard(OTHER[sender])
                self.acks.append((sender, m["turn"]))

    def settled(self) -> int:
        """Last turn the device may report as terminal when it resumes."""
        return self.high - (self.turn > 0 or "D" in self.unacknowledged)

    def endings(self) -> list[tuple[str, str]]:
        """TRN-5: each (outcome, next) that fits the turn so far, the usual one first."""
        silent = self.phase == "thinking" and self.upload > 0 and not self.final_text
        waiting = self.role in {"", "filler"}
        fits = {"ok": self.spoke, "empty": silent, "busy": waiting}
        fits["expired"] = waiting or self.spoke
        fits["failed"] = True
        pairs = [(o, following) for o, fit in fits.items() if fit for following in NEXT]
        never = {("empty", "sleep")}
        return [p for p in pairs if p not in never and (self.opener, p[1]) != ("notice", "listen")]

    def kinds(self) -> list[str]:
        return ["answer", "story"] if self.opener == "answer" else [self.opener]

    def roles(self) -> list[str]:
        """TRN-4: the roles that the next playback stream may have."""
        if self.role not in {"", "filler"}:
            return []
        return [self.kind, "filler"] if self.opener == "answer" else [self.kind]

    def is_stale(self, sender: str, m: Message) -> bool:
        """Whether a conforming receiver has to discard this message."""
        if m["type"] in {"cancel", "cancelled"}:
            return False
        if m["type"] == "media":
            way, live = WAY[sender], {"D": "capture", "S": "playing"}[sender]
            return m["stream"] != self.opened[way] or self.phase != live
        if m["type"] in OPENERS and m["turn"] == self.high + 1:
            return False
        if m["type"] in {"silence", "listen_close"} and sender == "D":
            return m["turn"] != self.turn or self.phase != "capture"
        return bool(m["turn"] != self.turn)

    def check_emission(self, role: str, m: Message) -> None:
        kind, turn = m["type"], m.get("turn", self.turn)
        if kind == "cancelled":
            assert turn == self.high and OTHER[role] in self.unacknowledged, "FEN-3: no cancel due"
            assert (role, turn) not in self.acks, "FEN-3: cancelled sent twice"
            report, latest = m.get("playback_stream"), self.playback if role == "D" else None
            assert report == latest, f"FEN-3: reported stream {report}, latest {latest}"
        elif kind in OPENERS and turn != self.turn:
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
            ending = m["outcome"], m["next"]
            fits = self.phase in {"thinking", "reply"} and ending in self.endings()
            assert fits, f"TRN-5: {ending} does not fit the {self.opener} turn"
        if kind == "listen_open":
            assert self.phase in {"idle", "reserved"}, "TRN-3: a second upload"
        if kind == "transcript":
            due = self.phase == "thinking" or (self.phase == "capture" and not m["final"])
            assert due and self.upload and not self.final_text, "TRN-3: transcript out of order"
        if kind == "reply_begin":
            assert self.phase == "thinking" and m["kind"] in self.kinds(), "TRN-3: reply"
        if kind == "media_begin":
            due = self.phase == "reply" and m["role"] in self.roles()
            assert due, f"TRN-4: {m['role']} after {self.role or 'nothing'}"
        if kind == "silence":
            assert self.phase == "capture" and not self.sealed, "MED-7: no open upload"
            assert m["sample"] == self.position >= self.pre, "MED-7: clock"
        if kind == "cue":
            assert self.phase == "playing", "TRN-4: cue without media to come"
        if kind == "playout":
            self._check_playout(m)

    def _check_playout(self, m: Message) -> None:
        frame = self.frame["down"]
        assert self.phase in {"playing", "draining"}, "MED-9: nothing plays"
        assert self.accepted <= m["accepted"] <= self.packets, "MED-9: accepted"
        prefix = min(m["accepted"] * frame, self.position)
        assert self.played <= m["played"] <= prefix, "MED-9: played"
        assert m["underruns"] >= self.underruns, "MED-9: underruns"
        waiting = m["accepted"] * frame - m["played"]
        assert m["queued_ms"] * RATE["down"] <= waiting * 1000, "MED-9: queued"
        whole = (m["accepted"], m["played"]) == (self.packets, self.position)
        done = self.phase == "draining" and whole and m["queued_ms"] == 0
        assert done or not m["drained"], "MED-9: drained before the end"

    def _check_end(self, role: str, m: Message) -> None:
        if m["type"] == "listen_close" and role == "S":
            counts = self.packets - self.sealed, self.position
            assert (m["packets"], m["samples"]) == counts, "CLO-2: not the accepted boundary"
            return
        extra = m["samples"] - self.position
        exact = 0 < extra < self.frame[WAY[role]] if self.sealed else extra == 0
        assert exact and m["packets"] == self.packets, "MED-8: end counts"
