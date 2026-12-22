"""Run from the root with python -m tools.bench.replay normal --seed 1.

Use --source device and --source server for tools.compare report input arrays.
"""

import argparse
import asyncio
import json
from pathlib import Path
from typing import Never

from tests.harness.fixtures import SCENARIOS, Run
from tests.harness.scenario import exchange
from tools.gates.network import install
from tools.metrics.contract import JsonObject, load_object, load_registry, validate_record


def record(run: Run, source: str) -> JsonObject:
    root = Path(__file__).resolve().parents[3] / "contracts/metrics"
    registry = load_registry(root / "metrics.v1.json")
    # Use the approved simulator metadata and first 320-sample correlation only.
    row = load_object(root / "examples/wake.json")["record"]
    corpus = load_object(root / "corpus.v1.json")
    environment = row["environment"]
    environment.pop("wake_phrase_id")
    environment.update(
        route_class="offline",
        link_cohort="sim",
        corpus_revision=corpus["revision"],
        fixture_id=corpus["tool_fixture_ids"][0],
    )
    aborted = "server_abort_received" in run.trace.server
    outcome = run.trace.outcome
    markers = run.trace.device if source == "device" else run.trace.server
    observed: dict[str, int | None] = dict(markers)
    if source == "server":
        for name in (
            "asr_final",
            "reply_dispatched",
            "first_model_text",
            "first_speakable_segment",
            "synthesis_requested",
            "first_opus",
            "socket_write",
            "output_drained",
        ):
            observed.setdefault(f"server_{name}", None)
    else:
        observed.setdefault("device_first_downlink_accepted", None)
        observed.setdefault("device_playback_drained", None)
    tool = bool(run.storage.attempts and run.storage.attempts[0] == 1)
    phase = "drain" if outcome == "ok" else "tool" if tool else "model"
    row.update(
        revision=registry["revision"],
        run=run.seed,
        session=run.seed,
        origin="button",
        cohort=run.cohort,
        phase="abort" if aborted else phase,
        outcome=outcome,
        reply_class="tool" if tool else "unknown",
        planned_reply_class="tool",
        markers={source: observed},
        counters={"timeouts": int(outcome == "expired")} if source == "server" else {},
    )
    validate_record(registry, row)
    return dict(row)


async def replay(scenario: str, seed: int) -> JsonObject:
    run = Run(scenario, seed=seed)
    await exchange(run)
    return {
        "packets": {"up": run.trace.wire.count("D.media"), "down": run.trace.wire.count("S.media")},
        "device": [record(run, "device")],
        "server": [record(run, "server")],
        "pins": run.vectors.pins,
    }


class Parser(argparse.ArgumentParser):
    def error(self, message: str) -> Never:
        self.exit(2, "Invalid replay arguments. See --help.\n")


def main(argv: list[str] | None = None) -> None:
    parser = Parser(description=__doc__)
    parser.add_argument("scenario", choices=SCENARIOS)
    parser.add_argument("--seed", type=int, required=True)
    parser.add_argument("--source", choices=("all", "device", "server"), default="all")
    args = parser.parse_args(argv)
    if not 1 <= args.seed < 2**31:
        parser.error("seed out of range")
    with asyncio.Runner(loop_factory=asyncio.new_event_loop) as runner:
        result = runner.run(replay(args.scenario, args.seed))
    print(json.dumps(result if args.source == "all" else result[args.source], sort_keys=True))


if __name__ == "__main__":
    install({})
    main()
