"""Drive a device and a server subject over delayed ordered channels and judge what they emit.

The harness never looks inside a subject. It replays the messages each side sent or accepted into a
`View` and derives from that view which local actions the lifecycle contract allows or forbids.
"""

from collections import deque
from dataclasses import dataclass, field
from typing import Protocol

from tests.pr_005.model import (
    PARITY,
    RATE,
    RESUME_WINDOW_MS,
    Do,
    Event,
    Message,
    Receive,
    Step,
)
from tests.pr_005.roles import Device, Server


class Subject(Protocol):
    """Everything a real implementation adapter must provide."""

    def step(self, event: Event, now_ms: int = 0) -> Step: ...


Tag = tuple[str, int]
Action = tuple[str, str, Message]  # (role, action, arguments)
OTHER = {"D": "S", "S": "D"}
WAY = {"D": "up", "S": "down"}
CALLBACKS: dict[str, Message] = {
    "text": {"final": True},
    "reply": {"kind": "answer"},
    "begin": {"role": "answer"},
    "pcm": {"valid": 1, "payload": "late"},
    "cue": {},
    "finish": {},
    "tool": {"call": "late"},
    "complete": {"outcome": "failed"},
    "endpoint": {"reason": "timeout"},
}

# One ordinary turn as (role, action, variant), used to bring random runs quickly to every phase.
# Variant 1 of a media action is the padded final frame.
TURN = [
    *[("D", "listen", 0), ("D", "frame", 0), ("D", "frame", 1), ("D", "stop", 0)],
    *[("S", "text", 0), ("S", "reply", 0), ("S", "begin", 0), ("S", "pcm", 0), ("S", "pcm", 1)],
    *[("D", "render", 0), ("S", "finish", 0), ("D", "render", 0), ("S", "complete", 0)],
]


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
    spoke: bool = False

    def retire(self) -> None:
        self.turn, self.phase, self.upload, self.mode, self.pre = 0, "idle", 0, "auto", 0
        self.packets = self.position = self.accepted = self.played = 0
        self.sealed = self.final_text = self.spoke = False

    def _stream(self, way: str, stream: int) -> None:
        self.opened[way] = stream
        self.packets = self.position = self.accepted = self.played = 0
        self.sealed = False

    def apply(self, sender: str, m: Message) -> None:
        kind = m["type"]
        if kind in {"wake_event", "listen_open"} and m["turn"] > self.high:
            self.turn = self.high = m["turn"]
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
                self.phase = "playing"
            case "playout":
                self.accepted, self.played = m["accepted"], m["played"]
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


@dataclass
class World:
    device: Subject = field(default_factory=Device)
    server: Subject = field(default_factory=Server)

    def __post_init__(self) -> None:
        self.now = 0
        self.serial = 0
        self.views = {"D": View(), "S": View()}
        self.wire: dict[str, deque[Message]] = {"D": deque(), "S": deque()}  # Keyed by sender.
        self.speaker = "idle"
        self.heard: dict[Tag, int] = {}
        self.tags: list[Tag] = []
        self.known: list[Tag] = []  # Settled turns the device believes the server remembers.
        self.sids: list[str] = []
        self.reached: set[str] = set()  # Situations this run went through.
        self._handshake("owner")

    # Local actions

    def allowed(self, role: str) -> list[Action]:
        view = self.views[role]
        return self._device_actions(view) if role == "D" else self._server_actions(view)

    def _device_actions(self, v: View) -> list[Action]:
        actions: list[tuple[str, Message]] = []
        frame = v.frame["up"]
        if not v.turn and not v.unacknowledged:
            actions += [("wake", {"greeting": True}), ("wake", {"greeting": False})]
        if self.speaker == "idle" and (actions or v.phase == "reserved"):
            actions += [("listen", {"mode": "auto", "pre": 0})]
            actions += [("listen", {"mode": "manual", "pre": frame})]
        if v.phase == "capture":
            if not v.sealed:
                media = {"payload": self._payload()}
                actions += [("frame", {"valid": frame, **media}), ("frame", {"valid": 1, **media})]
                if v.position >= v.pre:
                    actions.append(("silence", {"samples": frame}))
            if v.position + v.sealed >= v.pre:
                actions.append(("stop", {"reason": "stop"}))
        if v.phase == "draining" or (v.phase == "playing" and v.played < v.position):
            tag = {"sid": v.sid, "turn": v.turn, "stream": v.opened["down"]}
            actions.append(("render", tag))
        if self.speaker == "tail":
            actions.append(("tail_clear", {}))
        return [("D", name, args) for name, args in actions]

    def _server_actions(self, v: View) -> list[Action]:
        actions: list[tuple[str, Message]] = []
        text = v.upload and not v.final_text
        if v.phase == "capture":
            actions.append(("endpoint", {"reason": "timeout"}))
            if v.mode == "auto":
                actions.append(("endpoint", {"reason": "endpoint"}))
            if text:
                actions.append(("text", {"final": False}))
        if v.phase == "thinking":
            actions.append(("reply", {"kind": "answer"}))
            if text:
                actions.append(("text", {"final": True}))
        if v.phase == "reply":
            actions.append(("begin", {"role": "answer"}))
        if v.phase in {"thinking", "reply"}:
            actions.append(("complete", {"outcome": "ok" if v.spoke else "empty"}))
        if v.phase == "playing":
            actions += [("finish", {}), ("cue", {})]
            if not v.sealed:
                full = {"valid": v.frame["down"], "payload": self._payload()}
                actions += [("pcm", full), ("pcm", {**full, "valid": 1})]
        if v.turn:
            actions.append(("tool", {"call": f"c{self.serial}"}))
        tag = {"sid": v.sid, "turn": v.turn}
        return [("S", name, tag | args) for name, args in actions]

    def early_starts(self) -> list[Action]:
        """Device starts that the phase, an unsettled turn or the speaker tail rules out."""
        starts: list[Action] = [
            ("D", "listen", {"mode": "auto", "pre": 0}),
            ("D", "wake", {"greeting": False}),
        ]
        return self._illegal(starts)

    def late_callbacks(self) -> list[Action]:
        """Callbacks for recent turns, of this session and earlier ones, that are out of phase."""
        late: list[Action] = []
        for sid, turn in self.tags[-4:]:
            tag = {"sid": sid, "turn": turn}
            late += [("S", name, tag | args) for name, args in CALLBACKS.items()]
            late.append(("D", "render", tag | {"stream": self.views["D"].opened["down"]}))
        return self._illegal(late)

    def _illegal(self, actions: list[Action]) -> list[Action]:
        legal = {self._identity(action) for role in "DS" for action in self.allowed(role)}
        return [action for action in actions if self._identity(action) not in legal]

    @staticmethod
    def _identity(action: Action) -> tuple[object, ...]:
        role, name, args = action
        return role, name, args.get("sid"), args.get("turn")

    def act(self, action: Action) -> None:
        role, name, args = action
        self._observe(role, Do(name, args), self._subject(role).step(Do(name, args), self.now))
        if name == "tail_clear":
            self.speaker = "idle"

    def attempt(self, action: Action) -> None:
        role, name, args = action
        step = self._subject(role).step(Do(name, args), self.now)
        for effect in step.effects:
            self._judge(role, effect)
        assert step.verdict == "refuse", f"FEN-6: {role} performed {name} {args}"

    def start_turn(self, steps: int) -> None:
        """Play the first steps of an ordinary turn, leaving the last message in flight."""
        self.settle()
        if self.views["D"].turn:
            return
        if self.speaker == "tail":
            self.act(("D", "tail_clear", {}))
        for role, name, variant in TURN[:steps]:
            self.settle()
            self.act([action for action in self.allowed(role) if action[1] == name][variant])

    def cancel(self, role: str) -> None:
        if self.views[role].turn:
            self.act((role, "cancel", {"reason": "button" if role == "D" else "timeout"}))

    def deliver(self, sender: str) -> None:
        if self.wire[sender]:
            message = self.wire[sender].popleft()
            receiver = OTHER[sender]
            step = self._subject(receiver).step(Receive(message), self.now)
            self._observe(receiver, Receive(message), step)

    # Judgement

    def _subject(self, role: str) -> Subject:
        return self.device if role == "D" else self.server

    def _payload(self) -> str:
        self.serial += 1
        return f"p{self.serial}"

    def _observe(self, role: str, event: Event, step: Step) -> None:
        view = self.views[role]
        assert step.verdict not in {"fatal", "cancel_turn"}, (
            f"ERR-2: conforming peers disagree, {role} {event} {step}"
        )
        if isinstance(event, Do):
            assert step.verdict == "accept", f"{step.rule}: {role} refused legal {event}"
        else:
            m, sender = event.message, OTHER[role]
            stale = view.is_stale(sender, m)
            assert stale == (step.verdict == "discard"), f"FEN-5: {role} {step.verdict} {m}"
            if not stale:
                view.apply(sender, m)
                if len(view.unacknowledged) == 2:
                    self.reached.add("crossed cancel")
            elif m["type"] in {"listen_open", "media_begin"}:
                view.opened[WAY[sender]] = m["stream"]
            if stale:
                self.reached.add(f"{role} discards {m['type']}")
        for effect in step.effects:
            self._judge(role, effect)
        if role == "D":
            assert view.turn or self.speaker != "playing", "FEN-1: no mute at the fence"
        if isinstance(event, Receive) and event.message["type"] == "listen_close":
            self._check_boundary(role)

    def _judge(self, role: str, effect: Message) -> None:
        view, kind = self.views[role], effect["effect"]
        if kind == "send":
            message = effect["message"]
            view.check_emission(role, message)
            if role == "D" and message["type"] in {"listen_open", "media", "silence"}:
                assert self.speaker == "idle", "HDX-1: capture during playback or its tail"
            view.apply(role, message)
            if message["type"] == "turn_end" and message["outcome"] == "ok":
                self.reached.add("spoken turn")
            self.wire[role].append(message)
            if message["type"] == "playout" and message["drained"] and self.speaker == "playing":
                self.speaker = "tail"
            if message["type"] in {"wake_event", "listen_open"}:
                self.tags.append((view.sid, message["turn"]))
            if message["type"] == "listen_close":
                self._check_boundary(role)
            return
        if kind == "mute":
            self.speaker = "tail"
            return
        assert view.turn and effect["turn"] == view.turn, f"FEN-1: {kind} for a retired turn"
        if kind == "play":
            assert view.phase in {"playing", "draining"}, "HDX-1: playback outside the reply"
            self.speaker = "playing"
        if kind == "hear":
            tag = (view.sid, view.turn)
            self.heard[tag] = self.heard.get(tag, 0) + effect["samples"]

    def _check_boundary(self, role: str) -> None:
        view = self.views[role]
        if role == "S" and view.phase == "thinking":
            heard = self.heard.get((view.sid, view.turn), 0)
            assert heard == view.position, "CLO-3: recognized samples differ from the boundary"

    def check(self) -> None:
        """At rest both sides hold the same facts, whatever crossed on the way."""
        if any(self.wire.values()):
            return
        device, server = self.views["D"], self.views["S"]
        assert not device.unacknowledged and not server.unacknowledged, "FEN-4: cancel unsettled"
        assert sorted(device.acks) == sorted(server.acks), "FEN-4: acknowledgements differ"
        for name in vars(device).keys() - {"acks"}:
            ours, theirs = getattr(device, name), getattr(server, name)
            assert ours == theirs, f"CLO-3/FEN-4: {name} did not converge: {ours} != {theirs}"

    def settle(self) -> None:
        while any(self.wire.values()):
            self.deliver("D")
            self.deliver("S")
        self.check()

    # Connection

    def reconnect(self, kind: str) -> None:
        self.disconnect()
        self.now += RESUME_WINDOW_MS + (kind == "expired")
        remembered = "context" if self.sids and kind != "expired" else "expired"
        if kind == "foreign" and self.sids:
            assert self._handshake("intruder", lose_ack=True) == "expired", "RES-2: foreign resume"
        if kind == "lost_ack" and self.sids:
            assert self._handshake("owner", lose_ack=True) == "context", "RES-2: valid resume"
            self.known, remembered = [], "expired"  # Acceptance consumed the old session.
        if kind == "future":
            remembered = "expired"
        self.reached.add(f"reconnect {kind}")
        state = self._handshake("owner", resume=kind != "fresh", ahead=kind == "future")
        assert state == (remembered if kind != "fresh" else "fresh"), f"RES-2: {kind} gave {state}"
        if state != "context":
            self.known = []

    def disconnect(self) -> None:
        view = self.views["D"]
        self.known += [(view.sid, turn) for turn in range(1, view.settled() + 1)]
        for role in "DS":
            step = self._subject(role).step(Do("disconnect"), self.now)
            assert all(e["effect"] == "mute" for e in step.effects), "SES-3: effect after the end"
            self.wire[role].clear()
        self.speaker = "tail" if self.speaker == "playing" else self.speaker

    def _handshake(
        self, principal: str, resume: bool = True, ahead: bool = False, lose_ack: bool = False
    ) -> str:
        hello = self._sent(self.device.step(Do("connect", {"resume": resume}), self.now), "hello")
        if (
            ahead
        ):  # One more than the device settled can be legal: its last cancel may be in flight.
            hello = {**hello, "resume": {**hello["resume"], "turn": hello["resume"]["turn"] + 2}}
        self.server.step(Do("admit", {"principal": principal}), self.now)
        step = self.server.step(Receive(hello), self.now)
        ack = self._sent(step, "hello_ack")
        assert ack["sid"] not in self.sids, "RES-1: session ID reused"
        self.sids.append(ack["sid"])
        restored = [e["turns"] for e in step.effects if e["effect"] == "context"]
        expected = tuple(self.known) if ack["resume_state"] == "context" else ()
        assert restored == [expected], f"RES-3: restored {restored}, acknowledged {expected}"
        if lose_ack:
            for role in "DS":
                self._subject(role).step(Do("disconnect"), self.now)
            return str(ack["resume_state"])
        accepted = self.device.step(Receive(ack), self.now)
        assert (accepted.verdict, accepted.effects) == ("accept", ()), "RES-4: replay after resume"
        frame = {way: ack[way] * RATE[way] // 1000 for way in ("up", "down")}
        self.views = {role: View(ack["sid"], frame) for role in "DS"}
        return str(ack["resume_state"])

    @staticmethod
    def _sent(step: Step, kind: str) -> Message:
        sent = [e["message"] for e in step.effects if e["effect"] == "send"]
        assert [m["type"] for m in sent] == [kind], f"RES-4: expected only {kind}, sent {sent}"
        return dict(sent[0])
