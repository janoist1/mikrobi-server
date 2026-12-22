"""Compare reply latency per stage. Offline by default: python -m tools.bench.reply --seed 1."""

import argparse
import asyncio
import json
import os
import sys
from collections.abc import Callable, Coroutine, Mapping, Sequence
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
from tools.bench.reply.turn import Budget, WallClock, drive, run_candidate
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


async def compare(
    candidates: Sequence[Candidate],
    requests: Requests,
    attempts: Sequence[Attempt],
    permit: Permit | None,
) -> JsonObject:
    """The cap counts over all candidates. Offline each can spend its worst case."""
    worst = len(attempts) * ATTEMPT_UNITS
    budget = Budget(worst * len(candidates) if permit is None else permit.cap_units)
    summaries: JsonObject = {}
    for alias, candidate in enumerate(candidates, 1):
        before = budget.left
        if permit is None:
            clock = VirtualClock()
            work: Coroutine[Any, Any, Any] = run_candidate(
                candidate, attempts, requests, clock, budget
            )
            observed = await drive(clock, work)
        else:
            observed = await run_candidate(
                candidate, attempts, requests, WallClock(), budget, permit
            )
        summaries[candidate.name] = summarize(
            candidate,
            observed,
            alias=alias,
            planned=len(attempts),
            units=before - budget.left,
            reference=candidates[0],
            baseline=summaries.get(candidates[0].name),
            live=permit is not None,
        )
    return summaries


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
    attempts = plan(requests, args.repeats, args.seed)
    with asyncio.Runner(loop_factory=asyncio.new_event_loop) as runner:
        summaries = runner.run(compare(candidates, requests, attempts, permit))
    result = {
        "registry": REGISTRY["revision"],
        "corpus": CORPUS["revision"],
        "inputs": digest(HERE / "requests.json", args.candidates),
        "seed": args.seed,
        "repeats": args.repeats,
        "live_model": int(permit is not None),
        "candidates": summaries,
    }
    print(markdown(result) if args.markdown else json.dumps(result, allow_nan=False))
    complete = all(s["quality"]["attempts"] == len(attempts) for s in summaries.values())
    return 0 if complete else 3


if __name__ == "__main__":
    sys.exit(main())
