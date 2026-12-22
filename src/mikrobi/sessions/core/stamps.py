"""Metrics of a live session. An observation that cannot be taken never stops its caller."""

from contextlib import suppress

from mikrobi.metrics.trace import MAX_US, Trace


class _Unstamped(ValueError):
    """The clock went backwards or left the range of metrics-v1.0."""


class LiveTrace(Trace):
    """Inv: only the reading of the clock is contained. The marker then stays null.

    A fence stamps before, between and after its purge and its socket abort. An error
    there would leave the old turn on the wire. Wrong names and values still raise.
    """

    def _stamp(self) -> int:
        try:
            return super()._stamp()
        except ValueError:
            raise _Unstamped from None

    def mark(self, name: str, *, sample: int | None = None) -> None:
        with suppress(_Unstamped):
            super().mark(name, sample=sample)

    def dispatch(self, provider: str, sent: bool) -> None:
        # Without the first stamp of the abort there is nothing to relate this one to.
        if self.markers.get("server_abort_received") is not None:
            with suppress(_Unstamped):
                super().dispatch(provider, sent)

    def media_written(self) -> None:
        with suppress(_Unstamped):
            super().media_written()

    def queue(self, depth: int, age: int) -> None:
        with suppress(_Unstamped):
            super().queue(depth, min(age, MAX_US))
