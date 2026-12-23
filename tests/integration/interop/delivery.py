"""Did the robot run dry because one packet came late, or by its own fault?

The server sends the next packet while the robot still has max(one frame, 35 ms) to play. With
that packet it has one frame more. So the audio lasts for 55 ms after a packet of 20 ms and for
120 ms after one of 60 ms. A packet that reaches the relay after a longer gap is late.
"""

from collections.abc import Sequence
from itertools import pairwise
from typing import NamedTuple

from tests.integration.interop.relay import Arrival, Call
from tests.integration.interop.rig import Run

STORE_US = 35_000  # LATE_US in mikrobi.media.output.pace. A copy, so a change there shows here.
BLOCK_US = 10_000  # The robot plays blocks of this length and counts each silent one.
SHOWN = 5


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
    """One late packet excuses the silent blocks it covers, begun ones included, and one more for
    the timers of this machine. Two late packets excuse nothing."""
    limit = max(frame_us, STORE_US) + frame_us
    late = [gap.us - limit for gap in found if gap.us > limit]
    return not underruns or (len(late) == 1 and underruns <= -(-late[0] // BLOCK_US) + 1)


def check_underruns(run: Run, call: Call) -> None:
    found, underruns = gaps(call.arrivals), run.report["underruns"]
    longest = ", ".join(
        f"{gap.us / 1000:.0f} ms before packet {gap.seq} of stream {gap.stream}"
        for gap in found[:SHOWN]
    )
    assert explained(underruns, found, call.ack["down"] * 1000), (
        f"{underruns} underruns, {run.names.count('full')} full, largest gaps: {longest}"
    )
