"""Read only local synthetic PR-001 traces or a single calibration WAV."""

import argparse
import json
import struct
import sys
import wave
from pathlib import Path
from typing import Never

from tools.compare.join import REGISTRY, RecordError, join
from tools.compare.onset import onset
from tools.compare.report import PHRASE, STATS, report
from tools.metrics.contract import JsonObject, load_object, unique_fields


class Parser(argparse.ArgumentParser):
    def error(self, message: str) -> Never:
        raise ValueError("invalid arguments")


def _arguments(argv: list[str] | None) -> argparse.Namespace:
    parser = Parser(prog="python -m tools.compare")
    commands = parser.add_subparsers(dest="command", required=True)
    acoustic = commands.add_parser("onset", help="estimate recorder markers in microseconds")
    acoustic.add_argument("wav", help="mono S16 WAV path or - for stdin")
    acoustic.add_argument(
        "--reference-us",
        required=True,
        type=int,
        help="stimulus duration from first onset, in microseconds",
    )
    compare = commands.add_parser("report", help="compare single-clock JSON arrays")
    compare.add_argument("device", type=Path)
    compare.add_argument("--server", type=Path)
    compare.add_argument("--acoustic", type=Path)
    compare.add_argument("--legacy", action="store_true")
    compare.add_argument("--interval", action="append", choices=REGISTRY["intervals"])
    compare.add_argument("--baseline", type=Path)
    compare.add_argument("--markdown", action="store_true")
    return parser.parse_args(argv)


def _records(path: Path | None) -> list[JsonObject]:
    if path is None:
        return []
    data = json.loads(path.read_text(encoding="utf-8"), object_pairs_hook=unique_fields)
    if not isinstance(data, list):
        raise ValueError("expected records")
    if not data:
        raise ValueError("a named source needs at least one record")
    return data


def _table_rows(result: JsonObject, fields: list[str]) -> list[str]:
    rows = []
    for section in ("pooled", "blocks"):
        for label, blocks in result[section].items():
            for block in blocks:
                env = block["environment"]
                for name, row in block["intervals"].items():
                    cells = [
                        label,
                        env["block"],
                        env.get("fixture_id"),
                        env.get(PHRASE),
                        block.get("planned"),
                        name,
                        *(row.get(k) for k in fields),
                        *(row.get("delta", {}).get(k) for k in STATS),
                    ]
                    rows.append("|".join("null" if v is None else str(v) for v in cells))
    return rows


def _markdown(result: JsonObject) -> str:
    fields = [
        "scope",
        "gate_pass",
        "unplanned_attempts",
        "unplanned_exclusions",
        "unjoined_records",
        "unjoined_attempts",
        "absent_server",
        "unknown_clipping",
        "clipped_attempts",
        "unresolved_limits",
        "attempts",
        "valid_not_failed",
        "missing",
        "failed",
        "observed",
        *STATS,
        "minimum_attempts",
        "baseline_attempts",
        "baseline_candidates",
        "matching_baselines",
        "mismatched_fields",
    ]
    context = ["cohort/origin/reply", "block", "fixture_id", PHRASE, "planned", "interval"]
    headers = [*context, *fields, *("Δ" + k for k in STATS)]
    lines = ["|".join(headers), "|".join(["---"] * len(headers))]
    lines.extend(_table_rows(result, fields))
    skipped = [f"null|null|null|null|null|{k}|{v}" for k, v in result["skipped"].items()]
    for label, blocks in result["blocks"].items():
        for block in blocks:
            env = block["environment"]
            prefix = f"{label}|{env['block']}|{env['fixture_id']}|{env.get(PHRASE, 'null')}|{block['planned']}"
            skipped.extend(f"{prefix}|{k}|{v}" for k, v in block["skipped"].items())
    if skipped:
        lines += [
            "",
            "|".join([*context, "reason"]),
            "|".join(["---"] * (len(context) + 1)),
            *skipped,
        ]
    counters = ["paired", "ambiguous", "mismatched", "unpaired_attempts", "unpaired_records"]
    lines += ["", "|".join(["clock", *counters]), "|".join(["---"] * (len(counters) + 1))]
    for clock in ("server", "recorder"):
        lines.append("|".join([clock, *(str(result["join"][clock][k]) for k in counters)]))
    return "\n".join(lines)


def _run(args: argparse.Namespace) -> int:
    if args.command == "onset":
        if args.wav == "-":
            print(json.dumps(onset(sys.stdin.buffer, reference_us=args.reference_us)))
            return 0
        with Path(args.wav).open("rb") as source:
            print(json.dumps(onset(source, reference_us=args.reference_us)))
        return 0
    joined = join(
        _records(args.device), _records(args.server), _records(args.acoustic), legacy=args.legacy
    )
    baseline = load_object(args.baseline) if args.baseline else None
    result = report(joined, args.interval, baseline)
    print(_markdown(result) if args.markdown else json.dumps(result, allow_nan=False))
    if result["skipped"] or any(b["skipped"] for group in result["blocks"].values() for b in group):
        return 3
    return 0


def main(argv: list[str] | None = None) -> int:
    code = 1
    try:
        args = _arguments(argv)
        code = 5 if args.command == "onset" else 2
        return _run(args)
    except RecordError as exc:
        print(json.dumps(exc.diagnostic), file=sys.stderr)
        return 2
    except (
        ValueError,
        KeyError,
        TypeError,
        AttributeError,
        OSError,
        EOFError,
        wave.Error,
        struct.error,
        RecursionError,
        OverflowError,
    ):
        # Parser and filesystem exceptions can contain paths or rejected input.
        print(json.dumps({"error": code, "source": 0, "index": 0}), file=sys.stderr)
        return 2


if __name__ == "__main__":
    sys.exit(main())
