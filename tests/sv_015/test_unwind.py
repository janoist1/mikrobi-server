"""The turn unwinds in a bounded number of loop passes, whatever the network does."""

import asyncio

import pytest
from aiohttp import ThreadedResolver
from aiohttp.abc import ResolveResult

from tests.harness.clock import Clock, settle
from tests.sv_015.test_azure import Rig, rig
from tests.sv_015.wire import Wire

pytestmark = pytest.mark.asyncio
__all__ = ["rig"]


async def slow_passes(clock: Clock, count: int) -> None:
    """Charge 10 ms to every ready-queue pass, then fire the timers that came due."""
    for _ in range(count):
        await asyncio.sleep(0)
        clock.now += 10_000
        for due, _, waiter in clock._waiting:
            if due <= clock.now and not waiter.done():
                waiter.set_result(None)


@pytest.mark.parametrize(
    ("phase", "cause"),
    [
        *((phase, cause) for phase in ("dns", "connect") for cause in ("owner", "timer")),
        *((phase, cause) for phase in ("headers", "body") for cause in ("owner", "timer", "reply")),
    ],
)
async def test_slow_passes_keep_the_acknowledgement_window(
    rig: Rig, phase: str, cause: str
) -> None:
    run, clock, wire = rig.run, rig.clock, Wire(held=True)
    answer = asyncio.Event()
    reached: list[str] = []
    if phase in ("headers", "body"):
        rig.wires(wire)
    else:
        stall(rig, phase, answer, reached)
    fence = run.begin(rig.tts)
    await settle()
    if phase == "body":
        wire.headers()
        wire.body(b"\1\2")
        await settle()
    if cause == "timer":
        clock.now = min(due for due, _, w in clock._waiting if not w.done()) - 10_000
        await slow_passes(clock, 2)
    elif cause == "owner":
        assert run.session.cancel(fence, "cancel")
    else:
        if phase == "headers":
            wire.headers("500 No")
        else:
            wire.body(b"\3", end=True)
        await slow_passes(clock, 1)
    await slow_passes(clock, 5)
    sent = bool(wire.requests)
    assert reached == {"dns": ["dns"], "connect": ["dns", "connect"]}.get(phase, [])
    assert run.peer.sent == ["cancel"] and not run.peer.closed
    assert run.session.acknowledge(fence) and await run.session.settled()
    healthy = (phase, cause) == ("body", "reply")
    assert rig.tts.usage == wire.aborts == (sent and not healthy)
    wire.drop()
    answer.set()
    await settle()


def stall(rig: Rig, phase: str, answer: asyncio.Event, reached: list[str]) -> None:
    """Stop at a real aiohttp suspension: the lookup or a TCP connect to two addresses."""

    async def lookup(*args: object, **kwargs: object) -> list[ResolveResult]:
        reached.append("dns")
        if phase == "dns":
            await answer.wait()
        return [
            ResolveResult(hostname="h", host=host, port=443, family=2, proto=0, flags=0)
            for host in ("127.0.0.1", "127.0.0.2")
        ]

    async def connect(*args: object) -> None:
        # Racing addresses would connect in tasks that a cancelled turn must join.
        reached.append("connect" if asyncio.current_task() is rig.run.task else "race")
        await asyncio.Event().wait()

    rig.patch.setattr(ThreadedResolver, "resolve", lookup)
    rig.patch.setattr(asyncio.get_running_loop(), "sock_connect", connect)
