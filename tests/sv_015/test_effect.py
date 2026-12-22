"""The effect against a direct per-sample reference and across arbitrary chunks."""

import math

import numpy as np
import pytest
from hypothesis import given
from hypothesis import strategies as st

from mikrobi.providers.tts.effect import State, Timbre, robot

FULL = Timbre(8, 0.65, 0.7, 30, 0.3, 10, 1.5)


def reference(samples: list[int], timbre: Timbre) -> list[float]:
    """Unquantized, in the documented order: comb, ring, crush, gain."""
    delay = int(24 * timbre.comb_ms)
    line: list[float] = []
    result = []
    for n, value in enumerate(samples):
        x = value / 32768
        line.append(x + (timbre.comb_feedback * line[n - delay] if delay and n >= delay else 0))
        y = (1 - timbre.comb_mix) * x + timbre.comb_mix * line[n] * (1 - timbre.comb_feedback)
        y = y if delay else x
        if timbre.ring_hz:
            sine = math.sin(2 * math.pi * timbre.ring_hz * n / 24000)
            y *= 1 - timbre.ring_mix + timbre.ring_mix * sine
        if timbre.crush_bits:
            steps = 2 ** (timbre.crush_bits - 1)
            y = round(y * steps) / steps
        result.append(max(-1.0, min(1.0, y * timbre.gain)) * 32767)
    return result


def noise(count: int, scale: int = 9000) -> bytes:
    return np.random.default_rng(15).integers(-scale, scale, count).astype("<i2").tobytes()


@pytest.mark.parametrize(
    "timbre", [Timbre(), Timbre(8, 0.65, 0.7, gain=1.5), Timbre(ring_hz=30, ring_mix=0.5), FULL]
)
def test_matches_reference(timbre: Timbre) -> None:
    pcm = noise(3000)
    out, state = robot(pcm, timbre, State())
    assert len(out) == len(pcm) and state.samples == 3000
    want = reference(np.frombuffer(pcm, "<i2").tolist(), timbre)
    assert np.abs(np.frombuffer(out, "<i2") - np.array(want)).max() < 1.1


def test_impulse_rings_at_the_comb_delay() -> None:
    pcm = np.zeros(600, "<i2")
    pcm[0] = 32767
    out = np.frombuffer(robot(pcm.tobytes(), Timbre(8, 0.5, 1), State())[0], "<i2")
    assert np.flatnonzero(out).tolist() == [0, 192, 384, 576]
    assert out[192] == pytest.approx(out[0] / 2, abs=1)


def test_loud_input_saturates() -> None:
    pcm = np.array([30000, -30000], "<i2").tobytes()
    assert np.frombuffer(robot(pcm, Timbre(gain=4), State())[0], "<i2").tolist() == [32767, -32767]


PCM = noise(2000, 32767)
WHOLE = robot(PCM, FULL, State())[0]


@given(st.lists(st.integers(1, 700), max_size=20))
def test_chunking_does_not_change_the_result(sizes: list[int]) -> None:
    state, out, at = State(), b"", 0
    for size in [*sizes, 2000]:
        part, state = robot(PCM[2 * at : 2 * (at + size)], FULL, state)
        out, at = out + part, at + size
    assert out == WHOLE and state.samples == 2000


@pytest.mark.parametrize(
    "bad",
    [
        {"comb_ms": 0.5},
        {"comb_ms": 51},
        {"comb_feedback": 1.0},
        {"comb_mix": 1.1},
        {"ring_hz": -1},
        {"ring_mix": 2},
        {"crush_bits": 1},
        {"gain": 0},
        {"gain": math.nan},
    ],
)
def test_unstable_timbres_are_refused(bad: dict[str, float]) -> None:
    with pytest.raises(ValueError):
        Timbre(**bad)  # type: ignore[arg-type]
