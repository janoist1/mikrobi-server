"""A stamp that cannot be taken never keeps an old turn on the wire (SV-063)."""

import pytest

from mikrobi.metrics.trace import MAX_US
from mikrobi.sessions.core.stamps import LiveTrace
from tests.harness.clock import Clock, settle
from tests.sv_006.test_session import PACKET, Peer, done, make, waiting

pytestmark = pytest.mark.asyncio
# metrics-v1.0 ends after seven days, and a stamp never goes backwards.
BROKEN = pytest.mark.parametrize("now", [MAX_US + 1, 5], ids=["beyond-range", "backwards"])


@BROKEN
@pytest.mark.parametrize("end", ["cancel", "peer_cancel", "close"])
async def test_a_fence_needs_no_stamp(now: int, end: str) -> None:
    clock, peer = Clock(), Peer()
    session = make(peer, clock)
    dispatched: list[int] = []
    peer.ready.clear()
    clock.now = 1_000
    async with session.open():
        fence = session.start(1, waiting, "cancel")
        stream = session.stream(fence, 2)
        assert session.on_cancel(fence, "model", dispatched.append)
        assert session.send(stream, PACKET) and session.send(stream, PACKET)
        await settle()
        assert peer.busy and session.output_depth == 2
        clock.now = now
        if end == "close":
            session.close(1008)
        else:
            assert getattr(session, end)(fence, "word")
        # In this very step: nothing is live, queued or connected any more.
        assert not session.live(fence) and not session.live(stream)
        assert session.output_depth == 0
        assert peer.closed == [1008 if end == "close" else 1011]
        assert dispatched == [now + 1_000_000]
        await settle()
        assert not peer.sent
    assert session.trace.markers["server_abort_received"] is None


@BROKEN
async def test_a_turn_outlives_its_metrics(now: int) -> None:
    """An idle transport still gets the cancel, the peer's answer counts and the next turn runs."""
    clock, peer = Clock(), Peer()
    session = make(peer, clock)
    clock.now = 1_000
    async with session.open():
        first = session.start(1, waiting, "cancel")
        assert session.mark(first, "server_packet_received")
        await settle()
        clock.now = now
        assert session.cancel(first, "cancel")
        await settle()
        assert peer.sent == ["cancel"] and session.acknowledge(first)
        assert await session.settled()
        second = session.start(2, done, "cancel")
        await settle()
        assert peer.sent == ["cancel", "end"] and not session.live(second)
        assert not peer.closed


async def test_only_the_clock_is_forgiven() -> None:
    clock = Clock()
    trace = LiveTrace(clock)
    clock.now = MAX_US + 1
    trace.queue(3, MAX_US + 5)
    trace.media_written()
    trace.dispatch("model", True)
    assert trace.counters == {"queue_high_water": 3, "server_queue_age_us": MAX_US}
    assert "server_model_cancel_dispatched" not in trace.markers
    for wrong in ("server_nonsense", "server_queue"):
        with pytest.raises(ValueError, match="^invalid marker$"):
            trace.mark(wrong)
    with pytest.raises(ValueError, match="^invalid counter$"):
        trace.increment("nonsense")
