"""Did the robot run dry because one packet came late, or by its own fault?

The server sends the next packet while the robot still has max(one frame, 35 ms) to play. With
that packet it has one frame more. So the audio lasts for 55 ms after a packet of 20 ms and for
120 ms after one of 60 ms. A packet that reaches the relay after a longer gap is late.

The relay cannot tell a short freeze of this machine from a server that paced badly. So one late
packet excuses nothing for good: the dialogue runs once more and then has to be smooth.
"""

import sys
from collections.abc import Awaitable, Callable, Sequence
from functools import wraps
from itertools import pairwise
from typing import NamedTuple

from tests.integration.interop.relay import Arrival, Call
from tests.integration.interop.rig import Run

STORE_US = 35_000  # LATE_US in mikrobi.media.output.pace. A copy, so a change there shows here.
BLOCK_US = 10_000  # The robot plays blocks of this length and counts each silent one.
SHOWN = 5


class Hiccup(AssertionError):
    """One late packet explains all the silence. It may be the machine."""


class Gap(NamedTuple):
    us: int
    stream: int
    seq: int
    """Of the packet that ended it."""


def gaps(arrivals: Sequence[Arrival]) -> list[Gap]:
    """The longest first. The pause between two streams is none."""
    pairs = [(a, b) for a, b in pairwise(arrivals) if a.stream == b.stream]
    return sorted((Gap(b.at_us - a.at_us, b.stream, b.seq) for a, b in pairs), reverse=True)


def explained(underruns: int, found: Sequence[Gap], frame_us: int) -> bool:
    """One late packet covers its silent blocks, begun ones included, and one more for the timers
    of this machine. Two late packets explain nothing."""
    limit = max(frame_us, STORE_US) + frame_us
    late = [gap.us - limit for gap in found if gap.us > limit]
    return len(late) == 1 and underruns <= -(-late[0] // BLOCK_US) + 1


def check_underruns(run: Run, call: Call) -> None:
    found, underruns = gaps(call.arrivals), run.report["underruns"]
    if not underruns:
        return
    longest = ", ".join(
        f"{gap.us / 1000:.0f} ms before packet {gap.seq} of stream {gap.stream}"
        for gap in found[:SHOWN]
    )
    found_by = Hiccup if explained(underruns, found, call.ack["down"] * 1000) else AssertionError
    raise found_by(
        f"{underruns} underruns, {run.names.count('full')} full, largest gaps: {longest}"
    )


def once_more[**P](test: Callable[P, Awaitable[None]]) -> Callable[P, Awaitable[None]]:
    """Repeat a test after one hiccup and say so. The second hiccup is a failure."""

    @wraps(test)
    async def run(*args: P.args, **kwargs: P.kwargs) -> None:
        try:
            await test(*args, **kwargs)
        except Hiccup as hiccup:
            print(f"\nrepeated after a late delivery: {hiccup}", file=sys.__stderr__)
            await test(*args, **kwargs)

    return run
