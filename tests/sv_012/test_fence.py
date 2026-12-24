"""Fences, scopes and races of one turn's recognition."""

import asyncio
from collections.abc import Callable
from threading import Thread

import pytest

from mikrobi.identity.principals import Scope
from mikrobi.providers.asr.double import Script, ScriptedRecognizer
from mikrobi.providers.asr.phrases import PhraseSet
from mikrobi.providers.asr.ports import ENDED, FAILED, Event, Failure, RecognitionError
from mikrobi.providers.asr.turn import FINAL_US
from tests.harness.clock import settle
from tests.sv_006.test_session import waiting
from tests.sv_012.bench import (
    CHUNK,
    SCOPE,
    Manual,
    Turn,
    failed,
    final,
    finishing,
    partial,
    replayed,
    turn,
    wake_late,
)


@pytest.mark.asyncio
async def test_retry_text_wins_and_first_attempt_is_fenced() -> None:
    async with turn() as t:
        manual = Manual()
        heard = t.recognize(manual)
        await t.play(heard, 1_600)
        task = finishing(heard)
        await settle()
        manual.emits[0](ENDED)
        await settle()
        before = t.counters.get("stale_effects", 0)
        manual.emits[0](final("Késői.", 500))
        manual.emits[0](FAILED)
        await settle()
        assert t.counters["stale_effects"] == before + 2 and heard.hypothesis is None
        manual.emits[1](final("Hallasz engem?", 1_200))
        manual.emits[1](ENDED)
        result = await task
        assert (result.text, result.retried) == ("Hallasz engem?", True)


@pytest.mark.asyncio
async def test_late_final_after_outcome_and_after_abort() -> None:
    async with turn() as t:
        manual = Manual()
        heard = t.recognize(manual)
        await t.play(heard, 100)
        task = finishing(heard)
        await settle()
        manual.emits[0](partial("igen", 100))
        await t.clock.advance(FINAL_US)
        result = await task
        assert (result.text, result.final) == ("igen", False)
        manual.emits[0](final("Nem.", 100))
        assert heard.hypothesis is None and result.text == "igen"
        assert t.counters["stale_effects"] == 1
    async with turn() as t:
        manual = Manual()
        heard = t.recognize(manual)
        await t.play(heard, 100)
        manual.emits[0](partial("igen", 100))
        assert t.session.peer_cancel(t.fence, "ack")
        assert manual.closes == 1 and heard.hypothesis is None  # In the fencing step itself.
        manual.emits[0](final("Igen.", 100))
        manual.emits[0](ENDED)
        assert heard.hypothesis is None and t.counters["stale_effects"] == 2
        assert not heard.feed(CHUNK)


@pytest.mark.asyncio
async def test_exception_closes_and_next_turn_reconnects() -> None:
    async with turn() as t:
        manual = Manual()
        manual.fault = OSError("titok")
        heard = t.recognize(manual)
        assert heard.feed(CHUNK)
        await settle()
        assert manual.closes == 1
        await failed(t, heard, Failure.PROVIDER)
        assert t.session.acknowledge(t.fence) and await t.session.settled()
        t.fence = t.session.start(2, waiting, "cancel")
        await settle()
        fresh = t.recognize(ScriptedRecognizer(Script((final("Újra.", 20),))))
        manual.emits[0](final("Régi.", 20))
        await t.play(fresh, 20)
        assert (await fresh.finish(voiced_us=0)).text == "Újra."


@pytest.mark.parametrize("stage", ["begin", "write", "end", "final", "retry"])
@pytest.mark.asyncio
async def test_abort_in_every_stage_joins_at_once(stage: str) -> None:
    before = asyncio.all_tasks()
    async with turn() as t:
        manual = Manual()
        if stage in manual.gates:
            manual.gates[stage].clear()
        heard = t.recognize(manual)
        await t.play(heard, 700 if stage in ("begin", "write") else 1_600)
        task = finishing(heard)
        await settle()
        if stage == "retry":
            manual.emits[0](ENDED)
            await settle()
            assert replayed(manual)
        start = t.clock.now
        assert t.session.peer_cancel(t.fence, "ack") and manual.closes == 1
        await settle()
        marks = t.session.trace.markers
        assert marks["server_abort_local_work_stopped"] == start + 1
        assert marks["server_asr_cancel_dispatched"] == start + 1
        with pytest.raises(RecognitionError, match="fenced"):
            await task
    await settle()
    assert asyncio.all_tasks() == before and t.clock.pending == 0


@pytest.mark.asyncio
async def test_result_never_crosses_a_fence() -> None:
    async with turn() as t:
        heard = t.recognize(ScriptedRecognizer(Script((final("Igen.", 0),))))
        task = finishing(heard)
        for _ in range(20):
            if t.session.trace.markers["server_asr_final"] is not None:
                break
            await asyncio.sleep(0)
        assert not task.done() and t.session.peer_cancel(t.fence, "ack")
        with pytest.raises(RecognitionError, match="fenced"):
            await task


@pytest.mark.parametrize(
    ("scope", "demo", "accepted"),
    [
        (SCOPE, False, True),
        (None, False, True),
        (Scope("p", "d", "other", 1), False, False),
        (Scope("p", "other", "s", 1), False, False),
        (Scope("p", "d", "s", 2), False, False),
        (SCOPE, True, False),
        (None, True, True),
    ],
)
@pytest.mark.asyncio
async def test_phrases_stay_in_their_scope(scope: Scope | None, demo: bool, accepted: bool) -> None:
    async with turn(demo=demo) as t:
        manual = Manual()
        phrases = PhraseSet(scope, ("Kék Hold",))
        if accepted:
            t.recognize(manual, phrases)
            await settle()
            assert manual.phrases == [("Kék Hold",)]
        else:
            with pytest.raises(RecognitionError, match="refused"):
                t.recognize(manual, phrases)
            await settle()
            assert not manual.phrases and t.session.on_cancel(t.fence, "asr", lambda _: None)


@pytest.mark.asyncio
async def test_stream_and_dead_fences_are_refused() -> None:
    async with turn() as t:
        original, t.fence = t.fence, t.session.stream(t.fence, 1)
        with pytest.raises(RecognitionError, match="refused"):
            t.recognize(Manual())
        t.fence = original
        assert t.session.peer_cancel(t.fence, "ack")
        with pytest.raises(RecognitionError, match="refused"):
            t.recognize(Manual())


@pytest.mark.asyncio
async def test_turn_that_is_leaving_starts_nothing(monkeypatch: pytest.MonkeyPatch) -> None:
    async with turn() as t:
        monkeypatch.setattr(t.session, "spawn", lambda *_: False)
        with pytest.raises(RecognitionError, match="refused"):
            t.recognize(Manual())
        assert t.session.on_cancel(t.fence, "asr", lambda _: None)  # The hook was given back.


@pytest.mark.parametrize("gate", ["begin", "write", "end"])
@pytest.mark.asyncio
async def test_released_call_after_a_failure_goes_nowhere(gate: str) -> None:
    async with turn() as t:
        manual = Manual()
        manual.gates[gate].clear()
        heard = t.recognize(manual)
        assert heard.feed(CHUNK)
        task = finishing(heard)
        await settle()
        manual.gates[gate].set()  # Runs before the cancellation of the same pass.
        heard._fail(Failure.STALLED)
        with pytest.raises(RecognitionError, match="stalled"):
            await task
        await settle()
        assert manual.closes == 1 and len(manual.audio) == 1
        assert manual.ends == 0 or gate == "end"


@pytest.mark.asyncio
@pytest.mark.parametrize("end", [ENDED, FAILED])
async def test_callbacks_from_a_thread_with_a_full_mailbox(end: Event) -> None:
    """The mailbox may refuse the wake. The state still reaches the next timer."""
    async with turn() as t:
        manual = Manual()
        heard = t.recognize(manual)
        await t.play(heard, 20)  # The final window ends before the next age check.
        task = finishing(heard)
        await settle()

        def callbacks() -> None:
            while t.session.post(t.fence, lambda: None):
                pass
            manual.emits[0](final("Igen.", 100))
            manual.emits[0](end)

        thread = Thread(target=callbacks)
        thread.start()
        thread.join()
        await settle()
        assert not task.done()
        await t.clock.advance(FINAL_US)
        if end is FAILED:
            with pytest.raises(RecognitionError, match="provider"):
                await task
        else:
            result = await task
            assert (result.text, result.final) == ("Igen.", True)
        assert not t.counters.get("timeouts")


@pytest.mark.parametrize("passes", range(10))
@pytest.mark.asyncio
async def test_answer_races_the_expired_window(passes: int) -> None:
    """In whichever pass the answer lands, there is one outcome and no error of our own."""
    async with turn() as t:
        manual = Manual()
        heard = t.recognize(manual)
        await t.play(heard, 20)
        task = finishing(heard)
        await settle()
        await t.clock.advance(FINAL_US - 1)
        wake_late(t.clock, 1)
        for _ in range(passes):
            await asyncio.sleep(0)
        manual.emits[0](final("Igen.", 20))
        manual.emits[0](ENDED)
        await settle()
        assert task.done() and manual.closes == 1
        if passes < 6:
            result = await task
            assert (result.text, result.final) == ("Igen.", True) and t.session.live(t.fence)
        else:
            assert t.counters["timeouts"] == 1
            with pytest.raises(RecognitionError, match="stalled"):
                await task


@pytest.mark.parametrize("count", [100])
@pytest.mark.asyncio
async def test_churn_leaves_nothing_behind(count: int) -> None:
    before = asyncio.all_tasks()
    ends: list[Callable[[Turn], object]] = [
        lambda t: t.session.peer_cancel(t.fence, "ack"),
        lambda t: t.session.cancel(t.fence, "stop"),
        lambda t: t.session.close(),
    ]
    for i in range(count):
        async with turn() as t:
            manual = Manual()
            heard = t.recognize(manual)
            assert heard.feed(CHUNK)
            for _ in range(i % 7):
                await asyncio.sleep(0)
            ends[i % 3](t)
            assert manual.closes == 1
            await settle()
        for emit in manual.emits:
            emit(final("Késő.", 20))
            emit(ENDED)
        assert t.clock.pending == 0
    await settle()
    assert asyncio.all_tasks() == before
