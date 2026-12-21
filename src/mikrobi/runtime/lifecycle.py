"""Process lifecycle contract: starting -> ready -> draining -> stopped."""

from collections.abc import Callable, Mapping
from enum import StrEnum


class State(StrEnum):
    STARTING = "starting"
    READY = "ready"
    DRAINING = "draining"
    STOPPED = "stopped"


# Every path to STOPPED passes through DRAINING, also when startup fails or a stop arrives early.
NEXT: Mapping[State, tuple[State, ...]] = {
    State.STARTING: (State.READY, State.DRAINING),
    State.READY: (State.DRAINING,),
    State.DRAINING: (State.STOPPED,),
    State.STOPPED: (),
}


class InvalidTransition(RuntimeError):
    pass


class AdmissionClosed(RuntimeError):
    pass


class Lifecycle:
    """Holds the state.

    Invariants: READY is entered at most once, STOPPED is final, and `observe` sees each
    entered state once, after it took effect.
    """

    def __init__(self, observe: Callable[[State], None]) -> None:
        self._state = State.STARTING
        self._observe = observe

    @property
    def state(self) -> State:
        return self._state

    def advance(self, target: State) -> None:
        """Requires `target` in NEXT[state]. An illegal request changes nothing."""
        if target not in NEXT[self._state]:
            raise InvalidTransition(f"{self._state} -> {target}")
        self._state = target
        self._observe(target)
