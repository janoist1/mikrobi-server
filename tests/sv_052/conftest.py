"""One worker whose exit only the test decides."""

import pytest

from mikrobi.sessions.core.ports import Effect
from tests.sv_052.test_workers import Stuck, blocking


@pytest.fixture
def delayed(monkeypatch: pytest.MonkeyPatch) -> Stuck:
    """Deliver signals immediately and let each test choose the observed exit."""
    first = Stuck()
    available = [first]

    def kill() -> None:
        first.actions.append("kill")

    async def warm(effect: Effect) -> Stuck:
        assert effect is blocking
        return available.pop() if available else Stuck()

    monkeypatch.setattr(first, "kill", kill)
    monkeypatch.setattr("mikrobi.runtime_workers.pool.prewarm", warm)
    return first
