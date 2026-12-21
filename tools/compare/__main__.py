"""Read only local synthetic PR-001 traces or a single calibration WAV."""

import argparse
import json
import struct
import sys
import wave
from pathlib import Path
from typing import Never

from tests.pr_001.validator import JsonObject, load_object, unique_fields
from tools.compare.join import REGISTRY, join
from tools.compare.onset import onset
from tools.compare.report import STATS, report


class Parser(argparse.ArgumentParser):
    def error(self, message: str) -> Never:
        raise ValueError("invalid arguments")


def _arguments(argv: list[str] | None) -> argparse.Namespace:
    parser = Parser(prog="python -m tools.compare")
    commands = parser.add_subparsers(dest="command", required=True)
    acoustic = commands.add_parser("onset", help="estimate recorder markers in microseconds")
    acoustic.add_argument("wav", help="mono S16 WAV path or - for stdin")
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
    if not isinstance(data, list) or not all(isinstance(item, dict) for item in data):
        raise ValueError("expected records")
    return data


def _markdown(result: JsonObject) -> str:
    fields = ["attempts", "valid", "missing", "failed", "observed", *STATS]
    headers = ["cohort/origin/reply", "block", "interval", *fields, *("Δ" + k for k in STATS)]
    lines = ["|".join(headers), "|".join(["---"] * len(headers))]
    for label, blocks in result["blocks"].items():
        for block in blocks:
            for name, row in block["intervals"].items():
                cells = [
                    label,
                    block["environment"]["block"],
                    name,
                    *(row[k] for k in fields),
                    *row["delta"].values(),
                ]
                lines.append("|".join("null" if v is None else str(v) for v in cells))
    counters = ["paired", "ambiguous", "mismatched", "unpaired_attempts", "unpaired_records"]
    lines += ["", "|".join(["clock", *counters]), "|".join(["---"] * (len(counters) + 1))]
    for clock in ("server", "recorder"):
        lines.append("|".join([clock, *(str(result["join"][clock][k]) for k in counters)]))
    return "\n".join(lines)


def _run(args: argparse.Namespace) -> str:
    if args.command == "onset":
        if args.wav == "-":
            return json.dumps(onset(sys.stdin.buffer))
        with Path(args.wav).open("rb") as source:
            return json.dumps(onset(source))
    joined = join(
        _records(args.device), _records(args.server), _records(args.acoustic), legacy=args.legacy
    )
    baseline = load_object(args.baseline) if args.baseline else None
    result = report(joined, args.interval, baseline)
    return _markdown(result) if args.markdown else json.dumps(result, allow_nan=False)


def main(argv: list[str] | None = None) -> int:
    try:
        print(_run(_arguments(argv)))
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
        print("2", file=sys.stderr)
        return 2
    return 0


if __name__ == "__main__":
    sys.exit(main())
