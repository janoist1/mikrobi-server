"""Contract: which states follow which, and what an observer sees."""

from itertools import product

import pytest

from mikrobi.runtime.lifecycle import InvalidTransition, Lifecycle, State

LEGAL = {
    (State.STARTING, State.READY),
    (State.STARTING, State.DRAINING),
    (State.READY, State.DRAINING),
    (State.DRAINING, State.STOPPED),
}
PATH = {
    State.STARTING: [],
    State.READY: [State.READY],
    State.DRAINING: [State.DRAINING],
    State.STOPPED: [State.DRAINING, State.STOPPED],
}


@pytest.mark.parametrize(("source", "target"), product(State, State))
def test_only_contract_transitions_are_accepted(source: State, target: State) -> None:
    seen: list[State] = []
    lifecycle = Lifecycle(seen.append)
    for step in PATH[source]:
        lifecycle.advance(step)
    assert lifecycle.state is source
    if (source, target) in LEGAL:
        lifecycle.advance(target)
        assert lifecycle.state is target
        assert seen == [*PATH[source], target]
    else:
        with pytest.raises(InvalidTransition):
            lifecycle.advance(target)
        assert lifecycle.state is source
        assert seen == PATH[source]


def test_observer_runs_after_the_state_changed() -> None:
    observed: list[bool] = []
    lifecycle = Lifecycle(lambda state: observed.append(lifecycle.state is state))
    lifecycle.advance(State.READY)
    assert observed == [True]
