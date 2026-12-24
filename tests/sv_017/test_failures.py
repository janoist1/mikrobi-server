"""Every provider failure has one defined ending, and the next turn works."""

from collections.abc import Callable

import pytest

from mikrobi.dialogue.turn.speech import Speaker
from mikrobi.language.hu import replies
from mikrobi.language.hu.replies import APOLOGIES, CALLED, FAREWELLS, FILLERS
from mikrobi.sessions.core.ports import Child, Fence
from tests.harness.clock import settle
from tests.sv_017.doubles import Phrase
from tests.sv_017.rig import MS, SECOND, Rig, conversation

pytestmark = pytest.mark.asyncio
STALE = {"stale_effects", "stale_outputs"}


def deaf(rig: Rig) -> None:
    rig.ears.fails = True


def model_error(rig: Rig) -> None:
    rig.brain.failure = "error"


def model_cancelled(rig: Rig) -> None:
    """Gateway interface 3 at its total deadline."""
    rig.brain.failure = "cancelled"


def refused_speech(rig: Rig) -> None:
    rig.mouth.refusals = {"Jó napot": 99}


def fault(text: str, kind: str) -> Callable[[Rig], None]:
    def arrange(rig: Rig) -> None:
        rig.mouth.faults = {text: kind}

    return arrange


def filler_fault(rig: Rig) -> None:
    rig.brain.steps = (9 * SECOND, "Kész.")
    rig.mouth.faults = {FILLERS[0]: "read"}


@pytest.mark.parametrize(
    "arrange",
    [
        deaf,
        model_error,
        model_cancelled,
        refused_speech,
        fault("Jó", "open"),
        fault("Jó", "read"),
        fault("Jó", "cut"),
        filler_fault,
    ],
)
async def test_failure_after_the_start_cancels_the_turn(arrange: Callable[[Rig], None]) -> None:
    async with conversation() as rig:
        arrange(rig)
        await rig.ask("Mi újság?")
        flow = await rig.run()
        assert flow[-1] == "cancel:timeout"
        assert sum(step.startswith(("cancel", "turn_end")) for step in flow) == 1
        assert rig.ended and rig.clock.pending == 0
        rig.ears.fails, rig.brain.failure, rig.brain.steps = False, "", ("Újra itt.",)
        rig.mouth.refusals, rig.mouth.faults = {}, {}
        await rig.ask("És most?")
        assert (await rig.run())[-1] == "turn_end:ok:listen"


def dead_calls(rig: Rig) -> list[str]:
    """Record children and signals that a fenced turn still asks for."""
    calls: list[str] = []
    spawn, advance = rig.session.spawn, Speaker._advance

    def spawned(fence: Fence, child: Child) -> bool:
        if not rig.session.live(fence):
            calls.append("spawn")
        return spawn(fence, child)

    def advanced(speaker: Speaker[Phrase]) -> None:
        if not rig.session.live(rig.fence):
            calls.append("advance")
        advance(speaker)

    rig.session.spawn = spawned  # type: ignore[method-assign]
    rig.patch.setattr(Speaker, "_advance", advanced)
    return calls


@pytest.mark.parametrize("after", [500 * MS, 1_500 * MS])
@pytest.mark.parametrize("failure", ["error", "returns"])
async def test_model_that_fails_late_leaves_no_effect(after: int, failure: str) -> None:
    """Longer than the patience for a refusal, so nothing waits after the failure."""
    async with conversation() as rig:
        calls = dead_calls(rig)
        rig.brain.steps, rig.brain.failure = ("Egy. Két. Három. Négy", after), failure
        await rig.ask("Mi újság?")
        assert (await rig.run())[-1] == "cancel:timeout"
        assert not STALE & rig.session.trace.counters.keys() and calls == []


@pytest.mark.parametrize("after", [500 * MS, 1_500 * MS])
@pytest.mark.parametrize("filler", [False, True])
async def test_speech_that_fails_late_leaves_no_effect(after: int, filler: bool) -> None:
    async with conversation() as rig:
        calls = dead_calls(rig)
        rig.brain.steps = (9 * SECOND, "Kész.") if filler else ("Egy. Két. Három. Négy.",)
        rig.mouth.opening_us = after
        rig.mouth.faults = {FILLERS[0] if filler else "Egy": "open"}
        await rig.ask("Mi újság?")
        assert (await rig.run())[-1] == "cancel:timeout"
        assert rig.mouth.said == ([] if filler else ["Egy.", "Két."])
        assert not STALE & rig.session.trace.counters.keys() and calls == []


@pytest.mark.parametrize("provider", ["recognizer", "speech"])
async def test_result_after_the_fence_leaves_no_effect(provider: str) -> None:
    async with conversation() as rig:
        calls = dead_calls(rig)
        if provider == "recognizer":
            rig.ears.fails = "returns"
        else:
            rig.brain.steps, rig.mouth.faults = ("Egy. Kettő.",), {"Kettő": "late"}
        await rig.ask("Mi újság?")
        assert (await rig.run())[-1] == "cancel:timeout"
        assert not STALE & rig.session.trace.counters.keys() and calls == []


async def test_failure_in_the_middle_of_the_answer() -> None:
    async with conversation() as rig:
        rig.brain.steps = ("Első mondat. ", 300 * MS)
        rig.brain.failure = "error"
        await rig.ask("Mesélj!")
        flow = await rig.run()
        assert flow[-2:] == ["cue:Első mondat.", "cancel:timeout"]
        assert rig.talk.history.context(1_000) == ""


@pytest.mark.parametrize(
    ("steps", "refusals"),
    [(("Sosem hallod.",), 99), ((), 0), ((" ",), 0)],
    ids=["refused", "no-text", "blank"],
)
async def test_no_answer_gets_a_spoken_apology(steps: tuple[str, ...], refusals: int) -> None:
    async with conversation() as rig:
        rig.brain.steps, rig.brain.refusals = steps, refusals
        await rig.ask("Mi újság?")
        flow = await rig.run()
        assert flow[2:] == [
            "reply_begin:answer",
            "media_begin:answer",
            f"cue:{APOLOGIES[0]}",
            "media_end",
            "turn_end:failed:idle",
        ]
        assert rig.talk.history.context(1_000) == ""


async def test_silent_answer_gets_a_spoken_apology() -> None:
    async with conversation() as rig:
        rig.brain.steps, rig.mouth.faults = ("Hm. ", "Na."), {"Hm.": "mute", "Na.": "mute"}
        await rig.ask("Mi újság?")
        flow = await rig.run()
        assert f"cue:{APOLOGIES[0]}" in flow and flow[-1] == "turn_end:failed:idle"


async def test_silent_segment_inside_an_answer_is_skipped() -> None:
    async with conversation() as rig:
        rig.brain.steps, rig.mouth.faults = ("Egy. Hm. Kettő.",), {"Hm.": "mute"}
        await rig.ask("Számolj!")
        flow = await rig.run()
        assert [step for step in flow if step.startswith("cue")] == ["cue:Egy.", "cue:Kettő."]
        assert rig.talk.history.context(1_000).endswith("Válasz: Egy. Kettő.")


async def test_apology_after_a_filler() -> None:
    async with conversation() as rig:
        rig.brain.steps = (3 * SECOND,)
        await rig.ask("Mi újság?")
        flow = await rig.run()
        assert [s for s in flow if s.startswith("media_begin")] == [
            "media_begin:filler",
            "media_begin:answer",
        ]
        assert flow[-1] == "turn_end:failed:idle"


async def test_busy_gateway_is_asked_again() -> None:
    """After an abort the household's slot frees when the old transport is lost."""
    async with conversation() as rig:
        rig.brain.refusals = 10
        await rig.ask("Mi újság?")
        flow = await rig.run()
        assert flow[-1] == "turn_end:ok:listen" and len(rig.brain.prompts) == 1


async def test_busy_speech_is_asked_again() -> None:
    async with conversation() as rig:
        rig.mouth.refusals = {"Jó napot": 10}
        await rig.ask("Mi újság?")
        assert (await rig.run())[-1] == "turn_end:ok:listen"


@pytest.mark.parametrize("fault", ["refused", "mute"])
async def test_canned_phrase_that_cannot_be_spoken(fault: str) -> None:
    async with conversation() as rig:
        phrases = (*CALLED, *FAREWELLS, *APOLOGIES)
        if fault == "mute":
            rig.mouth.faults = dict.fromkeys(phrases, "mute")
        else:
            rig.mouth.refusals = dict.fromkeys(phrases, 99)
        rig.brain.steps = ()
        rig.greet()
        assert await rig.run() == ["reply_begin:greeting", "turn_end:failed:listen"]
        for text, following in (("Robi!", "listen"), ("Mi az?", "idle"), ("Viszlát!", "sleep")):
            await rig.ask(text)
            assert (await rig.run())[-1] == f"turn_end:failed:{following}"


async def test_refused_phrase_leaves_no_other_part_behind(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(replies, "CALLED", ("Igen; mondd; hallgatlak!",))
    async with conversation() as rig:
        rig.mouth.refusals = {"Igen": 99}
        rig.greet()
        assert await rig.run() == ["reply_begin:greeting", "turn_end:failed:listen"]
        assert rig.mouth.said == ["mondd;"]


async def test_refusal_inside_a_playing_phrase_cancels(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(replies, "CALLED", ("Igen; mondd!",))
    async with conversation() as rig:
        rig.mouth.refusals = {"mondd": 99}
        rig.greet()
        assert (await rig.run())[-1] == "cancel:timeout"


async def test_refused_filler_is_dropped() -> None:
    async with conversation() as rig:
        rig.brain.steps = (4 * SECOND, "Kész.")
        rig.mouth.refusals = {FILLERS[0]: 1}
        await rig.ask("Miért kék az ég?")
        flow = await rig.run()
        assert "media_begin:filler" not in flow and rig.mouth.fillers == []
        assert flow[-1] == "turn_end:ok:listen"


async def test_stalled_upload_is_not_silence() -> None:
    async with conversation() as rig:
        rig.listen()
        await rig.hear(1_000, voiced=True)
        await rig.run(2 * SECOND - 1)
        assert rig.robot.flow == [] and "timeouts" not in rig.session.trace.counters
        assert await rig.run(1) == ["cancel:timeout"]
        assert rig.session.trace.counters["timeouts"] == 1
        assert rig.brain.prompts == [] and rig.ears.calls == []


async def test_audio_just_before_the_stall_limit_counts() -> None:
    async with conversation() as rig:
        rig.listen()
        await rig.run(2 * SECOND - 1)
        rig.robot.act("frame", valid=320, payload="", work=rig.robot.work)
        assert await rig.run(1) == []
        assert await rig.run(20 * MS) == ["cancel:timeout"]


async def test_trickling_upload_ends_too() -> None:
    """Ten percent of real time never looks idle, but it falls behind."""
    async with conversation() as rig:
        rig.listen()
        for _ in range(11):
            rig.robot.act("frame", valid=320, payload="voice", work=rig.robot.work)
            await rig.clock.advance(200 * MS)
        await rig.run(100 * MS)
        assert rig.robot.flow == ["cancel:timeout"]


async def test_upload_behind_a_slow_network_may_catch_up() -> None:
    async with conversation() as rig:
        rig.ears.text = "Mi újság?"
        rig.listen()
        await rig.run(1_500 * MS)
        for _ in range(60):
            rig.robot.act("frame", valid=320, payload="voice", work=rig.robot.work)
            await settle()
        await rig.hear(3_000)
        assert (await rig.run())[-1] == "turn_end:ok:listen"


async def test_missing_media_cancels_with_its_reason() -> None:
    async with conversation() as rig:
        rig.listen()
        await rig.hear(100, voiced=True)
        rig.wire.samples += 320
        await rig.hear(100, voiced=True)
        assert await rig.run(0) == ["cancel:media_gap"]
        assert rig.ears.calls == []


@pytest.mark.parametrize(("ready", "end"), [(0, "ok:listen"), (1, "")])
async def test_first_reply_audio_within_thirty_seconds(ready: int, end: str) -> None:
    async with conversation() as rig:
        rig.mouth.opening_us = 28 * SECOND
        rig.ears.late_us = 2 * SECOND - 1 + ready
        await rig.ask("Robi!")
        flow = await rig.run(40 * SECOND)
        assert flow[-1] == (f"turn_end:{end}" if end else "cancel:timeout")
        assert rig.session.trace.counters.get("timeouts", 0) == ready


async def test_a_filler_does_not_hide_a_missing_answer() -> None:
    async with conversation() as rig:
        rig.brain.steps = (60 * SECOND, "Kész.")
        await rig.ask("Miért kék az ég?")
        await rig.run(30 * SECOND - 1)
        assert rig.robot.flow[-1] == "media_end"
        assert (await rig.run(1))[-1] == "cancel:timeout"
