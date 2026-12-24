"""A whole conversation in real v1 frames: SV-017's dialogue and doubles, this adapter, and
the PR-005 device model at the other end of the cable."""

import asyncio
from collections.abc import AsyncIterator, Callable
from contextlib import asynccontextmanager
from math import sin

from mikrobi.dialogue.turn.ports import Voice
from mikrobi.dialogue.turn.turn import Dialogue
from mikrobi.media.endpoint.decide import Endpointer
from mikrobi.sessions.core.ports import Frame
from tests.harness.clock import Clock, settle
from tests.harness.transport import decode, encode
from tests.pr_005.model import Message
from tests.pr_005.wire import well_formed
from tests.sv_006.test_session import Peer
from tests.sv_017.doubles import Brain, Cutter, Ears, Mouth, Phrase, SpeechError
from tests.sv_017.rig import SCOPE
from tests.sv_017.robot import CAPS, Robot
from tests.sv_021.rig import MS, SECOND, Room, connected, opus
from tests.sv_022.rig import Link
from tests.sv_022.rig import Rig as Home

TONE = b"".join(int(9000 * sin(i / 4)).to_bytes(2, "little", signed=True) for i in range(320))
VOICE, QUIET = opus(16000, TONE).hex(), opus(16000, bytes(640)).hex()


class Device(Robot):
    """The robot of SV-017 on the real wire. It judges every byte that the server sends."""

    def __init__(self) -> None:
        super().__init__()
        self.device.inspect = lambda m: well_formed(bytes.fromhex(m["payload"]), 20)
        self.heard = lambda m: self.incoming.put_nowait(encode(m, "s1"))
        self.log: list[Message] = []

    async def send(
        self, frame: Frame, allowed: Callable[[], bool], committed: Callable[[], None]
    ) -> None:
        def taken() -> None:
            committed()
            if self.sent[1:]:  # The acknowledgement came first. SV-019 covers it.
                message = decode(frame, self.device)
                self.log.append(message)
                self.take(message)

        await Peer.send(self, frame, allowed, taken)


class House:
    def __init__(self, room: Room, robot: Device) -> None:
        self.room, self.robot, self.clock = room, robot, room.clock
        self.ears: Ears
        self.brain: Brain
        self.mouth: Mouth

    def listen(self, mode: str = "auto") -> None:
        self.robot.flow.clear()
        self.robot.open_upload(mode)

    def wake(self, *, greeting: bool = True) -> None:
        self.robot.flow.clear()
        if self.robot.device.speaker == "tail":
            self.robot.act("tail_clear")
        self.robot.act("wake", greeting=greeting)

    async def hear(self, ms: int, *, voiced: bool = False) -> None:
        """Upload in real time until the server closes."""
        for _ in range(ms // 20):
            payload = VOICE if voiced else QUIET
            self.robot.act("frame", valid=320, payload=payload, work=self.robot.work)
            await settle()
            if not self.robot.uploading:
                return
            await self.clock.advance(20 * MS)

    async def ask(self, text: str, mode: str = "auto") -> None:
        self.ears.text = text
        self.listen(mode)
        await self.hear(600, voiced=True)
        if mode == "manual":
            self.robot.act("stop", reason="stop", work=self.robot.work)
            await settle()
        else:
            await self.hear(4_000)
        assert not self.robot.uploading, "still listening"

    async def play_all_but_the_last_frame(self) -> None:
        """A real loudspeaker: 20 ms per frame, with reports. It then stops just before the end."""
        for _ in range(500):
            live = self.robot.device.streams["down"]
            assert live is not None
            if live.ended and live.position - live.played <= live.frame:
                return
            if live.position - live.played > live.frame:
                turn = self.robot.device.turn.id
                self.robot.act("render", sid="s1", turn=turn, stream=live.id, report=True)
            await self.clock.advance(20 * MS)
        raise AssertionError("the reply does not end")

    async def run(self, us: int = 20 * SECOND) -> list[str]:
        await self.clock.advance(us)
        return self.robot.flow

    @property
    def remembered(self) -> list[tuple[str, str]]:
        """What a resumed session would get."""
        turns = self.room.link.owner._turns
        return [(text.heard, text.spoken) for text in turns.values() if text]


@asynccontextmanager
async def conversation(
    *,
    healthy: bool = True,
    robot: Callable[[], Device] | None = None,
    home: Home | None = None,
) -> AsyncIterator[House]:
    device = (robot or Device)()
    parts: list[tuple[Ears, Brain, Mouth]] = []

    def talk(link: Link, clock: Clock, jobs: asyncio.TaskGroup) -> Dialogue[Phrase]:
        ears, brain, mouth = Ears(clock), Brain(clock), Mouth(clock)
        parts.append((ears, brain, mouth))
        return Dialogue(
            link.session,
            clock,
            jobs,
            SCOPE,
            brain,
            Voice[Phrase](Cutter, mouth, SpeechError),
            ears,
            lambda manual, now: Endpointer(manual=manual, moment=now),
        )

    async with connected(
        caps=(*CAPS, "expressions"), talk=talk, transport=device, home=home
    ) as room:
        house = House(room, device)
        house.ears, house.brain, house.mouth = parts[0]
        device.device.caps = (*CAPS, "expressions")
        reader = asyncio.create_task(room.adapter.run())
        yield house
        await settle()
        if healthy:
            assert device.closed == [] and not reader.done()
            assert device.stale == [], "the device had to discard something"
            assert room.session._task is None and not room.session._active
            assert room.clock.pending == 0, "a timer outlived its turn"
        room.session.close()
        await reader
