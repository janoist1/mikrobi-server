"""Contract of one turn's recognition: bound, windows, retry and fence."""

import asyncio

import pytest
from hypothesis import given
from hypothesis import strategies as st

from mikrobi.providers.asr.double import Script, ScriptedRecognizer
from mikrobi.providers.asr.phrases import PhraseSet
from mikrobi.providers.asr.ports import ENDED, FAILED, Event, Failure, RecognitionError, Result
from mikrobi.providers.asr.turn import BRIDGE_BYTES, FINAL_US, MAX_AUDIO_BYTES, MAX_TEXT
from tests.harness.clock import settle
from tests.sv_012.bench import (
    CHUNK,
    SCOPE,
    Manual,
    failed,
    final,
    finishing,
    partial,
    replayed,
    turn,
)


@pytest.mark.asyncio
async def test_scripted_turn_reports_fresh_text() -> None:
    script = Script(
        (partial("kapcsold", 100), partial("kapcsold fel", 200), final("Kapcsold fel.", 300))
    )
    async with turn() as t:
        recognizer = ScriptedRecognizer(script)
        idle = t.clock.pending
        heard = t.recognize(recognizer)
        assert heard.hypothesis is None
        await t.play(heard, 80)
        assert heard.hypothesis is None
        await t.play(heard, 40)
        early = heard.hypothesis
        assert early and (early.text, early.final) == ("kapcsold", False)
        assert (early.covered_us, early.updated_us) == (100_000, 80_000)
        await t.play(heard, 100)
        later = heard.hypothesis
        assert later and (later.text, later.covered_us) == ("kapcsold fel", 200_000)
        await t.play(heard, 100)
        done = heard.hypothesis
        assert done and done.final and done.updated_us == 280_000
        result = await heard.finish(voiced_us=300_000)
        assert (result.text, result.final, result.covered_us) == ("Kapcsold fel.", True, 300_000)
        assert not result.retried and recognizer.closed and heard.hypothesis is None
        assert t.session.live(t.fence) and not heard.alarmed
        assert t.session.trace.markers["server_asr_final"] == t.clock.now + 1
        assert not heard.feed(CHUNK)
        with pytest.raises(RuntimeError):
            await heard.finish(voiced_us=0)
        await settle()
        assert t.clock.pending == idle  # No timer stays behind in the live turn.
        assert t.session.peer_cancel(t.fence, "ack")
        await settle()
        # A later abort finds no speech work to cancel.
        assert t.session.trace.markers.get("server_asr_cancel_dispatched") is None


@pytest.mark.asyncio
async def test_one_recognizer_per_turn_even_after_the_result() -> None:
    async with turn() as t:
        heard = t.recognize(ScriptedRecognizer(Script()))
        with pytest.raises(RecognitionError, match="refused"):
            t.recognize(Manual())
        await heard.finish(voiced_us=0)
        with pytest.raises(RecognitionError, match="refused"):
            t.recognize(Manual())


@pytest.mark.asyncio
async def test_event_order_and_coverage() -> None:
    async with turn() as t:
        manual = Manual()
        heard = t.recognize(manual)
        await t.play(heard, 1_000)
        emit = manual.emits[0]
        for event, text in (
            (partial("egy", 300), "egy"),
            (final("Egy.", 400), "Egy."),
            (partial("egy", 350), "Egy."),  # Late partial of the finished segment.
            (final("Egy.", 400), "Egy."),  # The same final twice.
            (partial("ketto", 550), "Egy. ketto"),
            (final("", 400), "Egy. ketto"),  # A repeat without text erases nothing.
            (partial("", 560), "Egy. ketto"),
            (partial("  kettő \n", 600), "Egy. kettő"),
            (partial("ketten", 600), "Egy. ketten"),
            (final("", 700), "Egy."),  # Nothing understood in that segment after all.
            (final("Három.", 99_000), "Egy. Három."),
        ):
            emit(event)
            now = heard.hypothesis
            assert now and now.text == text
            assert now.final is (text in ("Egy.", "Egy. Három."))
        assert now and now.final and now.covered_us == 1_000_000  # Not beyond the audio.
        emit(partial("vég", -5))
        emit(partial("vég", 1_000))
        assert heard.hypothesis == now


@pytest.mark.parametrize(
    ("ms", "voiced", "since", "expected"),
    [
        (1_500, 500_000, None, True),
        (1_500, 500_000, 2_000_000, True),
        (1_480, 500_000, None, False),
        (1_500, 499_999, None, False),
        (1_500, 500_000, 1_999_999, False),
    ],
)
@pytest.mark.parametrize("nothing", [None, final("", 900), final(" ... ", 900)])
@pytest.mark.asyncio
async def test_eligible_empty_stream_retries_once(
    ms: int, voiced: int, since: int | None, expected: bool, nothing: Event | None
) -> None:
    async with turn() as t:
        manual = Manual()
        heard = t.recognize(manual, PhraseSet(SCOPE, ("Mikrobi",)))
        fed = b""
        for i in range(ms // 20):
            chunk = i.to_bytes(2, "big") * 320
            fed += chunk
            assert heard.feed(chunk)
            await t.clock.advance(20_000)
        task = finishing(heard, voiced, since)
        await settle()
        if nothing:
            manual.emits[0](nothing)
        manual.emits[0](ENDED)
        await settle()
        assert replayed(manual) is expected
        if expected:
            assert manual.audio == [fed, fed]
            assert manual.phrases == [("Mikrobi",)] * 2 and not manual.closes
            manual.emits[1](ENDED)
            await settle()
        assert task.done() and len(manual.audio) == 1 + expected
        result = await task
        assert (result.text, result.retried, result.final) == ("", expected, True)
        assert manual.closes == 1
        assert t.session.live(t.fence)


@pytest.mark.asyncio
async def test_text_is_never_retried() -> None:
    async with turn() as t:
        recognizer = ScriptedRecognizer(Script((final("Igen.", 900),)), Script())
        heard = t.recognize(recognizer)
        await t.play(heard, 2_000)
        result = await heard.finish(voiced_us=2_000_000)
        assert (result.text, result.retried) == ("Igen.", False)


@pytest.mark.asyncio
async def test_bridge_overflow_is_visible_loss() -> None:
    async with turn() as t:
        manual = Manual()
        manual.gates["write"].clear()
        heard = t.recognize(manual)
        assert heard.feed(bytes(BRIDGE_BYTES - 2))
        await settle()  # The held write still counts as waiting audio.
        assert heard.feed(b"\0\0") and t.session.live(t.fence)
        assert not heard.feed(b"\0\0")
        assert not t.session.live(t.fence) and manual.closes == 1
        assert t.counters["drops"] == 1
        await failed(t, heard, Failure.LOST)


@pytest.mark.asyncio
async def test_age_alarm_then_stall() -> None:
    async with turn() as t:
        manual = Manual()
        manual.gates["write"].clear()
        heard = t.recognize(manual)
        await t.clock.advance(130_000)
        assert heard.feed(CHUNK)
        await t.clock.advance(499_999)
        assert not heard.alarmed
        await t.clock.advance(1)
        assert heard.alarmed and t.counters["server_queue_age_us"] == 500_000
        await t.clock.advance(299_999)
        assert t.session.live(t.fence)
        await t.clock.advance(1)
        assert t.counters["timeouts"] == 1
        await failed(t, heard, Failure.STALLED)


@pytest.mark.asyncio
async def test_recovered_lag_loses_nothing() -> None:
    async with turn() as t:
        manual = Manual()
        manual.gates["write"].clear()
        heard = t.recognize(manual)
        await t.play(heard, 700)
        manual.gates["write"].set()
        await t.play(heard, 1_300)
        assert heard.alarmed and t.session.live(t.fence)
        assert len(manual.audio[0]) == 2_000 * 32


@pytest.mark.parametrize(
    ("gate", "window", "text", "outcome"),
    [
        ("begin", 800_000, None, Failure.STALLED),
        ("end", 800_000, None, Failure.STALLED),
        (None, FINAL_US, None, Failure.STALLED),
        (None, FINAL_US, "...", Failure.STALLED),
        (None, FINAL_US, "igen", "igen"),
        ("end", 800_000, "igen", "igen"),
    ],
)
@pytest.mark.asyncio
async def test_silent_recognizer_gets_its_whole_window(
    gate: str | None, window: int, text: str | None, outcome: Failure | str
) -> None:
    async with turn() as t:
        manual = Manual()
        heard = t.recognize(manual)
        if gate:
            manual.gates[gate].clear()
        task = finishing(heard)
        await settle()
        if text:
            manual.emits[0](partial(text, 0))
        await t.clock.advance(window - 1)
        assert not task.done() and t.session.live(t.fence)
        await t.clock.advance(1)
        assert task.done() and t.counters["timeouts"] == 1
        if isinstance(outcome, Failure):
            with pytest.raises(RecognitionError, match=outcome.value):
                await task
            assert not t.session.live(t.fence) and manual.closes == 1
        else:
            result = await task
            assert (result.text, result.final) == (outcome, False)


@pytest.mark.parametrize("retry", [False, True])
@pytest.mark.parametrize("text", ["Igen.", ""])
@pytest.mark.asyncio
async def test_stream_that_ended_inside_a_stalled_end(retry: bool, text: str) -> None:
    """The outcome is there, but the call never returns. The window still closes the turn."""
    async with turn() as t:
        manual = Manual()
        heard = t.recognize(manual)
        await t.play(heard, 1_600)
        if retry:
            task = finishing(heard)
            await settle()
            manual.gates["end"].clear()
            manual.emits[0](ENDED)
            await settle()
        else:
            manual.gates["end"].clear()
            task = finishing(heard)
            await settle()
        assert manual.ends == retry
        manual.emits[-1](final(text, 900))
        manual.emits[-1](ENDED)
        await t.clock.advance((2_000_000 if retry else 800_000) - 1)
        assert not task.done()
        await t.clock.advance(1)
        assert task.done() and manual.closes == 1 and t.counters["timeouts"] == 1
        if text:
            result = await task
            assert (result.text, result.final, result.retried) == (text, True, retry)
        else:
            with pytest.raises(RecognitionError, match="stalled"):
                await task
            assert not t.session.live(t.fence)


@pytest.mark.asyncio
async def test_finalized_text_stays_final_without_the_end() -> None:
    for events, text, whole in (
        ((final("Igen.", 100),), "Igen.", True),
        ((final("Igen.", 100), partial("de", 200)), "Igen. de", False),
    ):
        async with turn() as t:
            manual = Manual()
            heard = t.recognize(manual)
            await t.play(heard, 200)
            task = finishing(heard)
            await settle()
            for event in events:
                manual.emits[0](event)
            await t.clock.advance(FINAL_US)
            assert task.done() and t.counters["timeouts"] == 1
            result = await task
            assert (result.text, result.final) == (text, whole)


@pytest.mark.asyncio
async def test_waiting_audio_shortens_the_start_window() -> None:
    """A pre-roll of 500 ms leaves 300 ms, because the 800 ms bound covers both."""
    async with turn() as t:
        manual = Manual()
        manual.gates["begin"].clear()
        heard = t.recognize(manual)
        assert heard.feed(bytes(500 * 32))
        await t.play(heard, 300)
        assert t.session.live(t.fence)
        assert not heard.feed(CHUNK)
        await failed(t, heard, Failure.LOST)


@pytest.mark.asyncio
async def test_final_just_inside_the_window_counts() -> None:
    async with turn() as t:
        manual = Manual()
        heard = t.recognize(manual)
        await t.play(heard, 100)
        task = finishing(heard)
        await t.clock.advance(FINAL_US - 1)
        manual.emits[0](final("Igen.", 100))
        manual.emits[0](ENDED)
        t.clock.now += 1  # The timer is due before the wake of the answer runs.
        result = await task
        assert (result.text, result.final) == ("Igen.", True)
        assert not t.counters.get("timeouts")


@pytest.mark.asyncio
async def test_retry_window_covers_the_whole_retry() -> None:
    async with turn() as t:
        manual = Manual()
        heard = t.recognize(manual)
        await t.play(heard, 1_600)
        task = finishing(heard)
        await settle()
        manual.gates["write"].clear()
        manual.emits[0](ENDED)
        await t.clock.advance(1_000_000)
        manual.gates["write"].set()
        await t.clock.advance(999_999)
        assert manual.ends == 2 and not task.done()
        await t.clock.advance(1)
        assert task.done()
        with pytest.raises(RecognitionError, match="stalled"):
            await task
        assert len(manual.audio) == 2 and not t.session.live(t.fence)


@pytest.mark.parametrize("event", [FAILED, ENDED, final("a" * (MAX_TEXT + 1), 0)])
@pytest.mark.asyncio
async def test_provider_end_during_live_audio_fails(event: Event) -> None:
    async with turn() as t:
        manual = Manual()
        heard = t.recognize(manual)
        await t.play(heard, 100)
        manual.emits[0](partial("titok", 60))
        manual.emits[0](event)
        await settle()
        assert manual.closes == 1
        await failed(t, heard, Failure.PROVIDER)


@pytest.mark.asyncio
async def test_bad_pcm_and_audio_limit() -> None:
    async with turn() as t:
        heard = t.recognize(Manual())
        for bad in (b"", b"\0", bytearray(2)):
            with pytest.raises(ValueError):
                heard.feed(bad)  # type: ignore[arg-type]
        for _ in range(MAX_AUDIO_BYTES // BRIDGE_BYTES):
            assert heard.feed(bytes(BRIDGE_BYTES))
            await settle()
        assert heard.feed(bytes(MAX_AUDIO_BYTES % BRIDGE_BYTES))
        await settle()
        assert t.session.live(t.fence) and not heard.feed(b"\0\0")
        await failed(t, heard, Failure.LIMIT)


@pytest.mark.asyncio
async def test_no_text_in_reprs_or_errors() -> None:
    secret = "titok"
    async with turn() as t:
        manual = Manual()
        manual.fault = ValueError(secret)
        heard = t.recognize(manual, PhraseSet(SCOPE, (secret,)))
        await settle()
        manual.emits[0](partial(secret, 0))
        shown: list[object] = [heard.hypothesis, partial(secret, 0), PhraseSet(SCOPE, (secret,))]
        shown += [Script((final(secret, 0),)), Result(secret, True, 0, False), heard]
        assert heard.feed(CHUNK)
        await settle()
        with pytest.raises(RecognitionError) as caught:
            await heard.finish(voiced_us=0)
        assert not any(secret in repr(value) for value in [*shown, caught.value])
        assert caught.value.__cause__ is None and caught.value.__context__ is None
        assert secret not in repr(t.session.trace.snapshot())


@pytest.mark.asyncio
async def test_scripts_run_in_order_and_refuse_misuse() -> None:
    seen: list[Event] = []
    double = ScriptedRecognizer(Script((final("Egy.", 40), final("Kettő.", 20)), None))
    with pytest.raises(RecognitionError):
        await double.write(CHUNK)
    await double.begin((), seen.append)
    with pytest.raises(RecognitionError):
        await double.begin((), seen.append)
    await double.write(CHUNK)
    assert not seen
    await double.write(CHUNK)
    assert [event.text for event in seen] == ["Egy.", "Kettő."]
    await double.end()
    assert len(seen) == 2
    with pytest.raises(RecognitionError):
        await double.begin((), seen.append)


@given(st.lists(st.tuples(st.integers(1, 9_000), st.integers(0, 60)), max_size=40))
def test_audio_is_conserved_or_the_turn_fails(steps: list[tuple[int, int]]) -> None:
    """Any chunking and any recognizer pace: ordered audio, a hard bound, no silent loss."""

    async def run() -> None:
        async with turn() as t:
            manual = Manual()
            heard = t.recognize(manual)
            sent = b""
            for index, (samples, ms) in enumerate(steps):
                chunk = (index % 251 + 1).to_bytes(1, "big") * samples * 2
                manual.gates["write"].clear()
                await settle()
                waiting_now = len(sent) - len(manual.audio[0])
                fits = waiting_now + len(chunk) <= BRIDGE_BYTES
                assert heard.feed(chunk) is fits
                assert t.session.live(t.fence) is fits
                if not fits:
                    return
                sent += chunk
                await t.clock.advance(ms * 1_000)
                if index % 3 == 0:
                    manual.gates["write"].set()
                    await settle()
                    assert manual.audio[0] == sent
                if not t.session.live(t.fence):
                    assert t.counters["timeouts"] == 1
                    return
                assert sent.startswith(manual.audio[0])

    # A custom factory leaves the plugin's current loop alone.
    asyncio.run(run(), loop_factory=asyncio.new_event_loop)
