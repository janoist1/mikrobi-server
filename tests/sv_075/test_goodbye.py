"""A goodbye ends the conversation, and the robot does not listen again (SV-017 does it)."""

import pytest

from mikrobi.dialogue.prompt import Prompt
from mikrobi.dialogue.turn.again import NOTHING
from mikrobi.dialogue.turn.turn import FAREWELLS
from tests.integration.v1.rig import SECOND, Tls, lab
from tests.integration.v1.test_talk import scripted
from tests.sv_072.test_server import captions

pytestmark = pytest.mark.asyncio
SPIDER, REPLY = "Mi az a pók?", "Egy kis állat."


@pytest.mark.parametrize("bye", ["Szia, jó éjt!", "Viszlát!", "Köszi, ennyi volt."])
async def test_a_goodbye_ends_the_listening(
    bye: str, loopback_tls: Tls, monkeypatch: pytest.MonkeyPatch
) -> None:
    prompts: list[Prompt] = []
    said = scripted(prompts, SPIDER, bye, "Mit mondtál?", SPIDER, reply=(REPLY,))
    async with lab(loopback_tls, monkeypatch, providers=said) as room:
        robot = room.robot()
        await room.connect(robot)
        following = []
        for _ in range(2):
            await room.ask(robot)  # The automatic mode, in which a robot goes on listening.
            await room.finish(robot)
            following.append(robot.last("turn_end")["next"])
        # The robot opens its microphone after "listen" only (firmware, Link::apply).
        assert following == ["listen", "sleep"] and robot.last("turn_end")["outcome"] == "ok"
        assert captions(robot)[-1].split()[0] in {words.split()[0] for words in FAREWELLS}
        assert len(prompts) == 1, "no model says goodbye"
        ended = len(robot.log)
        await room.run(30 * SECOND)
        assert not any(m["type"] in ("transcript", "reply_begin") for m in robot.log[ended:])
        # The next one starts from nothing.
        robot.log.clear()
        for _ in range(2):
            await room.ask(robot)
            await room.finish(robot)
        assert " ".join(captions(robot)) == f"{NOTHING[0]} {REPLY}"
        assert prompts[1].context == ""
