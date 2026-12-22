"""Drive a device and a server subject over delayed ordered channels and judge what they emit.

The harness never looks inside a subject. It replays the messages each side sent or accepted into a
`View` and derives from that view which local actions the lifecycle contract allows or forbids.
"""

import copy
from collections import deque
from dataclasses import dataclass, field
from typing import Protocol

from tests.pr_005.model import (
    RATE,
    RESUME_WINDOW_MS,
    Do,
    Event,
    Message,
    Receive,
    Step,
)
from tests.pr_005.roles import Device, Scope, Server
from tests.pr_005.view import OPENERS, OTHER, WAY, View


class Subject(Protocol):
    """Everything a real implementation adapter must provide.

    A message is reported as `send` when the socket takes it, and as `queue` when it has to wait
    because the harness blocked the socket. `unblock` reports what was still waiting as `send`.
    """

    def step(self, event: Event, now_ms: int = 0) -> Step: ...


Tag = tuple[str, int]  # (sid, turn)
Action = tuple[str, str, Message]  # (role, action, arguments)
OWNER, INTRUDER = Scope("owner", "robot-1", "home-1"), Scope("intruder", "robot-2", "home-2")
REBOUND = [OWNER._replace(device="robot-3"), OWNER._replace(household="home-3")]
CLOSED: Message = {"effect": "close", "code": "policy", "close": 1008}
IDENTITY = ("sid", "turn", "stream", "outcome", "following", "role", "kind")
TURN_CALLBACKS: list[tuple[str, Message]] = [
    ("text", {"final": True}),
    *[("reply", {"kind": kind}) for kind in ("answer", "greeting", "notice", "story")],
    *[("begin", {"role": role}) for role in ("answer", "filler", "greeting", "story")],
    ("tool", {"call": "late"}),
    *[("complete", {"outcome": o, "following": "idle"}) for o in ("ok", "empty", "busy")],
    *[("complete", {"outcome": "failed", "following": n}) for n in ("idle", "listen")],
    ("complete", {"outcome": "empty", "following": "sleep"}),
]
STREAM_CALLBACKS: list[tuple[str, str, Message]] = [
    *[("S", "pcm", {"valid": 1, "payload": "late"}), ("S", "cue", {}), ("S", "finish", {})],
    *[("S", "endpoint", {"reason": "timeout"}), ("D", "render", {})],
]

# Whole turns as (role, action, variant), the longest one with a filler and an answer. They bring
# random runs quickly to every phase. Variant 1 of a media action is the padded final frame,
# that of `render` plays without a report.
ANSWER = [
    *[("D", "listen", 0), ("D", "frame", 0), ("D", "frame", 1), ("D", "stop", 0)],
    *[("S", "text", 0), ("S", "reply", 0)],
    *[("S", "begin", 1), ("S", "pcm", 0), ("S", "finish", 0), ("D", "render", 0)],
    *[("S", "begin", 0), ("S", "pcm", 0), ("D", "render", 1)],
    *[("S", "pcm", 0), ("D", "render", 0), ("S", "pcm", 1)],
    *[("S", "finish", 0), ("D", "render", 0), ("S", "complete", 0)],
]
SILENT = [*ANSWER[:10], ("S", "begin", 0), ("S", "finish", 0), ("D", "render", 0)]
SURVIVORS = {"cancel", "cancelled", "turn_end"}  # What a fence leaves of the waiting messages.
UPLOAD = {"media", "silence", "listen_close"}
SHORT = [
    *[("S", "reply", 0), ("S", "begin", 0), ("S", "pcm", 0), ("S", "finish", 0)],
    *[("D", "render", 0), ("S", "complete", 0)],
]
TURNS = {
    "answer": ANSWER,
    "silent": [*SILENT, ("S", "complete", 0)],
    "greeting": [("D", "wake", 0), *SHORT],
}
TURNS["notice"] = [("D", "notify", 0), *SHORT]


@dataclass
class World:
    device: Subject = field(default_factory=Device)
    server: Subject = field(default_factory=Server)

    def __post_init__(self) -> None:
        self.now = 0
        self.serial = 0
        self.views = {"D": View(), "S": View()}
        self.waiting: dict[str, list[Message]] = {"D": [], "S": []}  # Queued by a blocked side.
        self.blocked: set[str] = set()
        self.wire: dict[str, deque[Message]] = {"D": deque(), "S": deque()}  # Keyed by sender.
        self.speaker = "idle"
        self.heard: dict[Tag, int] = {}
        self.rendered: dict[tuple[str, int], int] = {}  # Samples that reached the speaker.
        self.boundary: dict[str, tuple[int, int, int]] = {}  # Upload end that each side reported.
        self.tags: list[Tag] = []
        self.streams: list[tuple[str, int, int]] = []
        self.known: list[Tag] = []  # Settled turns the device believes the server remembers.
        self.sids: list[str] = []
        self.reached: set[str] = set()  # Situations this run went through.
        self.half_open = False  # The server has not noticed that the device left.
        self.unconfirmed: Message | None = None  # Accepted offer, no client message since.
        self.spent: Message | None = None  # Accepted offer that the device then confirmed.
        self._handshake("fresh", "RES-2: nothing was offered")

    # Local actions

    def plan(self, role: str) -> View:
        """The view of this side itself, which already counts what waits for its socket."""
        if not self.waiting[role]:
            return self.views[role]
        view = copy.deepcopy(self.views[role])
        for message in self.waiting[role]:
            view.apply(role, message)
        return view

    def allowed(self, role: str) -> list[Action]:
        view = self.plan(role)
        return self._device_actions(view) if role == "D" else self._server_actions(view)

    def _device_actions(self, v: View) -> list[Action]:
        actions: list[tuple[str, Message]] = []
        frame = v.frame["up"]
        if not v.turn and not v.unacknowledged:
            actions += [("wake", {"greeting": True}), ("wake", {"greeting": False})]
            actions.append(("notify", {"kind": "departure"}))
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
        heard = self.rendered.get((v.sid, v.opened["down"]), 0)
        if v.phase == "draining" or (v.phase == "playing" and heard < v.position):
            tag = {"sid": v.sid, "turn": v.turn, "stream": v.opened["down"]}
            actions += [("render", tag), ("render", {**tag, "report": False})]
        if self.speaker == "tail":
            actions.append(("tail_clear", {}))
        return [("D", name, args) for name, args in actions]

    def _server_actions(self, v: View) -> list[Action]:
        actions: list[tuple[str, Message]] = []
        text = v.upload and not v.final_text
        if v.phase == "capture":
            stream = {"stream": v.opened["up"]}
            actions.append(("endpoint", stream | {"reason": "timeout"}))
            if v.mode == "auto":
                actions.append(("endpoint", stream | {"reason": "endpoint"}))
            if text:
                actions.append(("text", {"final": False}))
        if v.phase == "thinking":
            actions += [("reply", {"kind": kind}) for kind in v.kinds()]
            if text:
                actions.append(("text", {"final": True}))
        if v.phase == "reply":
            actions += [("begin", {"role": role}) for role in v.roles()]
        if v.phase in {"thinking", "reply"}:
            actions += [("complete", {"outcome": o, "following": n}) for o, n in v.endings()]
        if v.phase == "playing":
            stream = {"stream": v.opened["down"]}
            actions += [("finish", stream), ("cue", stream)]
            if not v.sealed:
                full = {**stream, "valid": v.frame["down"], "payload": self._payload()}
                actions += [("pcm", full), ("pcm", {**full, "valid": 1})]
        if v.turn:
            actions.append(("tool", {"call": f"c{self.serial}"}))
        tag = {"sid": v.sid, "turn": v.turn}
        return [("S", name, tag | args) for name, args in actions]

    def attempt_illegal(self) -> None:
        """Try everything that is not due. A refusal has no effect, so all of it can be tried."""
        for action in self._early_starts() + self._late_callbacks():
            self._attempt(action)

    def _early_starts(self) -> list[Action]:
        """Device starts that the phase, an unsettled turn or the speaker tail rules out."""
        starts: list[Action] = [
            ("D", "listen", {"mode": "auto", "pre": 0}),
            ("D", "wake", {"greeting": False}),
        ]
        return self._illegal(starts)

    def _late_callbacks(self) -> list[Action]:
        """Callbacks of recent turns and streams, also of earlier sessions, that are not due."""
        late: list[Action] = []
        for sid, turn in self.tags[-4:]:
            tag = {"sid": sid, "turn": turn}
            late += [("S", name, tag | args) for name, args in TURN_CALLBACKS]
        for sid, turn, stream in self.streams[-4:]:
            tag = {"sid": sid, "turn": turn, "stream": stream}
            late += [(role, name, tag | args) for role, name, args in STREAM_CALLBACKS]
        return self._illegal(late)

    def _illegal(self, actions: list[Action]) -> list[Action]:
        legal = {self._identity(action) for role in "DS" for action in self.allowed(role)}
        return [action for action in actions if self._identity(action) not in legal]

    @staticmethod
    def _identity(action: Action) -> tuple[object, ...]:
        role, name, args = action
        return role, name, *[args.get(key) for key in IDENTITY]

    def act(self, action: Action) -> None:
        role, name, args = action
        if name == "cancel":
            self._withdraw(role, SURVIVORS)
        playable = self.plan(role).position
        self._observe(role, Do(name, args), self._subject(role).step(Do(name, args), self.now))
        if name == "render" and self.rendered.get((args["sid"], args["stream"]), 0) == 0:
            assert not playable, "MED-9: nothing reached the speaker"
        if name == "tail_clear":
            self.speaker = "idle"

    def _attempt(self, action: Action) -> None:
        role, name, args = action
        step = self._subject(role).step(Do(name, args), self.now)
        for effect in step.effects:
            self._judge(role, effect)
        assert step.verdict == "refuse", f"FEN-6: {role} performed {name} {args}"

    def start_turn(self, script: str, steps: int) -> None:
        """Play the first steps of an ordinary turn, leaving the last message in flight."""
        self.settle()
        if self.views["D"].turn:
            return
        if self.speaker == "tail":
            self.act(("D", "tail_clear", {}))
        for role, name, variant in TURNS[script][:steps]:
            self.settle()
            self.act([action for action in self.allowed(role) if action[1] == name][variant])

    def cross_close(self, blocked: str, forged: int) -> None:
        """Both sides close the upload, and what the blocked one still sent is not yet written."""
        self.start_turn("answer", 2)
        if blocked:
            self.settle()
            self.block(blocked)
        for role, name in [("D", "frame"), ("D", "stop"), ("S", "endpoint")]:
            for action in [action for action in self.allowed(role) if action[1] == name][:1]:
                self.act(action)
        if blocked and forged:
            self.forge(blocked, forged)
        elif blocked:
            self.deliver(OTHER[blocked])

    def cancel(self, role: str, heard: bool = False) -> None:
        """Cancel the active turn, maybe right after the speaker played a frame unreported."""
        if heard:
            quiet = [a for a in self.allowed("D") if a[1] == "render" and "report" in a[2]]
            for action in quiet:
                self.act(action)
        if self.plan(role).turn:
            self.act((role, "cancel", {"reason": "button" if role == "D" else "timeout"}))

    def deliver(self, sender: str) -> None:
        if self.wire[sender]:
            message = self.wire[sender].popleft()
            receiver = OTHER[sender]
            step = self._subject(receiver).step(Receive(message), self.now)
            self._observe(receiver, Receive(message), step)
            if receiver == "S" and self.unconfirmed:
                self.spent, self.unconfirmed = self.unconfirmed, None

    # Blocked writer

    def block(self, role: str) -> None:
        self.act((role, "block", {}))
        self.blocked.add(role)

    def unblock(self, role: str) -> None:
        """The socket takes exactly what still waits, in order."""
        step = self._subject(role).step(Do("unblock"), self.now)
        due, self.waiting[role] = self.waiting[role], []
        written = [e["message"] for e in step.effects if e["effect"] == "send"]
        assert written == due, f"FEN-1: {role} wrote {written} after the block, due {due}"
        assert len(step.effects) == len(due), "FEN-1: unblocking does nothing else"
        self.blocked.discard(role)
        for message in due:
            self._commit(role, message)

    def stall(
        self, role: str, script: str, steps: int, count: int, cancel: bool, forged: int
    ) -> None:
        """Block one side inside a turn and let it work on. Then maybe cancel or send a forgery."""
        self.start_turn(script, steps)
        self.settle()
        self.block(role)
        for step_role, name, variant in TURNS[script][steps:][:count]:
            due = [action for action in self.allowed(role) if action[1] == name]
            if step_role == role and len(due) > variant:
                self.act(due[variant])
        if cancel:
            self.cancel(role)
        if forged:
            self.forge(role, forged)

    # Messages that the peer cannot have sent

    def forgeries(self, role: str) -> list[Message]:
        """What is fatal at this side now. It rests only on what its socket took and received."""
        view = self.views[role]
        return self._forged_to_device(view) if role == "D" else self._forged_to_server(view)

    def _forged_to_device(self, v: View) -> list[Message]:
        plan, forged = self.plan("D"), list[Message]()
        turn = {"turn": plan.high}
        phase = v.phase if v.turn and v.interrupted != "?" else v.interrupted
        if plan.high > v.high:
            forged.append({"type": "transcript", **turn, "text": "a", "final": False})
        elif plan.turn or "D" in plan.unacknowledged:
            following = {"stream": v.opened["down"] + 2, "role": plan.kind or "answer"}
            if phase not in {"", "?", "reply"}:
                forged.append({"type": "media_begin", **turn, **following})
        if plan.turn == v.turn and plan.upload and v.phase == "capture":
            beyond = max(plan.packets, v.packets + 1)
            counts = {"packets": beyond, "samples": beyond * v.frame["up"]}
            close = {"type": "listen_close", **turn, "stream": plan.upload, "reason": "timeout"}
            forged.append(close | counts)
            forged.append({"type": "reply_begin", **turn, "kind": "answer"})
        return forged

    def _forged_to_server(self, v: View) -> list[Message]:
        plan, forged = self.plan("S"), list[Message]()
        following: Message = {"type": "wake_event", "source": "button", "greeting": True}
        if v.turn or v.unacknowledged:
            forged.append(following | {"turn": v.high + 1})
        if v.phase in {"playing", "draining"} and plan.turn:
            beyond = max(plan.packets, v.packets + 1)
            report = {"type": "playout", "turn": v.turn, "stream": v.opened["down"], "played": 0}
            report |= {"queued_ms": 0, "underruns": v.underruns, "drained": False}
            forged.append(report | {"accepted": beyond, "played": v.played})
            forged.append(report | {"accepted": v.packets, "played": v.position + 1})
        return forged

    def forge(self, role: str, choice: int) -> None:
        """Deliver one of them. It ends the session, so a new one follows."""
        if forged := self.forgeries(role):
            message = forged[choice % len(forged)]
            step = self._subject(role).step(Receive(message), self.now)
            assert step.verdict == "fatal", f"ERR-1: {role} took {message} as {step.verdict}"
            due = role == "D" and self.speaker == "playing"
            assert len(step.effects) == due, "FEN-1: no mute at a fatal error"
            self.reached.add(f"{role} rejects {message['type']}")
            self.speaker = "tail" if self.speaker == "playing" else self.speaker
            self.reconnect("resume")

    def _withdraw(self, role: str, kept: set[str]) -> None:
        for message in self.waiting[role]:
            if message["type"] not in kept:
                self.reached.add(f"{role} withdraws {message['type']}")
        self.waiting[role] = [m for m in self.waiting[role] if m["type"] in kept]

    def _commit(self, role: str, message: Message) -> None:
        self.views[role].apply(role, message)
        self.wire[role].append(message)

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
            stale = self.plan(role).is_stale(sender, m)
            assert stale == (step.verdict == "discard"), f"FEN-5: {role} {step.verdict} {m}"
            assert not stale or not step.effects, f"FEN-5: {role} acted on {m}: {step.effects}"
            if not stale:
                if m["type"] in {"cancel", "turn_end"}:
                    self._withdraw(role, SURVIVORS)
                if m["type"] == "listen_close" and role == "D":
                    self._withdraw(role, {m["type"] for m in self.waiting[role]} - UPLOAD)
                view.apply(sender, m)
                sent = [e["message"]["type"] for e in step.effects if "message" in e]
                prompt = m["type"] != "cancel" or sent == ["cancelled"]
                assert prompt, "TRN-2/FEN-3: `cancelled` was not committed before the next event"
                if len(self.plan(role).unacknowledged) == 2:
                    self.reached.add("crossed cancel")
            elif m["type"] in {"listen_open", "media_begin"}:
                view.opened[WAY[sender]] = m["stream"]
            if stale:
                view.interrupted = "?"
                self.reached.add(f"{role} discards {m['type']}")
        for effect in step.effects:
            self._judge(role, effect)
        if role == "D":
            fenced = not self.plan(role).turn
            assert not fenced or self.speaker != "playing", "FEN-1: no mute at the fence"
        if isinstance(event, Receive) and event.message["type"] == "listen_close":
            self._check_boundary(role)

    def _judge(self, role: str, effect: Message) -> None:
        view, kind = self.plan(role), effect["effect"]
        if kind in {"send", "queue"}:
            assert (kind == "queue") == (role in self.blocked), f"FEN-1: {kind} at a blocked socket"
            message = effect["message"]
            view.check_emission(role, message)
            if role == "D" and message["type"] in {"listen_open", "media", "silence"}:
                assert self.speaker == "idle", "HDX-1: capture during playback or its tail"
            if message["type"] == "turn_end" and message["outcome"] == "ok":
                self.reached.add(f"spoken {view.opener}")
            if kind == "send":
                self._commit(role, message)
            else:
                self.waiting[role].append(message)
            if message["type"] == "playout" and message["drained"] and self.speaker == "playing":
                self.speaker = "tail"
            if message["type"] == "playout":
                heard = self.rendered.get((view.sid, message["stream"]), 0)
                assert message["played"] == heard, "MED-9: played differs from the speaker"
            if message["type"] == "cancelled" and "played" in message:
                heard = self.rendered.get((view.sid, message["playback_stream"]), 0)
                assert message["played"] == heard, "FEN-3: played differs from the speaker"
            if message["type"] in OPENERS:
                self.tags.append((view.sid, message["turn"]))
            if message["type"] in {"listen_open", "media_begin"}:
                self.streams.append((view.sid, message["turn"], message["stream"]))
            if message["type"] == "listen_close":
                self._check_boundary(role)
            return
        if kind == "mute":
            self.speaker = "tail"
            return
        assert view.turn and effect["turn"] == view.turn, f"FEN-1: {kind} for a retired turn"
        if kind == "play":
            assert view.phase in {"playing", "draining"}, "HDX-1: playback outside the reply"
            assert effect["stream"] == view.opened["down"], "IDS-3: playback of an old stream"
            self.speaker, key = "playing", (view.sid, effect["stream"])
            self.rendered[key] = self.rendered.get(key, 0) + effect["samples"]
            valid = self.rendered[key] <= view.position
            assert valid, "MED-9: the speaker played more than the valid samples"
        if kind == "boundary":
            end = (effect["stream"], effect["packets"], effect["samples"])
            if effect["stream"] == view.upload:
                self.boundary[role] = end
            else:
                assert end[1:] == (view.packets, view.position), "MED-8: playback end differs"
        if kind == "hear":
            tag = (view.sid, view.turn)
            self.heard[tag] = self.heard.get(tag, 0) + effect["samples"]

    def _check_boundary(self, role: str) -> None:
        view = self.plan(role)
        if role == "S" and view.phase == "thinking":
            heard = self.heard.get((view.sid, view.turn), 0)
            _, _, samples = self.boundary["S"]
            assert heard == samples, "CLO-3: recognized samples differ from the boundary"

    def check(self) -> None:
        """At rest both sides hold the same facts, whatever crossed or waited on the way."""
        if any(self.wire.values()) or any(self.waiting.values()):
            return
        device, server = self.views["D"], self.views["S"]
        assert not device.unacknowledged and not server.unacknowledged, "FEN-4: cancel unsettled"
        assert sorted(device.acks) == sorted(server.acks), "FEN-4: acknowledgements differ"
        for name in vars(device).keys() - {"acks", "playback", "interrupted"}:
            ours, theirs = getattr(device, name), getattr(server, name)
            assert ours == theirs, f"FEN-4: {name} did not converge: {ours} != {theirs}"
        if device.upload and device.phase != "capture":
            ends = self.boundary.get("D"), self.boundary.get("S")
            assert ends[0] == ends[1], f"CLO-3: device and server kept different ends {ends}"

    def settle(self) -> None:
        for role in sorted(self.blocked):
            self.unblock(role)
        while any(self.wire.values()):
            self.deliver("D")
            self.deliver("S")
        self.check()

    # Connection

    def reconnect(self, kind: str) -> None:
        """Lose the connection, try the offer that `kind` names, then resume the real one."""
        device, server = self.plan("D"), self.plan("S")
        ahead = {"sid": server.sid, "turn": server.high - (server.turn > 0) + 1, "jobs": []}
        if kind == "future" and server.turn:
            self.reached.add("future offer names an unfinished turn")
        if kind == "revoked":
            self._revoke()
        self.disconnect(device)
        # A spent offer is tried at once, so that only its use and not its age can refuse it.
        self.now += {"expired": RESUME_WINDOW_MS + 1, "spent": 0}.get(kind, RESUME_WINDOW_MS)
        self.reached.add(f"reconnect {kind}")
        if kind == "foreign":
            self._handshake("expired", "RES-2: foreign resume", INTRUDER, lost=True)
        if kind == "rebound":
            scope = REBOUND[len(self.sids) % 2]
            self._handshake("expired", "RES-2: scope changed", scope, lost=True)
        if kind == "future":
            self._handshake("expired", "RES-2: future turn", offer=ahead, lost=True)
        if kind == "spent" and self.spent:
            self.reached.add("spent offer")
            self._handshake("expired", "RES-3: used twice", offer=self.spent, lost=True)
        if kind == "lost_ack":
            self._handshake("context", "RES-2: valid resume", lost=True)
            self._stray_socket()
        if kind in {"expired", "rebound", "revoked"}:
            self._handshake("expired", f"RES-2: {kind} record was used")
            self.known = []
        elif kind == "fresh":
            self._handshake("fresh", "RES-2: nothing was offered", resume=False)
            self.known = []
        else:
            self._handshake("context", f"RES-3: valid record refused after {kind}")

    def _stray_socket(self) -> None:
        """A socket that fails before its hello says nothing about the acknowledgement."""
        self.server.step(Do("admit", {"scope": OWNER}), self.now)
        stray: Message = {"type": "error", "code": "busy", "fatal": False}
        step = self.server.step(Receive(stray), self.now)
        assert step.verdict == "fatal", "NEG-1: accepted before hello"
        self.half_open = False

    def _revoke(self) -> None:
        """The server ends the live session by itself. What is in flight no longer matters."""
        step = self.server.step(Do("revoke", {"principal": OWNER.principal}), self.now)
        assert step.effects == (CLOSED,), f"ADM-6: revocation gave {step.effects}"
        for message in self.wire["D"]:
            late = self.server.step(Receive(message), self.now)
            assert (late.verdict, late.effects) == ("discard", ()), "ADM-6: input after the end"

    def disconnect(self, view: View) -> None:
        self.known += [(view.sid, turn) for turn in range(1, view.settled() + 1)]
        for role in "DS":
            step = self._subject(role).step(Do("disconnect"), self.now)
            due = role == "D" and self.speaker == "playing"
            assert len(step.effects) >= due, "FEN-1: no mute at the end of the session"
            assert all(e["effect"] == "mute" for e in step.effects), "SES-3: effect after the end"
            late = self._subject(role).step(Do("unblock"), self.now)
            assert not late.effects, f"SES-3: {role} wrote {late.effects} after the end"
            self.wire[role].clear()
            self.reached |= {f"{role} ends with {m['type']} waiting" for m in self.waiting[role]}
            self.waiting[role].clear()
        self.blocked.clear()
        self.speaker = "tail" if self.speaker == "playing" else self.speaker

    def _handshake(
        self,
        expected_state: str,
        rule: str,
        scope: Scope = OWNER,
        resume: bool = True,
        offer: Message | None = None,
        lost: bool = False,
    ) -> None:
        """Admit and negotiate. `lost` drops the acknowledgement and leaves the server unaware."""
        hello = self._sent(self.device.step(Do("connect", {"resume": resume}), self.now), "hello")
        hello |= {"resume": offer} if offer else {}
        admitted = self.server.step(Do("admit", {"scope": scope}), self.now)
        assert admitted.effects == (CLOSED,) * self.half_open, "ADM-5: the older socket"
        step = self.server.step(Receive(hello), self.now)
        ack = self._sent(step, "hello_ack")
        assert ack["resume_state"] == expected_state, f"{rule}, state {ack['resume_state']}"
        assert ack["sid"] not in self.sids, "RES-1: session ID reused"
        self.sids.append(ack["sid"])
        restored = [e["turns"] for e in step.effects if e["effect"] == "context"]
        expected = tuple(self.known) if ack["resume_state"] == "context" else ()
        assert restored == [expected], f"RES-3: restored {restored}, acknowledged {expected}"
        self.half_open = lost
        if lost:
            self.device.step(Do("disconnect"), self.now)
            return
        self.unconfirmed = hello["resume"] if ack["resume_state"] == "context" else None
        accepted = self.device.step(Receive(ack), self.now)
        assert accepted.verdict == "accept", f"NEG-5: refused {ack}"
        assert [e["effect"] for e in accepted.effects] == ["open"], "RES-4: replay after resume"
        frame = {way: ack[way] * RATE[way] // 1000 for way in ("up", "down")}
        self.views = {role: View(ack["sid"], frame) for role in "DS"}

    @staticmethod
    def _sent(step: Step, kind: str) -> Message:
        sent = [e["message"] for e in step.effects if e["effect"] == "send"]
        assert [m["type"] for m in sent] == [kind], f"RES-4: expected only {kind}, sent {sent}"
        return dict(sent[0])
