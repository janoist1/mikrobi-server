"""One synthetic upload on the media timeline. No audio, no recognizer, no clock.

A sample reaches the server with the end of its 20 ms packet, in real time. The
VAD marks every 512-sample window that touches speech. The text of a word
arrives partial_us after the VAD window that holds the end of the word. That
edge was an assumption in SV-013. Here it is an input and a reported stage.
"""

from dataclasses import dataclass

from mikrobi.media.endpoint.decide import Endpoint, Endpointer, Policy
from tests.sv_013.speech import MS, WINDOW, Case, recognized, spoken_ranges, word_ends
from tools.bench.reply.config import Request

PACKET = 320
PACKET_US = 20_000
LEAD = 320 * MS
SEGMENT_US = 600_000  # The recognizer closes a segment after this much silence.


def arrival(sample: int) -> int:
    """Microseconds from the start of the upload until everything before sample is here."""
    return -(-sample // PACKET) * PACKET_US


def window_end(sample: int) -> int:
    return -(-sample // WINDOW) * WINDOW


@dataclass(frozen=True, slots=True)
class Upload:
    """Times are microseconds from the start of the upload. split: words were still to come."""

    endpoint: Endpoint
    decided_us: int
    by_partial: bool
    text: str
    split: bool
    vad_end_us: int
    partial_us: int


def listen(request: Request, policy: Policy, phase: int, partial_us: int) -> Upload:
    """Pre: ordered fixture speech. Post: the first decision of the real Endpointer.

    A result that arrives together with a window counts after it.
    """
    case = Case(request.cohort, request.parts, request.pauses_ms)
    ranges = spoken_ranges(case, LEAD + phase)
    speech_end = ranges[-1][1]
    results = [
        (
            arrival(window_end(heard.end))
            + (max(SEGMENT_US, partial_us) if heard.final else partial_us),
            heard,
        )
        for _, heard in recognized(case, ranges, 0)
    ]
    covering = next(at for at, heard in results if heard.end >= speech_end)

    def upload(endpoint: Endpoint, at: int, by_partial: bool) -> Upload:
        spoken = [
            word
            for part, (start, _) in zip(case.parts, ranges, strict=True)
            for word, end in zip(part.split(), word_ends(part, start), strict=True)
            if end <= endpoint.sample
        ]
        split = endpoint.sample < speech_end
        vad_end = arrival(window_end(speech_end))
        return Upload(endpoint, at, by_partial, " ".join(spoken), split, vad_end, covering)

    endpointer = Endpointer(policy)
    waiting = iter(results)
    following = next(waiting, None)
    for start in range(0, (policy.capture_ms + 1000) * MS, WINDOW):
        end = start + WINDOW
        now = arrival(end)
        while following is not None and following[0] < now:
            at, heard = following
            if decided := endpointer.heard(heard):
                return upload(decided, at, True)
            following = next(waiting, None)
        voiced = any(start < b and end > a for a, b in ranges)
        if decided := endpointer.vad(start, end, voiced):
            return upload(decided, now, False)
    raise AssertionError("the capture limit decides every upload")
