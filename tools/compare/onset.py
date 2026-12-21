"""Estimate acoustic events in a single controlled reference and answer acquisition."""

import struct
import wave
from typing import BinaryIO

from tools.compare.join import REGISTRY


def _energies(source: BinaryIO) -> tuple[int, list[float]]:
    with wave.open(source, "rb") as wav:
        rate = wav.getframerate()
        if (wav.getnchannels(), wav.getsampwidth()) != (1, 2) or rate not in REGISTRY[
            "sample_ranges"
        ]["rates_hz"]["recorder"]:
            raise ValueError("unsupported format")
        window = rate // 200
        powers = []
        remaining = wav.getnframes()
        while remaining:
            count = min(window, remaining)
            frame = wav.readframes(count)
            if len(frame) != count * 2:
                raise ValueError("truncated PCM")
            if count == window:
                samples = struct.unpack(f"<{count}h", frame)
                powers.append(sum(x * x for x in samples) / count)
            remaining -= count
    return rate, powers


def _bursts(powers: list[float]) -> list[tuple[int, int]]:
    """5 ms windows, RMS at least 512 S16 units and 3x the quiet decile RMS.

    Discard clicks shorter than 15 ms. Bridge gaps shorter than 40 ms.
    Return half-open window ranges. A final incomplete window is never evidence.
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
    return bursts


def onset(source: BinaryIO) -> dict[str, int | None]:
    """Require a single mono S16 WAV. Return ordered PR-001 recorder offsets.

    Use a continuous reference, then one answer without intervening cues or fillers.
    Require 15 ms quiet after a final event. An unresolved answer or censored
    tail stays null. Never retain samples.
    """
    rate, powers = _energies(source)
    bursts = _bursts(powers)
    answer = REGISTRY["intervals"]["speech_end_to_audible_answer"]
    tail = REGISTRY["intervals"]["speaker_tail_to_clean_resume"]["start"]
    marks: dict[str, int | None] = dict.fromkeys((answer["start"], answer["end"], tail))

    def last_sample(end: int) -> int:
        return 1 + (end * (rate // 200) - 1) * 1_000_000 // rate

    if bursts and len(powers) - bursts[0][1] >= 3:
        marks[answer["start"]] = last_sample(bursts[0][1])
    if len(bursts) >= 2:
        marks[answer["end"]] = 1 + bursts[1][0] * 5000
        if len(powers) - bursts[-1][1] >= 3:
            marks[tail] = last_sample(bursts[-1][1])
    return marks
