"""Estimate acoustic events in a single controlled reference and answer acquisition."""

import struct
import wave
from typing import BinaryIO

from tools.compare.join import REGISTRY

WINDOW_MS = 5
OVERRUN_US = WINDOW_MS * 1000


def _power(samples: tuple[int, ...]) -> float:
    mean = sum(samples) / len(samples)
    return sum((x - mean) ** 2 for x in samples) / len(samples)


def _energies(source: BinaryIO) -> tuple[int, list[float], list[float]]:
    with wave.open(source, "rb") as wav:
        rate = wav.getframerate()
        if (wav.getnchannels(), wav.getsampwidth()) != (1, 2) or rate not in REGISTRY[
            "sample_ranges"
        ]["rates_hz"]["recorder"]:
            raise ValueError("unsupported format")
        window = rate * WINDOW_MS // 1000
        powers = []
        fine: list[float] = []
        ms = rate // 1000
        remaining = wav.getnframes()
        while remaining:
            count = min(window, remaining)
            frame = wav.readframes(count)
            if len(frame) != count * 2:
                raise ValueError("truncated PCM")
            if count == window:
                samples = struct.unpack(f"<{count}h", frame)
                powers.append(_power(samples))
                fine.extend(_power(samples[i : i + ms]) for i in range(0, count, ms))
            remaining -= count
    return rate, powers, fine


def _bursts(powers: list[float], fine: list[float]) -> list[tuple[int, int]]:
    """5 ms windows, RMS at least 512 S16 units and 3x the quiet decile RMS.

    Discard clicks shorter than 15 ms. Bridge gaps shorter than 40 ms.
    Return half-open millisecond ranges. A final incomplete window is never evidence.
    """
    if not powers:
        return []
    threshold = max(512**2, 9 * sorted(powers)[len(powers) // 10])
    bursts: list[tuple[int, int]] = []
    start = 0
    for end, power in enumerate([*powers, 0]):
        if power >= threshold:
            continue
        if end - start >= 3:
            if bursts and start - bursts[-1][1] < 8:
                start = bursts.pop()[0]
            bursts.append((start, end))
        start = end + 1
    return [_refine(fine, start * WINDOW_MS, end * WINDOW_MS, threshold) for start, end in bursts]


def _refine(fine: list[float], start: int, end: int, threshold: float) -> tuple[int, int]:
    """Trim quiet edges within each 5 ms detection window before testing the boundary."""
    first = next((i for i in range(start, start + WINDOW_MS) if fine[i] >= threshold), start)
    last = next(
        (i for i in range(end - 1, end - 1 - WINDOW_MS, -1) if fine[i] >= threshold), end - 1
    )
    return first, last + 1


def onset(source: BinaryIO, *, reference_us: int) -> dict[str, int | None]:
    """Require a single mono S16 WAV. Return ordered PR-001 recorder offsets.

    Require a positive duration from initial acoustic onset to the stimulus boundary.
    Never assign a reply to an internal pause. Allow one analysis window of overrun.
    Preserve the measured end, rejecting any larger overlap.
    Require 15 ms quiet after a final event. An unresolved answer or censored
    tail stays null. Never retain samples.
    """
    if reference_us <= 0:
        raise ValueError("invalid reference duration")
    rate, powers, fine = _energies(source)
    bursts = _bursts(powers, fine)
    answer = REGISTRY["intervals"]["speech_end_to_audible_answer"]
    tail = REGISTRY["intervals"]["speaker_tail_to_clean_resume"]["start"]
    marks: dict[str, int | None] = dict.fromkeys((answer["start"], answer["end"], tail))

    def last_sample(end: int) -> int:
        return 1 + (end * (rate // 1000) - 1) * 1_000_000 // rate

    if not bursts:
        return marks
    boundary = bursts[0][0] * 1000 + reference_us
    if boundary > len(fine) * 1000:
        return marks
    speech_end = bursts[0][1]
    for start, end in bursts:
        if start * 1000 >= boundary:
            marks[answer["end"]] = 1 + start * 1000
            if len(fine) - bursts[-1][1] >= 15:
                marks[tail] = last_sample(bursts[-1][1])
            break
        if end * 1000 > boundary + OVERRUN_US:
            return marks
        speech_end = end
    if len(fine) - speech_end >= 15:
        marks[answer["start"]] = last_sample(speech_end)
    return marks
