"""Compare reply latency per stage. Offline by default: python -m tools.bench.reply --seed 1."""

import argparse
import asyncio
import json
import os
import sys
from collections.abc import Callable, Coroutine, Mapping, Sequence
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any, Never

from mikrobi.providers.gateway.stream import ATTEMPT_UNITS
from tests.harness.clock import Clock as VirtualClock
from tools.bench.reply.config import (
    HERE,
    Attempt,
    Candidate,
    Requests,
    digest,
    load_candidates,
    load_requests,
)
from tools.bench.reply.live import LiveRefused, Permit, authorize
from tools.bench.reply.report import markdown, summarize
from tools.bench.reply.turn import Budget, Observed, WallClock, drive, run_candidate
from tools.compare.join import CORPUS, REGISTRY
from tools.gates.network import install
from tools.metrics.contract import JsonObject


class Parser(argparse.ArgumentParser):
    def error(self, message: str) -> Never:
        self.exit(2, "Invalid arguments. See --help.\n")


def _arguments(argv: Sequence[str] | None) -> argparse.Namespace:
    parser = Parser(prog="python -m tools.bench.reply", description=__doc__, allow_abbrev=False)
    parser.add_argument("--seed", type=int, default=1)
    parser.add_argument("--repeats", type=int, default=20, help="attempts per fixture")
    parser.add_argument("--candidates", type=Path, default=HERE / "candidates.json")
    parser.add_argument("--only", action="append", help="also run the reference and this candidate")
    parser.add_argument("--markdown", action="store_true")
    parser.add_argument("--owner-approved-live", action="store_true", help="owner only")
    parser.add_argument("--spend-cap-units", type=int, help="gateway units for the whole process")
    args = parser.parse_args(argv)
    if not 1 <= args.seed < 2**31 or not 1 <= args.repeats <= 1000:
        parser.error("out of range")
    return args


def plan(requests: Requests, repeats: int, seed: int) -> list[Attempt]:
    """Interleave the fixtures, so that a cut-off run still covers all of them."""
    return [Attempt(r, repeat, seed) for repeat in range(repeats) for r in requests.requests]


@dataclass
class Run:
    """What one candidate did so far. It outlives an interrupted comparison."""

    observed: list[Observed] = field(default_factory=list)
    units: int = 0
    stopped: bool = False  # Its last attempt had no accepted usage.


async def compare(
    candidates: Sequence[Candidate],
    requests: Requests,
    attempts: Sequence[Attempt],
    budget: Budget,
    permit: Permit | None,
    runs: Mapping[str, Run],
) -> None:
    """Take turns repeat by repeat, each time from the next candidate on, so that a cap or a
    slow hour of the provider meets all of them alike."""
    size = len(requests.requests)
    for repeat in range(len(attempts) // size):
        block = attempts[repeat * size : (repeat + 1) * size]
        first = repeat % len(candidates)
        for candidate in (*candidates[first:], *candidates[:first]):
            run, before = runs[candidate.name], budget.left
            try:
                if permit is None:
                    clock = VirtualClock()
                    work: Coroutine[Any, Any, None] = run_candidate(
                        candidate, block, requests, clock, budget, run.observed
                    )
                    await drive(clock, work)
                else:
                    await run_candidate(
                        candidate, block, requests, WallClock(), budget, run.observed, permit
                    )
            finally:
                run.units += before - budget.left
            if budget.stopped:
                run.stopped = True
                return


def summaries(
    candidates: Sequence[Candidate], runs: Mapping[str, Run], planned: int, live: bool
) -> JsonObject:
    result: JsonObject = {}
    for alias, candidate in enumerate(candidates, 1):
        run = runs[candidate.name]
        result[candidate.name] = summarize(
            candidate,
            run.observed,
            alias=alias,
            planned=planned,
            units=run.units,
            reference=candidates[0],
            baseline=result.get(candidates[0].name),
            live=live,
            without_usage=run.stopped,
        )
    return result


def main(
    argv: Sequence[str] | None = None,
    environ: Mapping[str, str] = os.environ,
    block_network: Callable[[], None] = lambda: install({}),
) -> int:
    args = _arguments(argv)
    try:
        permit = authorize(
            owner_approved=args.owner_approved_live,
            cap_units=args.spend_cap_units,
            environ=environ,
        )
    except LiveRefused as error:
        print(error, file=sys.stderr)
        return 2
    if permit is None:
        block_network()
    try:
        requests = load_requests()
        candidates = load_candidates(args.candidates)
        if args.only:
            known = {candidate.name for candidate in candidates}
            if not known.issuperset(args.only):
                raise ValueError("unknown candidate")
            candidates = [c for i, c in enumerate(candidates) if not i or c.name in args.only]
    except (OSError, ValueError, KeyError, TypeError, AttributeError):
        print("Invalid candidates file.", file=sys.stderr)
        return 2
    # Before the run, which may take long enough for somebody to edit the file.
    inputs = digest(HERE / "requests.json", args.candidates)
    attempts = plan(requests, args.repeats, args.seed)
    live = permit is not None
    # Offline every attempt can spend its worst case, with a session of its own.
    worst = len(attempts) * len(candidates) * (ATTEMPT_UNITS + 1)
    budget = Budget(worst if permit is None else permit.cap_units)
    runs = {candidate.name: Run() for candidate in candidates}
    try:
        with asyncio.Runner(loop_factory=asyncio.new_event_loop) as runner:
            runner.run(compare(candidates, requests, attempts, budget, permit, runs))
    finally:
        # An interrupted live run has been paid for up to here.
        result = {
            "registry": REGISTRY["revision"],
            "corpus": CORPUS["revision"],
            "inputs": inputs,
            "seed": args.seed,
            "repeats": args.repeats,
            "live_model": int(live),
            "delays": "model measured, all others injected" if live else "all injected",
            "model_units": "reported by the gateway" if live else "estimated",
            "stopped_without_usage": int(budget.stopped),
            "candidates": summaries(candidates, runs, len(attempts), live),
        }
        rejected = any(summary["rejected"] for summary in result["candidates"].values())
        print(markdown(result) if args.markdown else json.dumps(result, allow_nan=False))
    if budget.stopped:
        return 4
    if rejected:
        return 5
    complete = all(len(run.observed) == len(attempts) for run in runs.values())
    return 0 if complete else 3


if __name__ == "__main__":
    sys.exit(main())
