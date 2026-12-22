"""A whole conversation on virtual time: robot, session, turn and provider doubles."""

import asyncio
import json
from collections.abc import AsyncIterator, Callable, Iterable
from contextlib import asynccontextmanager
from typing import Any

from mikrobi.dialogue.turn.ports import Cancel, Close, Next, Outcome, Role, Voice, Window
from mikrobi.dialogue.turn.turn import Dialogue, Turn
from mikrobi.identity.principals import Scope
from mikrobi.media.endpoint.decide import Endpoint, Endpointer
from mikrobi.media.input.stream import Audio, Decision
from mikrobi.sessions.core.ports import Fence
from mikrobi.sessions.core.session import Session
from tests.harness.clock import Clock, settle
from tests.pr_005.model import Message
from tests.sv_006.test_session import make
from tests.sv_017.doubles import Brain, Cutter, Ears, Mouth, Phrase, SpeechError
from tests.sv_017.robot import Robot

FRAME = 480  # 20 ms of playback
WINDOW = 512
SCOPE = Scope("p", "d", "s", 1)
MS = 1_000
SECOND = 1_000_000


class Listening(Endpointer):
    """SV-013's close rule, which the base does not have yet. Then use Endpointer itself."""

    def stop(self, windows: Iterable[Window] = ()) -> Endpoint | None:
        for window in windows:
            if window.start > self._position:
                return self.gap()
            self._position = window.end
            if window.voiced:
                self._speech_end = window.end
        return super().stop()


class V1:
    """One turn of the SV-021 adapter, in plain JSON."""

    def __init__(self, rig: "Rig", number: int) -> None:
        self.rig, self.session, self.number = rig, rig.session, number
        self.fence: Fence | None = None
        self.packets = self.samples = 0
        self.closed = False
        self.drained = asyncio.Event()
        self.progress: Callable[[int], None] = lambda played: None

    def frame(self, type_: str, /, **fields: Any) -> str:
        return json.dumps({"type": type_, "turn": self.number, **fields}, ensure_ascii=False)

    def _send(self, type_: str, /, **fields: Any) -> None:
        assert self.fence
        if not self.session.send(self.fence, self.frame(type_, **fields)):
            raise RuntimeError("control not queued")

    def close_upload(self, reason: Close) -> None:
        assert not self.closed
        self.closed = True
        counts = {"packets": self.packets, "samples": self.samples}
        self._send("listen_close", stream=self.rig.uploads, reason=reason, **counts)

    def transcript(self, text: str) -> None:
        self._send("transcript", text=text, final=True)

    def reply_begin(self, kind: Role) -> None:
        self._send("reply_begin", kind=kind)

    def cue(self, sample: int, emoji: str | None, caption: str) -> None:
        self._send("cue", stream=self.stream, sample=sample, emoji=emoji, caption=caption)

    async def play(
        self, role: Role, audio: AsyncIterator[bytes], progress: Callable[[int], None]
    ) -> int:
        assert self.fence
        self.rig.streams += 2
        self.stream = self.rig.streams
        self.drained.clear()
        self.progress = progress
        token = self.session.stream(self.fence, self.stream)
        begin = self.frame("media_begin", stream=self.stream, role=role)
        if not await self.session.send_control(token, begin):
            raise RuntimeError("stream not started")
        packets = samples = 0
        rest = b""
        async for chunk in audio:
            rest += chunk
            while len(rest) >= 2 * FRAME:
                await self._packet(token, packets, samples, final=False)
                rest, packets, samples = rest[2 * FRAME :], packets + 1, samples + FRAME
        if rest:
            await self._packet(token, packets, samples, final=True)
            packets, samples = packets + 1, samples + len(rest) // 2
        end = self.frame("media_end", stream=self.stream, packets=packets, samples=samples)
        if not self.session.send(token, end):
            raise RuntimeError("end not queued")
        await self.drained.wait()
        assert self.session.retire(token)
        return samples

    async def _packet(self, token: Fence, seq: int, sample: int, *, final: bool) -> None:
        fields = {"stream": self.stream, "seq": seq, "sample": sample, "final": final}
        if not self.session.send(token, self.frame("media", payload="", **fields).encode()):
            raise RuntimeError("packet not queued")
        await self.rig.clock.delay(20 * MS)

    def turn_end(self, outcome: Outcome, following: Next) -> str:
        return self.frame("turn_end", outcome=outcome, next=following)

    def cancel(self, reason: Cancel) -> str:
        return self.frame("cancel", reason=reason)


class Rig:
    def __init__(self) -> None:
        self.clock = Clock()
        self.robot = Robot()
        self.robot.heard = self._from_robot
        self.session: Session = make(self.robot, self.clock)
        self.ears, self.brain = Ears(self.clock), Brain(self.clock)
        self.mouth = Mouth(self.clock)
        self.uploads, self.streams = -1, 0
        self._tail = b""
        self.errors: list[str] = []

    def begin(self, jobs: asyncio.TaskGroup) -> None:
        voice = Voice[Phrase](Cutter, self.mouth, SpeechError)
        self.talk = Dialogue(
            self.session, self.clock, jobs, SCOPE, self.brain, voice, self.ears,
            lambda manual: Listening(manual=manual),
        )  # fmt: skip

    # The robot's side of the network

    def _from_robot(self, m: Message) -> None:
        kind = m["type"]
        if kind in {"listen_open", "wake_event"}:
            return  # The scenario starts the turn.
        fence = self.fence
        if kind == "playout":
            self.session.post(fence, lambda: self._playout(m))
        elif kind == "cancelled":
            self.wire.progress(m.get("played", 0))
            assert self.session.acknowledge(fence)
        elif kind == "cancel":
            assert self.session.peer_cancel(fence, self.wire.frame("cancelled"))
        elif kind == "media" and not self.wire.closed:
            self.session.post(fence, lambda: self._media(m))
        elif kind == "listen_close":
            self.wire.closed = True
            tail = self._windows(b"", close=True)
            self.session.post(fence, lambda: self.turn.stop(None, tail))

    def _playout(self, m: Message) -> None:
        self.wire.progress(m["played"])
        if m["drained"]:
            self.wire.drained.set()

    def _media(self, m: Message) -> None:
        if self.wire.closed:
            return
        pcm = (b"\1\0" if m["payload"] else b"\0\0") * 320
        start = self.wire.samples
        self.wire.packets, self.wire.samples = self.wire.packets + 1, start + 320
        self.turn.hear(Audio(start, pcm, self._windows(pcm)))

    def _windows(self, pcm: bytes, *, close: bool = False) -> tuple[Decision, ...]:
        base = self.wire.samples - (len(pcm) + len(self._tail)) // 2
        self._tail += pcm
        windows: list[Decision] = []
        while len(self._tail) >= 2 * WINDOW or (close and self._tail):
            cut, self._tail = self._tail[: 2 * WINDOW], self._tail[2 * WINDOW :]
            windows.append(Decision(base, base + len(cut) // 2, any(cut)))
            base += len(cut) // 2
        return tuple(windows)

    # Steps of a scenario

    def start(self, turn: Callable[[V1], Turn[Phrase]], number: int) -> Fence:
        self.robot.flow.clear()
        self.wire = V1(self, number)
        self.turn = work = turn(self.wire)

        async def observed(fence: Fence) -> str:
            try:
                return await work(fence)
            except Exception as error:
                self.errors.append(repr(error))  # The session hides it.
                raise

        self.fence = self.wire.fence = self.session.start(
            number, observed, self.wire.cancel(Cancel.TIMEOUT)
        )
        return self.fence

    def listen(self, mode: str = "auto") -> Fence:
        self.uploads += 2
        self._tail = b""
        number = self.robot.open_upload(mode)
        return self.start(lambda wire: self.talk.listen(wire, manual=mode == "manual"), number)

    def greet(self) -> Fence:
        if self.robot.device.speaker == "tail":
            self.robot.act("tail_clear")
        self.robot.act("wake", greeting=True)
        number = self.robot.device.turn.id
        return self.start(lambda wire: self.talk.greet(wire), number)

    async def hear(self, ms: int, *, voiced: bool = False) -> None:
        """Upload in real time until the server closes."""
        for _ in range(ms // 20):
            payload = "voice" if voiced else ""
            self.robot.act("frame", valid=320, payload=payload, work=self.robot.work)
            await settle()
            if not self.robot.uploading:
                return
            await self.clock.advance(20 * MS)

    async def ask(self, text: str, *, mode: str = "auto") -> None:
        """Say it, and stay silent until the upload is closed."""
        self.ears.text = text
        self.listen(mode)
        await self.hear(600, voiced=True)
        if mode == "manual":
            self.stop()
            await settle()
        else:
            await self.hear(4_000)
        assert not self.robot.uploading, "still listening"

    def stop(self) -> None:
        self.robot.act("stop", reason="stop", work=self.robot.work)

    async def run(self, us: int = 20 * SECOND) -> list[str]:
        await self.clock.advance(us)
        return self.robot.flow

    def burst(self, us: int) -> None:
        """One late wake: every timer that is due by then fires in the same loop pass."""
        self.clock.now += us
        for due, _, waiter in self.clock._waiting:
            if due <= self.clock.now and not waiter.done():
                waiter.set_result(None)

    @property
    def ended(self) -> bool:
        return self.session._task is None and not self.session._active


@asynccontextmanager
async def conversation() -> AsyncIterator[Rig]:
    before = asyncio.all_tasks()
    rig = Rig()
    async with asyncio.TaskGroup() as jobs, rig.session.open():
        rig.begin(jobs)
        yield rig
        await settle()
        assert rig.ended, "the scenario left a turn behind"
        assert asyncio.all_tasks() - before - {rig.session._pump} == set()
        assert rig.clock.pending == 0, "a timer outlived its turn"
        assert rig.robot.closed == []
        assert rig.mouth.open == 0
    assert asyncio.all_tasks() == before
