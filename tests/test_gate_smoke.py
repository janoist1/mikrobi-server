import pytest
from hypothesis import given, settings
from hypothesis import strategies as st
from hypothesis.stateful import RuleBasedStateMachine, invariant, rule

from mikrobi.gate_smoke import positive


@given(positive_value=st.integers(min_value=1), nonpositive_value=st.integers(max_value=0))
def test_positive(positive_value: int, nonpositive_value: int) -> None:
    assert positive(positive_value) is True
    assert positive(nonpositive_value) is False


@pytest.mark.parametrize("factor", [-1, 1])
@given(value=st.integers(min_value=1))
def test_scaled_sign(factor: int, value: int) -> None:
    assert positive(factor * value) is (factor > 0)


class SignCounter(RuleBasedStateMachine):
    def __init__(self) -> None:
        super().__init__()
        self.admitted = 0
        self.rejected = 0
        self.seen = 0

    @rule(value=st.integers())
    def observe(self, value: int) -> None:
        admitted = positive(value)
        assert admitted == (value > 0)
        self.admitted += admitted
        self.rejected += not admitted
        self.seen += 1

    @invariant()
    def counts_match(self) -> None:
        assert self.admitted + self.rejected == self.seen


TestSignCounter = SignCounter.TestCase
TestSignCounter.settings = settings.get_profile("mikrobi")
