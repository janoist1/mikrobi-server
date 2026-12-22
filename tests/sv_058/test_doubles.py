import asyncio

import pytest

from tests.harness.clock import Clock
from tests.harness.doubles import Ambiguous, Fault, Journal, Provider, ProviderError
from tests.harness.transport import duplex


@pytest.mark.asyncio
async def test_virtual_fifo_and_chained_waits() -> None:
    clock = Clock()
    fired = []

    async def work(index: int) -> None:
        await clock.delay(5)
        fired.append((clock.now, index))
        await clock.delay(2)
        fired.append((clock.now, index))

    async with asyncio.TaskGroup() as group:
        cancelled = group.create_task(work(0))
        group.create_task(work(1))
        group.create_task(work(2))
        await clock.advance(4)
        assert not fired
        cancelled.cancel()
        await clock.advance(3)
        assert fired == [(5, 1), (5, 2), (7, 1), (7, 2)]
    assert clock.now == 7 and not clock.pending
    with pytest.raises(ValueError):
        await clock.advance(-1)


@pytest.mark.asyncio
@pytest.mark.parametrize("fault", list(Fault))
async def test_scripted_completion(fault: Fault) -> None:
    clock = Clock()
    fake = Provider(clock, 7, fault)
    task = asyncio.create_task(fake.reply(1))
    await clock.advance(6)
    assert not task.done() and fake.active == 1
    if fault == Fault.LATE:
        task.cancel()
    await clock.advance(1)
    if fault == Fault.STALL:
        assert not task.done()
        task.cancel()
        with pytest.raises(asyncio.CancelledError):
            await task
    elif fault == Fault.FAIL:
        with pytest.raises(ProviderError):
            await task
    else:
        assert task.done() and await task == 1
    assert not clock.pending and fake.active == 0


@pytest.mark.parametrize("applied", [False, True])
def test_ambiguous_double_exposes_retries(applied: bool) -> None:
    ledger = Journal(7, ambiguous=applied)
    with pytest.raises(Ambiguous):
        ledger.apply(7, 1)
    with pytest.raises(Ambiguous):
        ledger.apply(7, 1)
    assert ledger.attempts == [1, 1]
    assert ledger.committed == ([1, 1] if applied else [])


@pytest.mark.asyncio
async def test_ordered_duplex_close() -> None:
    a, b = duplex()
    await a.send("one")
    await b.send("two")
    await a.send(b"three")
    await a.close()
    assert await a.receive() == "two"
    assert await b.receive() == "one"
    assert await b.receive() == b"three"
    with pytest.raises(EOFError):
        await b.receive()
    with pytest.raises(EOFError):
        await a.send("four")


def test_refuse_foreign_scope() -> None:
    ledger = Journal(7)
    for scope in (0, 8):
        with pytest.raises(PermissionError):
            ledger.apply(scope, 1)
    assert ledger.attempts == []


@pytest.mark.asyncio
async def test_single_clock_driver() -> None:
    clock = Clock()
    results = await asyncio.gather(clock.advance(9), clock.advance(3), return_exceptions=True)
    assert results[0] is None and isinstance(results[1], RuntimeError)
    assert clock.now == 9


@pytest.mark.asyncio
@pytest.mark.parametrize("hops", range(1, 11))
async def test_ready_queue_hops(hops: int) -> None:
    clock = Clock()
    fired: list[int] = []

    async def work(n: int) -> None:
        if n:
            q: asyncio.Queue[int] = asyncio.Queue()
            asyncio.get_running_loop().call_soon(q.put_nowait, n - 1)
            await asyncio.create_task(work(await q.get()))
        else:
            await clock.delay(7)
            fired.append(clock.now)

    worker = asyncio.create_task(work(hops))
    await clock.advance(22)
    assert fired == [7] and worker.done()


@pytest.mark.asyncio
async def test_bounded_both_directions() -> None:
    a, b = duplex()
    for sender, receiver in ((a, b), (b, a)):
        assert 0 < sender.outgoing.maxsize <= 8
        for _ in range(sender.outgoing.maxsize):
            await sender.send("one")
        extra = asyncio.create_task(sender.send("two"))
        await Clock().advance(0)
        assert not extra.done()
        for _ in range(sender.outgoing.maxsize):
            assert await receiver.receive() == "one"
        await extra
        assert await receiver.receive() == "two"
