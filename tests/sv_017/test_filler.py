"""A filler never delays, cuts or fails an answer that is ready."""

import pytest

from mikrobi.dialogue.turn.speech import FILLER_AHEAD, Filler
from mikrobi.language.hu import replies
from mikrobi.language.hu.replies import FILLERS
from tests.sv_017.doubles import CHAR_SAMPLES, Phrase
from tests.sv_017.rig import MS, SECOND, conversation

pytestmark = pytest.mark.asyncio
LIMIT = 2_500 * MS


@pytest.mark.parametrize("fault", ["", "open"])
@pytest.mark.parametrize("opening", [150 * MS, 8 * SECOND, 60 * SECOND])
async def test_answer_does_not_wait_for_a_filler_without_sound(opening: int, fault: str) -> None:
    async with conversation() as rig:
        rig.brain.steps = (LIMIT + 100 * MS, "Itt a válasz.")
        rig.mouth.faults = {FILLERS[0]: fault}
        rig.mouth.opening_us = opening
        await rig.ask("Miért kék az ég?")
        await rig.run(LIMIT + 90 * MS)
        assert rig.mouth.fillers == [FILLERS[0]] and rig.mouth.open == 1
        rig.mouth.opening_us = 0
        flow = await rig.run(10 * MS)
        assert flow[-2:] == ["media_begin:answer", "cue:Itt a válasz."]
        assert "media_begin:filler" not in flow and rig.mouth.open == 1
        assert (await rig.run(90 * SECOND))[-1] == "turn_end:ok:listen"
        assert "timeouts" not in rig.session.trace.counters and rig.errors == []


async def test_answer_one_pass_after_the_limit_needs_no_filler() -> None:
    """The filler is chosen, but its request did not start yet."""
    async with conversation() as rig:
        rig.brain.steps = (9 * SECOND, "Kész.")
        await rig.ask("Miért kék az ég?")
        await rig.run(LIMIT - 1)
        fill = rig.turn._speaker.fill

        def answered(filler: object) -> None:
            fill(filler)  # type: ignore[arg-type]
            assert rig.brain.emit and rig.brain.emit(rig.fence, "Itt vagyok. ")

        rig.turn._speaker.fill = answered  # type: ignore[method-assign]
        flow = await rig.run()
        assert rig.mouth.fillers == [] and "media_begin:filler" not in flow
        assert flow[-1] == "turn_end:ok:listen"


async def test_sound_and_answer_in_the_same_pass() -> None:
    async with conversation() as rig:
        rig.brain.steps = (9 * SECOND, "Kész.")
        await rig.ask("Miért kék az ég?")
        await rig.run(LIMIT - 1)
        ready = Filler.ready

        async def answered(filler: Filler[Phrase]) -> bool:
            sound = await ready(filler)
            assert sound and rig.brain.emit and rig.brain.emit(rig.fence, "Itt vagyok. ")
            return sound

        patch = pytest.MonkeyPatch()
        patch.setattr(Filler, "ready", answered)
        await rig.run(1)
        patch.undo()
        flow = await rig.run()
        assert "media_begin:filler" not in flow and flow[-1] == "turn_end:ok:listen"


async def test_apology_does_not_wait_for_a_filler_without_sound() -> None:
    async with conversation() as rig:
        rig.brain.steps, rig.mouth.opening_us = (LIMIT + 100 * MS,), 8 * SECOND
        await rig.ask("Miért kék az ég?")
        await rig.run(LIMIT + 90 * MS)
        rig.mouth.opening_us = 0
        flow = await rig.run(10 * MS)
        assert "media_begin:answer" in flow and "media_begin:filler" not in flow
        assert (await rig.run())[-1] == "turn_end:failed:idle"


async def test_failure_of_a_playing_filler_spares_a_ready_answer() -> None:
    """Five parts arrive, then the provider stalls and would fail after a second."""
    async with conversation() as rig:
        rig.mouth.gaps, rig.mouth.faults = {FILLERS[0]: (5, SECOND)}, {FILLERS[0]: "read"}
        rig.brain.steps = (LIMIT + 200 * MS, "Itt a válasz.")
        await rig.ask("Miért kék az ég?")
        flow = await rig.run(60 * SECOND)
        assert rig.robot.played("filler") == [5 * CHAR_SAMPLES]
        assert flow[-1] == "turn_end:ok:listen" and rig.errors == []


async def test_filler_that_arrived_is_not_cut_off() -> None:
    async with conversation() as rig:
        rig.brain.steps = (LIMIT + 200 * MS, "Itt a válasz.")
        await rig.ask("Miért kék az ég?")
        await rig.run()
        assert rig.robot.played("filler") == [len(FILLERS[0]) * CHAR_SAMPLES]


async def test_filler_of_several_parts(monkeypatch: pytest.MonkeyPatch) -> None:
    """A later part that is refused ends the filler, not the turn."""
    monkeypatch.setattr(replies, "FILLERS", ("Egy pillanat; gondolkodom.",))
    async with conversation() as rig:
        rig.brain.steps = (6 * SECOND, "Kész.")
        await rig.ask("Miért kék az ég?")
        cues: list[tuple[int, str | None, str]] = []
        rig.wire.cue = lambda *cue: cues.append(cue)  # type: ignore[method-assign]
        await rig.run()
        assert [cue[0] for cue in cues[:2]] == [0, len("Egy pillanat;") * CHAR_SAMPLES]
        assert [cue[2] for cue in cues[:2]] == ["Egy pillanat;", "gondolkodom."]
        rig.mouth.refusals = {"gondolkodom": 1}
        await rig.ask("Miért kék az ég?")
        flow = await rig.run()
        assert "cue:Egy pillanat;" in flow and "cue:gondolkodom." not in flow
        assert flow[-1] == "turn_end:ok:listen"


@pytest.mark.parametrize("part", [CHAR_SAMPLES, 1_100])
async def test_filler_is_read_ahead_within_a_bound(
    monkeypatch: pytest.MonkeyPatch, part: int
) -> None:
    long = "a" * 250 + "."
    monkeypatch.setattr(replies, "FILLERS", (long,))
    async with conversation() as rig:
        rig.mouth.part = part
        rig.brain.steps = (15 * SECOND, "Kész.")
        await rig.ask("Miért kék az ég?")
        most = 0
        for _ in range(100):
            await rig.run(100 * MS)
            if rig.turn._filler:
                most = max(most, rig.turn._filler._ahead)
        assert FILLER_AHEAD - 2 * part < most <= FILLER_AHEAD
        assert (await rig.run())[-1] == "turn_end:ok:listen"
        assert rig.robot.played("filler") == [len(long) * part]
