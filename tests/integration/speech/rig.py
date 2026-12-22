"""The SV-017 rig with the real path behind it: Opus and VAD in, paced Opus out.

Only the robot, the clock and the providers are doubles. Controls stay the plain JSON of
SV-017, which is no adapter: SV-021 implements Wire and SV-063 joins it here.
"""

import asyncio
import json
from collections.abc import AsyncIterator, Callable, Iterable
from contextlib import asynccontextmanager

from addon.speech.doubles import Step, offline
from addon.speech.path import Live, Providers, Speech, Trial, open_speech
from mikrobi.adapters.v1.media.wire import HEADER_BYTES, Header
from mikrobi.dialogue.prompt import Prompt
from mikrobi.dialogue.turn.ports import Cancel, Close, Role
from mikrobi.media.codec.opus import Encoder, Format
from mikrobi.media.input.stream import Decision, InputStream
from mikrobi.media.output.stream import OutputStream
from mikrobi.metrics.trace import SPEECH
from mikrobi.providers.asr.double import Script
from mikrobi.providers.asr.ports import Event, Kind
from mikrobi.sessions.core.ports import Frame, wait_until
from mikrobi.sessions.core.session import Session
from tests.harness.clock import Clock, settle
from tests.pr_005.model import Message
from tests.sv_005.service import Service
from tests.sv_006.test_session import Peer, make
from tests.sv_017.rig import MS, SECOND, V1, Rig
from tests.sv_017.robot import Robot

UP, DOWN = Format(16_000, 20), Format(24_000, 20)
VOICE = (b"\x00\x20" * 20 + b"\x00\xe0" * 20) * 8  # 20 ms of a 400 Hz square wave.
QUIET = bytes(len(VOICE))
SPOKEN_MS = 600
WALL_S = 10  # A turn or session that never ends fails here, a scenario takes under 1 s.
MODEL = (
    "server_reply_dispatched",
    "server_first_model_text",
    "server_first_speakable_segment",
)
OUTPUT = (
    "server_synthesis_requested",
    "server_first_synthesis_pcm",
    "server_first_opus",
    "server_socket_write",
    "server_output_drained",
)
UPLOAD = tuple(name for name in SPEECH if name not in (*MODEL, *OUTPUT))


def generous(clock: Clock, **limits: int) -> Trial:
    """No limit in the way, apart from the given ones."""
    ample = {
        "turns": 1_000,
        "length_us": 3_600 * SECOND,
        "recognized_us": 3_600 * SECOND,
        "synthesized_chars": 100_000,
    }
    return Trial(clock, **{**ample, **limits})


def words(text: str) -> Script:
    """A partial that covers the whole voice, and the same text as the final."""
    end = SPOKEN_MS * MS
    return Script((Event(Kind.PARTIAL, text, end), Event(Kind.FINAL, text, end)))


class Wire(V1):
    """One turn with the real output stream."""

    rig: "Path"

    def close_upload(self, reason: Close) -> None:
        super().close_upload(reason)
        self.rig.input.close()

    async def play(
        self, role: Role, audio: AsyncIterator[bytes], progress: Callable[[int], None]
    ) -> int:
        assert self.fence
        self.rig.streams += 2
        self.stream = stream = self.rig.streams
        self.progress = progress
        token = self.session.stream(self.fence, stream)
        begin = self.frame("media_begin", stream=stream, role=role)
        if not await self.session.send_control(token, begin):
            raise RuntimeError("stream not started")
        self.output = OutputStream(
            self.session,
            token,
            self.rig.clock,
            DOWN,
            lambda p: Header(stream, p.seq, p.sample, p.padded).encode(p.payload, DOWN),
            lambda n, samples: self.frame("media_end", stream=stream, packets=n, samples=samples),
            self.cancel(Cancel.TIMEOUT),
            filler=role is Role.FILLER,
        )
        self.token = token
        samples = await self.output.play(audio)
        assert self.session.retire(token)
        return samples


class Speaker(Robot):
    """Takes binary packets and plays them in real time.

    It reports every 200 ms and when it runs dry, which a device that keeps its period
    tells at most one period later.
    """

    def __init__(self) -> None:
        super().__init__()
        self.playing = False  # Only play_frame plays, never the receipt of a packet.
        self.packets: dict[int, list[bytes]] = {}

    async def send(
        self, frame: Frame, allowed: Callable[[], bool], committed: Callable[[], None]
    ) -> None:
        def taken() -> None:
            committed()
            self.take(json.loads(frame) if isinstance(frame, str) else self._media(frame))

        await Peer.send(self, frame, allowed, taken)

    def _media(self, raw: bytes) -> Message:
        header, payload = Header.parse(raw, 512), raw[HEADER_BYTES:]
        self.packets.setdefault(header.stream, []).append(payload)
        fields = {"seq": header.seq, "sample": header.sample, "final": header.final}
        return {"type": "media", "stream": header.stream, "payload": payload.hex(), **fields}

    def play_frame(self, frame: int) -> None:
        stream = self.device.streams["down"]
        if stream and (stream.position > stream.played or stream.ended):
            ids = {"turn": self.device.turn.id, "stream": stream.id}
            report = frame % 10 == 0 or stream.position - stream.played <= DOWN.samples
            self.act("render", sid="s1", report=report, **ids)


class Path(Rig):
    robot: Speaker
    wire: V1
    speech: Speech

    def __init__(self, clock: Clock | None = None, service: Service | None = None) -> None:
        super().__init__()
        self.clock = clock or self.clock
        self.robot = Speaker()
        self.robot.heard = self._from_robot
        self.session = make(self.robot, self.clock)
        if service:
            admission, current = service.admitted(), service.access.is_current
            self.session = Session(self.robot, self.clock, admission, current, 20, 512)
        self.scripts: list[Script] = []
        """The recognition of the uploads to come, by default the text of `ask`."""
        self.answer: Iterable[Step] = ("Jó napot!",)
        self.prompts: list[Prompt] = []
        self.uploaded: list[bytes] = []
        """The packets of the last upload."""

    def providers(self) -> Providers:
        def answer(prompt: Prompt) -> Iterable[Step]:
            self.prompts.append(prompt)
            return self.answer

        return offline(self.clock, self._heard, answer)

    def _heard(self) -> Script:
        return self.scripts.pop(0) if self.scripts else words(self.ears.text)

    # The adapter's side

    def _from_robot(self, m: Message) -> None:
        if m["type"] == "media":
            self.session.mark(self.fence, "server_packet_received")
        super()._from_robot(m)

    def _media(self, m: Message) -> None:
        if self.wire.closed:
            return
        audio = self.input.packet(bytes.fromhex(m["payload"]))
        self.session.mark(self.fence, "server_first_usable_pcm", sample=0)
        self.wire.packets, self.wire.samples = self.wire.packets + 1, self.wire.samples + 320
        self.turn.hear(audio)

    def _windows(self, pcm: bytes, *, close: bool = False) -> tuple[Decision, ...]:
        assert close
        return self.input.finish()

    def _playout(self, m: Message) -> None:
        assert isinstance(self.wire, Wire)
        self.wire.progress(m["played"])
        self.wire.output.playout(
            self.wire.token, m["accepted"], m["played"], m["queued_ms"], m["drained"]
        )

    def _open(self, start: Callable[[int, Wire], Live]) -> None:
        self.robot.flow.clear()
        number = self.robot.device.turn.id
        self.wire = wire = Wire(self, number)
        live = start(number, wire)
        self.fence = wire.fence = live.fence
        self.turn = live.turn  # type: ignore[assignment]  # The rig of SV-017 has its own segments.

    # Steps of a scenario

    def listen(self, mode: str = "auto") -> None:  # type: ignore[override]
        self.uploads += 2
        self.uploaded = []
        self.robot.open_upload(mode)
        self.input: InputStream = self.speech.new_input(20, 512)
        self.encoder = Encoder(UP)
        self._open(lambda n, wire: self.speech.listen(n, wire, manual=mode == "manual"))

    def greet(self) -> None:  # type: ignore[override]
        if self.robot.device.speaker == "tail":
            self.robot.act("tail_clear")
        self.robot.act("wake", greeting=True)
        self._open(self.speech.greet)

    def speak(self, *, voiced: bool) -> None:
        payload = self.encoder.encode(VOICE if voiced else QUIET)
        self.uploaded.append(payload)
        self.robot.act("frame", valid=320, payload=payload.hex(), work=self.robot.work)

    async def hear(self, ms: int, *, voiced: bool = False) -> None:
        for _ in range(ms // 20):
            self.speak(voiced=voiced)
            await settle()
            if not self.robot.uploading:
                return
            await self.clock.advance(20 * MS)

    async def play(self) -> None:
        """The robot's audio clock."""
        frame = 0
        while True:
            await wait_until(self.clock, frame * 20 * MS)
            self.robot.play_frame(frame)
            frame += 1

    def at_rest(self, others: set[asyncio.Task[object]]) -> None:
        """No task, timer, stream or provider hook of a turn is left."""
        assert self.ended, "a turn is still running"
        assert asyncio.all_tasks() - others == {self.session._pump}
        assert self.clock.pending == 1, "a timer outlived its turn"
        assert self.session._stream is None and self.session._dispatch == {}
        assert self.session.output_depth == self.session.mailbox_depth == 0

    def markers(self) -> dict[str, int | None]:
        return self.session.trace.markers


def missing(rig: Path, stages: tuple[str, ...] = SPEECH) -> list[str]:
    """What a turn did not observe, or observed out of order."""
    marks = [(rig.markers().get(name), name) for name in stages]
    seen = [(at, name) for at, name in marks if at is not None]
    late = [name for (a, _), (b, name) in zip(seen, seen[1:], strict=False) if a > b]
    return [name for at, name in marks if at is None] + late


@asynccontextmanager
async def talking(
    arrange: Callable[[Path, Providers], Providers] = lambda rig, p: p,
    rig: Path | None = None,
    trial: Trial | None = None,
) -> AsyncIterator[Path]:
    """Everything that a turn started has to be gone at the end."""
    before = asyncio.all_tasks()
    rig = rig or Path()
    trial = trial or generous(rig.clock)
    async with (
        asyncio.timeout(WALL_S),
        open_speech(rig.session, rig.clock, arrange(rig, rig.providers()), trial) as rig.speech,
    ):
        audio = asyncio.create_task(rig.play())
        try:
            yield rig
            await settle()
            rig.at_rest(before | {audio})
            assert rig.robot.closed == [] and rig.robot.stale == []
        finally:
            audio.cancel()
            await asyncio.wait({audio})
    assert rig.session._pump.done(), "the session was left open"
    await settle()
    assert asyncio.all_tasks() == before
