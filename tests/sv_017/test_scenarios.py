"""The scenarios of the task card. The robot checks every frame against the v1 model."""

import pytest

from mikrobi.dialogue.turn.capture import NO_SPEECH_SAMPLES
from mikrobi.language.hu.replies import CALLED, FAREWELLS, FILLERS
from tests.sv_017.rig import MS, SECOND, conversation

pytestmark = pytest.mark.asyncio


async def test_wake_then_follow_up() -> None:
    async with conversation() as rig:
        rig.greet()
        assert await rig.run() == [
            "reply_begin:greeting",
            "media_begin:greeting",
            f"cue:{CALLED[0]}",
            "media_end",
            "turn_end:ok:listen",
        ]
        assert rig.brain.prompts == []
        await rig.ask("Mesélsz a holdról?")
        assert await rig.run() == [
            "listen_close:endpoint",
            "transcript:Mesélsz a holdról?",
            "reply_begin:answer",
            "media_begin:answer",
            "cue:Jó napot!",
            "media_end",
            "turn_end:ok:listen",
        ]
        await rig.ask("És a napról?")
        assert (await rig.run())[-1] == "turn_end:ok:listen"
        first, second = rig.brain.prompts
        assert first.context == ""
        assert second.context == "Kérdés: Mesélsz a holdról?\nVálasz: Jó napot!"
        assert second.text == "És a napról?"


async def test_call_by_name_needs_no_model() -> None:
    async with conversation() as rig:
        await rig.ask("Hé, Robi!")
        flow = await rig.run()
        assert flow[2:4] == ["reply_begin:answer", "media_begin:answer"]
        assert flow[4] == f"cue:{CALLED[0]}" and flow[-1] == "turn_end:ok:listen"
        await rig.ask("Robi?")
        assert f"cue:{CALLED[1]}" in await rig.run()
        assert rig.brain.prompts == [] and not rig.talk.history.started


async def test_farewell_sleeps_without_model() -> None:
    async with conversation() as rig:
        await rig.ask("Mi újság?")
        await rig.run()
        await rig.ask("Köszi Robi, menj aludni.")
        flow = await rig.run()
        assert flow[-1] == "turn_end:ok:sleep" and f"cue:{FAREWELLS[0]}" in flow
        assert len(rig.brain.prompts) == 1
        assert not rig.talk.history.started, "the next conversation starts fresh"


async def test_szia_opens_and_closes_a_conversation() -> None:
    async with conversation() as rig:
        await rig.ask("Szia!")
        assert (await rig.run())[-1] == "turn_end:ok:listen"
        assert [p.text for p in rig.brain.prompts] == ["Szia!"]
        await rig.ask("Szia!")
        assert (await rig.run())[-1] == "turn_end:ok:sleep"
        assert len(rig.brain.prompts) == 1


async def test_silence_ends_the_upload_after_eight_seconds() -> None:
    async with conversation() as rig:
        rig.listen()
        await rig.hear(7_980)
        assert rig.robot.flow == []
        await rig.hear(20)
        assert await rig.run(0) == ["listen_close:timeout", "turn_end:empty:idle"]
        assert rig.brain.prompts == [] and rig.mouth.said == []
        assert rig.ears.ended == 1


async def test_a_word_that_starts_late_is_not_cut_off() -> None:
    async with conversation() as rig:
        rig.listen()
        rig.ears.text = "Halló, itt vagyok!"
        await rig.hear(7_960)
        await rig.hear(600, voiced=True)
        assert rig.robot.uploading
        await rig.hear(3_000)
        assert (await rig.run())[-1] == "turn_end:ok:listen"


async def test_noise_without_words_ends_the_listening_as_late_as_silence() -> None:
    async with conversation() as rig:
        heard = 0
        for _ in range(2):  # The second round shows that the count starts again.
            following, heard = "listen", 0
            while following == "listen":
                await rig.ask("...")
                heard += rig.wire.samples
                following = "listen" if heard < NO_SPEECH_SAMPLES else "idle"
                assert await rig.run(0) == ["listen_close:endpoint", f"turn_end:empty:{following}"]
            assert heard > rig.wire.samples * 2
        assert rig.brain.prompts == [] and rig.mouth.said == []


async def test_words_reset_the_empty_count() -> None:
    async with conversation() as rig:
        for text, end in (("", "empty:listen"), ("Mi az?", "ok:listen"), ("", "empty:listen")):
            await rig.ask(text)
            assert (await rig.run())[-1] == f"turn_end:{end}"


async def test_manual_upload_never_reopens() -> None:
    async with conversation() as rig:
        for text, end in (("Mi az?", "ok:idle"), ("Robi!", "ok:idle"), ("", "empty:idle")):
            await rig.ask(text, mode="manual")
            flow = await rig.run()
            assert flow[-1] == f"turn_end:{end}"
            assert not any(step.startswith("listen_close") for step in flow)


async def test_manual_upload_may_stay_silent_until_the_limit() -> None:
    async with conversation() as rig:
        rig.listen("manual")
        await rig.hear(29_980)
        assert rig.robot.flow == []
        await rig.hear(100)
        assert await rig.run(0) == ["listen_close:timeout", "turn_end:empty:idle"]


async def test_delayed_model_gets_one_filler_that_drains_first() -> None:
    async with conversation() as rig:
        rig.brain.steps = (9 * SECOND, "Kész. ", "Itt a válasz.")
        await rig.ask("Miért kék az ég?")
        assert (await rig.run(2_499 * MS))[-1] == "reply_begin:answer"
        flow = await rig.run()
        assert flow[3:] == [
            "media_begin:filler",
            f"cue:{FILLERS[0]}",
            "media_end",
            "media_begin:answer",
            "cue:Kész.",
            "cue:Itt a válasz.",
            "media_end",
            "turn_end:ok:listen",
        ]
        assert rig.mouth.fillers == [FILLERS[0]]
        assert rig.robot.played("filler") == [len(FILLERS[0]) * 1200]
        assert rig.robot.played("answer") == [len("Kész.Itt a válasz.") * 1200]
        assert rig.talk.history.context(10_000).endswith("Válasz: Kész. Itt a válasz.")
        await rig.ask("És miért?")
        assert f"cue:{FILLERS[1]}" in await rig.run()


async def test_answer_that_comes_during_the_filler_waits_for_its_drain() -> None:
    async with conversation() as rig:
        rig.brain.steps = (2_600 * MS, "Egy. Két. Három. Négy.")
        await rig.ask("Számolj!")
        flow = await rig.run()
        assert flow.index("media_begin:answer") > flow.index("media_end")
        assert flow[-1] == "turn_end:ok:listen"
        assert rig.mouth.most == 2


@pytest.mark.parametrize(("delay", "fillers"), [(2_500 * MS, 0), (2_500 * MS + 1, 1)])
async def test_filler_at_the_limit(delay: int, fillers: int) -> None:
    async with conversation() as rig:
        rig.brain.steps = (delay, "Itt vagyok. ", "Kész.")
        await rig.ask("Hol vagy?")
        flow = await rig.run()
        assert flow.count("media_begin:filler") == len(rig.mouth.fillers) == fillers
        assert flow[-1] == "turn_end:ok:listen"


async def test_answer_and_filler_limit_in_the_same_pass() -> None:
    async with conversation() as rig:
        rig.brain.steps = (2_500 * MS, "Itt vagyok. ", "Kész.")
        await rig.ask("Hol vagy?")
        await rig.run(2_490 * MS)
        rig.burst(20 * MS)
        assert "media_begin:filler" not in await rig.run()


async def test_recognition_time_counts_towards_the_filler() -> None:
    async with conversation() as rig:
        rig.ears.late_us, rig.brain.steps = 2 * SECOND, (9 * SECOND, "Kész.")
        await rig.ask("Miért kék az ég?")
        assert "media_begin:filler" not in await rig.run(2_499 * MS)
        assert "media_begin:filler" in await rig.run(1 * MS)
        await rig.run()


async def test_no_filler_before_a_slow_empty_result() -> None:
    async with conversation() as rig:
        rig.ears.late_us = 5 * SECOND
        await rig.ask("")
        assert await rig.run() == ["listen_close:endpoint", "turn_end:empty:listen"]
        assert rig.mouth.fillers == []


async def test_exit_during_synthesis() -> None:
    """The button stops the answer. The farewell after it needs no model."""
    async with conversation() as rig:
        rig.brain.steps = ("Első mondat. Második mondat. ", 5 * SECOND, "Harmadik.")
        await rig.ask("Mi újság?")
        await rig.run(300 * MS)
        assert rig.mouth.open == 2 and rig.robot.played("answer")[0] > 0
        rig.robot.act("cancel", reason="button")
        await rig.run(0)
        assert rig.ended and rig.mouth.open == 0 and rig.clock.pending == 0
        assert rig.robot.flow[-1] == "cancelled"
        rig.ears.text = "Szia Robi!"
        await rig.ask("Szia Robi!")
        flow = await rig.run()
        assert flow[-1] == "turn_end:ok:sleep"
        assert rig.robot.stale == [] and len(rig.brain.prompts) == 1


async def test_synthesis_runs_one_segment_ahead() -> None:
    async with conversation() as rig:
        rig.brain.steps = ("Egy. Kettő. Három. Négy.",)
        await rig.ask("Számolj!")
        await rig.run(0)
        assert rig.mouth.said == ["Egy.", "Kettő."]
        flow = await rig.run()
        assert [s for s in flow if s.startswith("cue")] == [
            "cue:Egy.", "cue:Kettő.", "cue:Három.", "cue:Négy.",
        ]  # fmt: skip
        assert rig.mouth.most == 2
        assert rig.robot.played("answer") == [len("Egy.Kettő.Három.Négy.") * 1200]


async def test_markers_of_a_question() -> None:
    async with conversation() as rig:
        await rig.ask("Mi újság?")
        trace = rig.session.trace
        await rig.run()
        for name in (
            "server_endpoint_decided",
            "server_asr_final",
            "server_first_speakable_segment",
        ):
            assert trace.markers[name] is not None, name
        assert "timeouts" not in trace.counters


async def test_our_own_phrases_are_no_speakable_segment() -> None:
    async with conversation() as rig:
        rig.brain.steps = ()
        await rig.ask("Mi újság?")
        trace = rig.session.trace
        assert (await rig.run())[-1] == "turn_end:failed:idle"
        assert trace.markers["server_first_speakable_segment"] is None


async def test_nothing_follows_a_stream_before_its_drain() -> None:
    """The robot holds its reports. Filler, answer and turn_end each wait for them."""
    async with conversation() as rig:
        rig.brain.steps = (3 * SECOND, "Kész.")
        await rig.ask("Miért kék az ég?")
        rig.robot.playing = False
        for role, following in (("filler", "media_begin:answer"), ("answer", "turn_end:ok:listen")):
            flow = await rig.run(6 * SECOND)
            assert flow[-1] == "media_end" and f"media_begin:{role}" in flow
            assert following not in flow
            rig.robot.render(report=False)  # Only the drain is reported.
            assert following in await rig.run(0)


async def test_filler_leaves_the_markers_of_the_answer_alone() -> None:
    async with conversation() as rig:
        rig.brain.steps = (4 * SECOND, "Kész.")
        await rig.ask("Miért kék az ég?")
        await rig.run(3 * SECOND)
        assert rig.robot.flow[-1].startswith("cue")
        assert rig.session.trace.markers["server_first_speakable_segment"] is None
        await rig.run()
