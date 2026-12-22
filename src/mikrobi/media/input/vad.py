"""State belongs to one upload. A future rights-cleared Silero adapter
can share immutable weights and must keep recurrent tensors per instance.
"""

from typing import Protocol

WINDOW = 512


class Vad(Protocol):
    def voiced(self, window: tuple[float, ...]) -> bool:
        """Consume exactly 512 normalized mono samples at 16 kHz in order.

        Return one speech decision and advance only this detector's state.
        """
        ...


def _check_window(window: tuple[float, ...]) -> None:
    if len(window) != WINDOW:
        raise ValueError("expected 512 VAD samples")


class EnergyVad:
    """Compare RMS against a minimum and three times the local noise RMS."""

    def __init__(self) -> None:
        self._noise_power = 0.003**2

    def voiced(self, window: tuple[float, ...]) -> bool:
        _check_window(window)
        power = sum(sample * sample for sample in window) / WINDOW
        if power >= max(0.01**2, 9 * self._noise_power):
            return True
        # A sustained utterance must not train the noise estimate upwards.
        self._noise_power += (power - self._noise_power) / 16
        return False


class ScriptedVad:
    """One deterministic decision per window. Exhaustion is a fixture error."""

    def __init__(self, decisions: tuple[bool, ...]) -> None:
        self._decisions = iter(decisions)

    def voiced(self, window: tuple[float, ...]) -> bool:
        _check_window(window)
        try:
            return next(self._decisions)
        except StopIteration:
            raise RuntimeError("VAD script exhausted") from None
