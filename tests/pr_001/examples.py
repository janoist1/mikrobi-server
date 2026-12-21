"""Shared synthetic-record helpers for the metric contract tests."""

from pathlib import Path

from tools.metrics.contract import JsonObject, derive_row, load_object

ROOT = Path(__file__).resolve().parents[2]
METRICS = ROOT / "contracts/metrics"


def example(name: str) -> JsonObject:
    return load_object(METRICS / "examples" / f"{name}.json")


def score(registry: JsonObject, name: str, records: list[JsonObject]) -> JsonObject:
    return derive_row(registry, name, records, corpus=load_object(METRICS / "corpus.v1.json"))
