import pytest

from tests.pr_001.examples import METRICS
from tools.metrics.contract import JsonObject, load_registry


@pytest.fixture
def registry() -> JsonObject:
    return load_registry(METRICS / "metrics.v1.json")
