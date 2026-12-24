"""Thinking in whole conversations on virtual time."""

import pytest

from mikrobi.language.hu.replies import THINK
from tests.sv_017.rig import MS, SECOND, Rig, conversation
from tests.sv_071.test_play import BED, HAT, PLAY, say

pytestmark = pytest.mark.asyncio


async def speak(rig: Rig, *steps: int) -> None:
    """Voice and silence in turn, in ms."""
    rig.listen()
    for at, ms in enumerate(steps):
        await rig.hear(ms, voiced=at % 2 == 0)


@pytest.mark.parametrize("words", ["Gondolkodom.", "Várj!", "Ööö...", "Hm, várj egy kicsit!"])
async def test_thinking_alone_is_no_answer(words: str) -> None:
    async with conversation() as rig:
        await say(rig, PLAY, HAT)
        for _ in range(3):  # However often: somebody is there and thinks.
            rig.ears.text, rig.ears.partials = words, [(620 * MS, words)]
            await speak(rig, 600, 4_440)
            assert rig.robot.uploading
            await rig.hear(200)
            assert not rig.robot.uploading
            assert await rig.run(SECOND) == ["listen_close:endpoint", "turn_end:empty:listen"]
            assert len(rig.brain.prompts) == 1 and rig.talk.modes.game.running
        rig.ears.partials = []
        await say(rig, "Sapka!", BED)
        note = rig.brain.prompts[1].note
        assert "«sapka»" in note and "Eddig 0 kérdés" in note and "félbeszakították" not in note
        assert rig.talk.modes.game.right == 1


async def test_a_child_may_be_silent_for_longer_after_a_riddle() -> None:
    async with conversation() as rig:
        for reply, seconds in (("A hold kerek.", 8), (HAT, 15)):
            await say(rig, PLAY, reply)
            rig.ears.text = ""
            rig.listen()
            await rig.hear(seconds * 1000 - 100)
            assert rig.robot.uploading
            await rig.hear(200)
            assert (await rig.run(SECOND))[-1] == "turn_end:empty:idle"
        assert rig.talk.modes.game.running


async def test_unheard_mumbling_leaves_the_riddle_its_time() -> None:
    async with conversation() as rig:
        await say(rig, PLAY, HAT)
        rig.ears.text = ""
        for _ in range(4):
            await speak(rig, 600, 4_000)
            assert (await rig.run(0))[-1] == "turn_end:empty:listen"
        await speak(rig, 600, 4_000)
        assert (await rig.run(0))[-1] == "turn_end:empty:idle"
        assert rig.talk.modes.game.running and len(rig.brain.prompts) == 1


async def test_the_button_gets_a_kind_sentence_in_a_game_only() -> None:
    async with conversation() as rig:
        await say(rig, PLAY, HAT)
        await rig.ask("Várj, gondolkodom!", mode="manual")
        assert (await rig.run())[-1] == "turn_end:ok:idle"
        assert rig.mouth.said[-1] in "".join(THINK) and len(rig.brain.prompts) == 1
        await say(rig, "Sapka!", "Ügyes! [[vége|||jó]]")
        await rig.ask("Várj!", mode="manual")
        assert (await rig.run())[-1] == "turn_end:ok:idle"
        assert rig.brain.prompts[-1].text == "Várj!"


async def test_a_wait_keeps_the_question_of_a_tool() -> None:
    class Tools:
        functions = ()
        size = 0
        dropped = settled = 0

        def forget(self) -> None:
            self.dropped += 1

        def settles(self, heard: str) -> bool:
            self.settled += 1
            return False

        def asked(self) -> None:
            pass

        async def run(self, *given: object) -> str:
            return ""

    async with conversation() as rig:
        rig.talk.tools = tools = Tools()
        await say(rig, "Kapcsold le!", "Lekapcsoljam a lámpát?")
        before = tools.dropped, tools.settled
        await rig.ask("Várj!")
        assert (await rig.run())[-1] == "turn_end:empty:listen"
        assert (tools.dropped, tools.settled) == before


async def test_a_yes_to_our_question_is_faster_and_a_call_is_no_question() -> None:
    async with conversation() as rig:
        await say(rig, "Szia Robi!", "Szia! Meséljek valamit?")
        rig.ears.text, rig.ears.partials = "Igen!", [(620 * MS, "Igen")]
        for called, ms in ((False, 1_440), (True, 1_600)):
            if called:
                rig.greet()  # "Igen?"
                await rig.run()
            await speak(rig, 600, 3_000)
            assert abs(rig.wire.samples // 16 - ms) <= 40
            await rig.run()
