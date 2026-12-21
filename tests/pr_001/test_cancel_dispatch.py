"""The remote cancel-dispatch deadline needs evidence from every applicable provider."""

import pytest

from tests.pr_001.examples import example, score
from tools.metrics.contract import JsonObject


def test_abort_dispatch_over_100_ms_misses_deadline(registry: JsonObject) -> None:
    name = "server_abort_to_cancel_dispatch_complete"
    record = example("abort")["record"]
    record["markers"]["server"]["server_cancel_dispatch_complete"] = 1730001
    record["markers"]["server"]["server_tts_cancel_dispatched"] = 1730001
    observed = score(registry, name, [record])["max_us"]
    assert observed == 130000 > registry["intervals"][name]["gate"]["max"]["lte_us"]


def test_cancel_dispatch_rejects_inconsistent_aggregate(registry: JsonObject) -> None:
    record = example("abort")["record"]
    marks = record["markers"]["server"]
    marks["server_asr_cancel_dispatched"] = marks["server_cancel_dispatch_complete"]
    marks["server_tts_cancel_dispatched"] = 1730001
    with pytest.raises(ValueError, match="inconsistent cancel dispatch aggregate"):
        score(registry, "server_abort_to_cancel_dispatch_complete", [record])


@pytest.mark.parametrize("provider_marks", [{}, {"server_asr_cancel_dispatched": None}])
def test_cancel_dispatch_preserves_missing_provider_evidence(
    registry: JsonObject, provider_marks: JsonObject
) -> None:
    record = example("abort")["record"]
    marks = record["markers"]["server"]
    if not provider_marks:
        del marks["server_tts_cancel_dispatched"]
    marks.update(provider_marks)
    name = "server_abort_to_cancel_dispatch_complete"
    with pytest.raises(ValueError, match="inconsistent cancel dispatch aggregate"):
        score(registry, name, [record])
    marks["server_cancel_dispatch_complete"] = None
    row = score(registry, name, [record])
    assert (row["attempted"], row["valid"], row["missing"], row["max_us"]) == (1, 0, 1, None)


@pytest.mark.parametrize("stage", ["acknowledged", "completed"])
@pytest.mark.parametrize("observed_us", [1760001, None])
def test_cancel_dispatch_rejects_omitted_provider_dispatch(
    registry: JsonObject, stage: str, observed_us: int | None
) -> None:
    record = example("abort")["record"]
    marks = record["markers"]["server"]
    marks[f"server_model_cancel_{stage}"] = observed_us
    name = "server_abort_to_cancel_dispatch_complete"
    with pytest.raises(ValueError, match="inconsistent cancel dispatch aggregate"):
        score(registry, name, [record])
    marks["server_cancel_dispatch_complete"] = None
    assert score(registry, name, [record])["missing"] == 1
