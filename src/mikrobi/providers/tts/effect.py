"""Robot timbre for 24 kHz mono S16LE. Pure. Ported in part, see the package notice."""

from dataclasses import dataclass

import numpy as np
from numpy.typing import NDArray

from mikrobi.providers.tts.ports import RATE


@dataclass(frozen=True, slots=True)
class Timbre:
    """A feedback comb gives a metallic resonance, a ring modulator a tremble, crushing grit."""

    comb_ms: float = 0.0
    comb_feedback: float = 0.5
    comb_mix: float = 0.5
    ring_hz: float = 0.0
    ring_mix: float = 0.3
    crush_bits: int = 0
    gain: float = 1.0

    def __post_init__(self) -> None:
        if not (
            (self.comb_ms == 0 or 1 <= self.comb_ms <= 50)
            and 0 <= self.comb_feedback <= 0.95
            and 0 <= self.comb_mix <= 1
            and 0 <= self.ring_hz <= 1000
            and 0 <= self.ring_mix <= 1
            and self.crush_bits in (0, *range(2, 17))
            and 0 < self.gain <= 4
        ):
            raise ValueError("invalid timbre")


@dataclass(frozen=True, slots=True, eq=False, repr=False)
class State:
    """Position and comb history after the samples so far. Start each segment afresh."""

    samples: int = 0
    history: NDArray[np.float32] | None = None


def robot(pcm: bytes, timbre: Timbre, state: State) -> tuple[bytes, State]:
    """Same length out as in. Whole samples only. Chunking does not change the result."""
    x = np.frombuffer(pcm, "<i2").astype(np.float32) / np.float32(32768)
    y, history = x, state.history
    delay = int(RATE * timbre.comb_ms / 1000)
    if delay:
        past = np.zeros(delay, np.float32) if history is None else history
        line = np.concatenate([past, x])
        # A block of up to one delay depends only on earlier output.
        for start in range(0, len(x), delay):
            end = min(start + delay, len(x))
            line[delay + start : delay + end] += timbre.comb_feedback * line[start:end]
        wet = line[delay:] * (1 - timbre.comb_feedback)
        y = (1 - timbre.comb_mix) * x + timbre.comb_mix * wet
        history = line[-delay:].copy()
    if timbre.ring_hz:
        # Count from the segment start, so that rounding does not depend on chunking.
        at = np.arange(state.samples, state.samples + len(x)) * (2 * np.pi * timbre.ring_hz / RATE)
        y = y * (1 - timbre.ring_mix + timbre.ring_mix * np.sin(at)).astype(np.float32)
    if timbre.crush_bits:
        steps = 2 ** (timbre.crush_bits - 1)
        y = np.round(y * steps) / steps
    y = np.clip(y * timbre.gain, -1, 1) * 32767
    return y.astype("<i2").tobytes(), State(state.samples + len(x), history)
