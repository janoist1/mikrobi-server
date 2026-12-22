"""Metrics of a live session. An observation that cannot be taken never stops its caller."""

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
        try:
            super().mark(name, sample=sample)
        except _Unstamped:
            pass

    def dispatch(self, provider: str, sent: bool) -> None:
        # Without the first stamp of the abort there is nothing to relate this one to.
        if self.markers.get("server_abort_received") is not None:
            try:
                super().dispatch(provider, sent)
            except _Unstamped:
                pass

    def media_written(self) -> None:
        try:
            super().media_written()
        except _Unstamped:
            pass

    def queue(self, depth: int, age: int) -> None:
        try:
            super().queue(depth, min(age, MAX_US))
        except _Unstamped:
            pass
