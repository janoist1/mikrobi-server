"""Run chosen fixtures of the comparison in virtual time, with exact delays."""

import asyncio
from collections.abc import Sequence
from dataclasses import replace
from typing import Any

from tests.harness.clock import Clock
from tools.bench.reply.__main__ import plan
from tools.bench.reply.config import (
    MODEL_STAGES,
    STAGES,
    Candidate,
    Delay,
    Requests,
    load_candidates,
    load_requests,
)
from tools.bench.reply.parts import ScriptedPool
from tools.bench.reply.report import summarize
from tools.bench.reply.turn import Budget, Observed, drive, run_candidate
from tools.metrics.contract import JsonObject

# Distinct, so that a swapped stage cannot pass.
EXACT = {
    "partial": 100_000,
    "asr_final": 51_000,
    "dispatch": 31_000,
    "first_text": 753_000,
    "chunk": 41_000,
    "done": 17_000,
    "synthesis": 241_000,
    "connect": 123_000,
    "opus": 3_000,
    "send": 7_000,
}
UNITS = 1 << 30


def candidate(name: str = "reference", /, **delays: int) -> Candidate:
    """A shipped candidate with fixed delays."""
    chosen = next(c for c in load_candidates() if c.name == name)
    exact = {stage: Delay(us) for stage, us in (EXACT | delays).items()}
    assert exact.keys() == {*STAGES, *MODEL_STAGES}
    return replace(chosen, delays=exact)


def requests(*fixtures: int) -> Requests:
    known = load_requests()
    return replace(known, requests=tuple(r for r in known.requests if r.fixture in fixtures))


def run(
    chosen: Candidate,
    *fixtures: int,
    repeats: int = 1,
    seed: int = 1,
    budget: Budget | None = None,
    pool: ScriptedPool | None = None,
    clock: Clock | None = None,
) -> list[Observed]:
    clock = clock or Clock()
    asked = requests(*fixtures)
    done: list[Observed] = []
    attempts = plan(asked, repeats, seed)
    work = run_candidate(chosen, attempts, asked, clock, budget or Budget(UNITS), done, pool=pool)
    with asyncio.Runner(loop_factory=asyncio.new_event_loop) as runner:
        runner.run(drive(clock, work))
    return done


def summary(
    chosen: Candidate,
    observed: Sequence[Observed],
    *,
    baseline: JsonObject | None = None,
    planned: int | None = None,
) -> JsonObject:
    return summarize(
        chosen,
        observed,
        alias=1,
        planned=len(observed) if planned is None else planned,
        units=0,
        reference=candidate(),
        baseline=baseline,
    )


def pooled(result: JsonObject, path: str) -> dict[str, Any]:
    """The rows of the only block, PR-002 intervals and bench spans together."""
    ((group,),) = result["reports"][path]["pooled"].values()
    rows: dict[str, Any] = group["intervals"] | result["bench_spans"][path]
    return rows


def medians(chosen: Candidate, *fixtures: int, path: str = "ordinary") -> dict[str, float]:
    rows = pooled(summary(chosen, run(chosen, *fixtures)), path)
    return {name: row["median_us"] for name, row in rows.items()}
