"""What a turn does with a tool, whatever the tool is."""

import asyncio
from collections.abc import Callable
from dataclasses import dataclass, field

import pytest

from mikrobi.dialogue.turn.ports import Functions
from mikrobi.dialogue.turn.turn import TEXT_BYTES
from mikrobi.providers.gateway.stream import ToolCall
from tests.sv_017.rig import SECOND, Rig, conversation

pytestmark = pytest.mark.asyncio
CALL = ToolCall("1", "switch", {}, "{}")


@dataclass
class Switch:
    functions: Functions = ({"name": "switch"},)
    size: int = 100
    answers: bool = False
    said: list[str] = field(default_factory=list)
    ran: list[tuple[int, str, int]] = field(default_factory=list)
    stuck: asyncio.Event | None = None
    during: Callable[[], object] = lambda: None

    def settles(self, heard: str) -> bool:
        self.said.append("settles")
        return self.answers

    async def run(
        self, turn: int, live: Callable[[], bool], heard: str, calls: tuple[ToolCall, ...]
    ) -> str:
        assert live()
        self.ran.append((turn, heard, len(calls)))
        if self.stuck is not None:
            await self.stuck.wait()
        self.during()
        return "Kész van. Jó?"

    def asked(self) -> None:
        self.said.append("asked")

    def forget(self) -> None:
        self.said.append("forget")


def equipped(rig: Rig) -> Switch:
    rig.talk.tools = switch = Switch()
    rig.brain.calls = (CALL,)
    return switch


def answer(rig: Rig) -> str:
    return rig.talk.history.context(10_000).rpartition("Válasz: ")[2]


async def test_the_result_is_spoken_after_the_text_of_the_model() -> None:
    async with conversation() as rig:
        switch = equipped(rig)
        rig.brain.steps = ("Máris",)
        await rig.ask("Kapcsold fel!")
        assert (await rig.run())[-1] == "turn_end:ok:listen"
        assert rig.brain.offered == switch.functions and len(rig.brain.prompts) == 1
        assert switch.ran == [(1, "Kapcsold fel!", 1)]
        assert switch.said == ["settles", "asked"]
        assert answer(rig) == "Máris Kész van. Jó?"


async def test_an_answer_to_the_tool_asks_no_model() -> None:
    async with conversation() as rig:
        switch = equipped(rig)
        switch.answers = True
        await rig.ask("Igen.")
        assert (await rig.run())[-1] == "turn_end:ok:listen"
        assert rig.brain.prompts == [] and switch.ran == [(1, "Igen.", 0)]
        assert answer(rig) == "Kész van. Jó?"


async def test_a_cancel_during_the_effect_ends_the_turn() -> None:
    async with conversation() as rig:
        switch = equipped(rig)
        switch.stuck = asyncio.Event()
        rig.brain.steps = ()
        await rig.ask("Kapcsold fel!")
        await rig.run(SECOND)
        assert len(switch.ran) == 1
        rig.robot.act("cancel", reason="button")
        await rig.run(SECOND)
        assert rig.ended and "asked" not in switch.said and not answer(rig)


async def test_nothing_is_said_if_the_turn_ends_with_the_effect() -> None:
    """The fence is dead a step before the cancellation arrives."""
    async with conversation() as rig:
        switch = equipped(rig)
        rig.brain.steps = ()
        switch.during = lambda: rig.session.cancel(rig.fence, rig.wire.frame("cancel"))
        await rig.ask("Kapcsold fel!")
        await rig.run(SECOND)
        assert len(switch.ran) == 1 and rig.mouth.said == [] and rig.ended


async def test_a_question_that_was_cut_off_was_not_asked() -> None:
    async with conversation() as rig:
        switch = equipped(rig)
        rig.brain.steps = ()
        await rig.ask("Kapcsold fel!")
        await rig.run(200_000)
        rig.robot.act("cancel", reason="button")
        await rig.run()
        assert len(switch.ran) == 1 and "asked" not in switch.said


@pytest.mark.parametrize("text", ["Robi?", "Viszlát!"])
async def test_our_own_phrases_give_the_question_up(text: str) -> None:
    async with conversation() as rig:
        switch = equipped(rig)
        await rig.ask(text)
        await rig.run()
        assert switch.said[0] == "forget" and switch.ran == []


async def test_the_functions_take_their_room_from_the_history() -> None:
    async with conversation() as rig:
        switch = equipped(rig)
        rig.brain.calls = ()
        for _ in range(2):
            await rig.ask("Miért?")
            await rig.run()
        assert rig.brain.prompts[1].context
        switch.size = TEXT_BYTES
        await rig.ask("Miért?")
        await rig.run()
        assert rig.brain.prompts[2].context == ""
