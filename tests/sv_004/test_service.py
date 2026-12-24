"""Contract: admission, bounded drain, cancellation and exit status, on virtual time."""

import asyncio
import socket
from collections.abc import AsyncIterator, Callable
from contextlib import asynccontextmanager
from typing import Any

import pytest
from hypothesis import given, settings
from hypothesis import strategies as st

from mikrobi.runtime.config import RuntimeConfig
from mikrobi.runtime.lifecycle import AdmissionClosed
from mikrobi.runtime.service import (
    EXIT_CLEAN,
    EXIT_CUT_SHORT,
    EXIT_FAILED,
    Service,
)

from .conftest import Events, RunVirtual

DRAIN = 5.0


def now() -> float:
    return asyncio.get_running_loop().time()


def at(when: float, action: Callable[[], None]) -> None:
    asyncio.get_running_loop().call_at(when, action)


def void(_result: object) -> None:
    pass


async def idle() -> None:
    await asyncio.sleep(0)


def test_admission_follows_readiness(virtual: RunVirtual) -> None:
    async def scenario() -> int:
        service = Service(RuntimeConfig(drain_seconds=DRAIN))
        assert not service.ready
        with pytest.raises(AdmissionClosed):
            service.admit(idle)
        running = asyncio.create_task(service.run())
        await idle()
        assert service.ready
        service.admit(idle)
        service.request_stop()
        # Closed inside the request itself, before the loop runs anything else.
        assert not service.ready
        with pytest.raises(AdmissionClosed):
            service.admit(idle)
        return await running

    assert virtual(scenario()) == EXIT_CLEAN


@pytest.mark.parametrize(
    ("work_seconds", "second_request", "ended", "status"),
    [
        (3.0, None, 3.0, EXIT_CLEAN),  # finishes inside the deadline
        (99.0, None, DRAIN, EXIT_CUT_SHORT),  # stuck until the deadline
        (99.0, 1.0, 1.0, EXIT_CUT_SHORT),  # a second signal ends the wait
        (0.5, 1.0, 0.5, EXIT_CLEAN),  # a second signal after the work changes nothing
    ],
)
def test_drain_is_bounded(
    virtual: RunVirtual,
    work_seconds: float,
    second_request: float | None,
    ended: float,
    status: int,
) -> None:
    outcome: list[tuple[str, float]] = []

    async def work() -> None:
        try:
            await asyncio.sleep(work_seconds)
            outcome.append(("finished", now()))
        except asyncio.CancelledError:
            outcome.append(("cancelled", now()))
            raise

    async def scenario() -> int:
        service = Service(RuntimeConfig(drain_seconds=DRAIN))
        running = asyncio.create_task(service.run())
        await idle()
        service.admit(work)
        await idle()
        service.request_stop()
        if second_request is not None:
            at(second_request, service.request_stop)
        result = await running
        assert now() == pytest.approx(ended)
        return result

    assert virtual(scenario()) == status
    expected = "finished" if status == EXIT_CLEAN else "cancelled"
    assert [kind for kind, _ in outcome] == [expected]
    assert outcome[0][1] == pytest.approx(ended)


def test_cleanup_after_cancellation_is_not_cancelled_again(virtual: RunVirtual) -> None:
    cleaned: list[float] = []

    async def work() -> None:
        try:
            await asyncio.sleep(99)
        finally:
            await asyncio.sleep(1.5)
            cleaned.append(now())

    async def scenario() -> int:
        service = Service(RuntimeConfig(drain_seconds=2))
        running = asyncio.create_task(service.run())
        await idle()
        service.admit(work)
        await idle()
        service.request_stop()
        at(1.0, service.request_stop)
        at(1.2, service.request_stop)  # The deadline at 2.0 also falls into the cleanup.
        return await running

    assert virtual(scenario()) == EXIT_CUT_SHORT
    assert cleaned == [pytest.approx(2.5)]


@settings(deadline=None)  # Its time is virtual. The deadline would measure the load of the machine.
@given(
    durations=st.lists(st.integers(0, 40), max_size=5),
    second=st.none() | st.integers(1, 40),
)
def test_drain_bound_and_status_hold_for_any_work(
    virtual: RunVirtual, durations: list[int], second: int | None
) -> None:
    drain, cut_at = 10, min(10, second if second is not None else 10)
    alive: set[int] = set()

    async def scenario() -> tuple[int, float]:
        service = Service(RuntimeConfig(drain_seconds=drain))
        running = asyncio.create_task(service.run())
        await idle()

        async def work(index: int, seconds: float) -> None:
            alive.add(index)
            try:
                await asyncio.sleep(seconds)
            finally:
                alive.remove(index)

        # The half step keeps work from ending in the same tick as a deadline.
        for index, seconds in enumerate(durations):
            service.admit(lambda index=index, seconds=seconds: work(index, seconds + 0.5))  # type: ignore[misc]
        await idle()
        service.request_stop()
        if second is not None:
            at(second, service.request_stop)
        return await running, now()

    status, ended = virtual(scenario())
    last = max((seconds + 0.5 for seconds in durations), default=0.0)
    assert not alive
    assert ended == pytest.approx(min(last, cut_at))
    assert status == (EXIT_CUT_SHORT if last > cut_at else EXIT_CLEAN)


def test_stop_before_run_never_becomes_ready(virtual: RunVirtual, events: Events) -> None:
    async def scenario() -> int:
        service = Service(RuntimeConfig())
        service.request_stop()
        return await service.run()

    assert virtual(scenario()) == EXIT_CLEAN
    assert [event["state"] for event in events()] == ["draining", "stopped"]


def test_work_that_just_finished_is_not_cut_short(virtual: RunVirtual, events: Events) -> None:
    async def scenario() -> int:
        gate = asyncio.Event()

        async def work() -> None:
            await gate.wait()

        service = Service(RuntimeConfig())
        running = asyncio.create_task(service.run())
        await idle()
        service.admit(work)
        await idle()
        service.request_stop()
        # The work ends and the second request runs in one iteration of the loop.
        gate.set()
        asyncio.get_running_loop().call_soon(service.request_stop)
        return await running

    assert virtual(scenario()) == EXIT_CLEAN
    assert "drain_cut_short" not in str(events())


def test_external_cancellation_closes_admission_first(virtual: RunVirtual, events: Events) -> None:
    seen: list[str] = []

    async def scenario() -> None:
        service = Service(RuntimeConfig())

        async def work() -> None:
            try:
                await asyncio.sleep(99)
            finally:
                assert not service.ready
                with pytest.raises(AdmissionClosed):
                    service.admit(idle)
                seen.append("closed")

        running = asyncio.create_task(service.run())
        await idle()
        service.admit(work)
        await idle()
        running.cancel()
        with pytest.raises(asyncio.CancelledError):
            await running

    virtual(scenario())
    assert seen == ["closed"]
    states = [event["state"] for event in events() if event["event"] == "state"]
    assert states == ["ready", "draining", "stopped"]


@pytest.mark.parametrize("cancelled_first", [True, False])
def test_stop_and_external_cancellation_cancel_the_work_once(
    virtual: RunVirtual, cancelled_first: bool
) -> None:
    cleaned: list[float] = []

    async def work() -> None:
        try:
            await asyncio.sleep(99)
        finally:
            await asyncio.sleep(1.5)
            cleaned.append(now())

    async def scenario() -> None:
        service = Service(RuntimeConfig(drain_seconds=2))
        running = asyncio.create_task(service.run())
        await idle()
        service.admit(work)
        await idle()
        if cancelled_first:
            running.cancel()
        else:
            service.request_stop()
            service.request_stop()
        # All of these fall into the cleanup.
        at(0.5, service.request_stop)
        at(0.7, lambda: void(running.cancel()))
        at(0.9, service.request_stop)
        at(1.1, lambda: void(running.cancel()))
        with pytest.raises(asyncio.CancelledError):
            await running

    virtual(scenario())
    assert cleaned == [pytest.approx(1.5)]


def test_stop_after_the_end_is_ignored(virtual: RunVirtual, events: Events) -> None:
    async def scenario() -> None:
        service = Service(RuntimeConfig())
        service.request_stop()
        await service.run()
        events()
        service.request_stop()

    virtual(scenario())
    assert events() == []


@pytest.mark.parametrize("failure", [ValueError, SystemExit, KeyboardInterrupt])
def test_failing_work_is_contained_and_redacted(
    virtual: RunVirtual, events: Events, failure: type[BaseException]
) -> None:
    """One failed unit of work changes neither its siblings nor the exit status."""
    finished: list[bool] = []

    async def broken() -> None:
        raise failure("synthetic-secret")

    async def sibling() -> None:
        await asyncio.sleep(1)
        finished.append(True)

    async def scenario() -> int:
        service = Service(RuntimeConfig())
        running = asyncio.create_task(service.run())
        await idle()
        service.admit(broken)
        service.admit(sibling)
        at(2.0, service.request_stop)
        return await running

    assert virtual(scenario()) == EXIT_CLEAN
    assert finished == [True]
    seen = events()
    assert {"event": "work_failed", "error": failure.__name__} in seen
    assert "synthetic-secret" not in str(seen)


def test_occupied_health_port_fails_startup(events: Events) -> None:
    with socket.socket() as occupied:
        occupied.bind(("127.0.0.1", 0))
        occupied.listen()
        config = RuntimeConfig(health_port=occupied.getsockname()[1])
        assert asyncio.run(Service(config).run()) == EXIT_FAILED
    assert events() == [
        {"event": "failed", "error": "OSError"},
        {"event": "state", "state": "draining"},
        {"event": "state", "state": "stopped"},
    ]


def test_health_outlives_the_work_and_reports_the_drain(
    virtual: RunVirtual, monkeypatch: pytest.MonkeyPatch
) -> None:
    trace: list[tuple[str, Any]] = []
    probe: list[Callable[[], bool]] = []

    @asynccontextmanager
    async def listener(port: int | None, ready: Callable[[], bool]) -> AsyncIterator[None]:
        probe.append(ready)
        yield
        trace.append(("listener closed", ready()))

    async def work() -> None:
        trace.append(("working", probe[0]()))
        await asyncio.sleep(1)
        trace.append(("work done", probe[0]()))

    monkeypatch.setattr("mikrobi.runtime.service.listening", listener)

    async def scenario() -> int:
        service = Service(RuntimeConfig())
        running = asyncio.create_task(service.run())
        await idle()
        service.admit(work)
        await idle()
        service.request_stop()
        return await running

    assert virtual(scenario()) == EXIT_CLEAN
    assert trace == [("working", True), ("work done", False), ("listener closed", False)]
