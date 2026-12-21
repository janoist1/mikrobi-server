"""Validate the frozen schema and vectors before emitting or comparing bindings."""

import argparse
import sys
from pathlib import Path

from contracts.services.check import check_services
from tools.schema.bindings import declaration, emit
from tools.schema.check import check
from tools.schema.validator import ContractError, canonical, document, require

ROOT = Path(__file__).resolve().parents[2] / "contracts"


def main(args: list[str] | None = None, root: Path = ROOT) -> int:
    parser = argparse.ArgumentParser(prog="python -m tools.schema")
    commands = parser.add_subparsers(dest="command", required=True)
    commands.add_parser("check")
    for command in ("bindings", "emit"):
        sub = commands.add_parser(command)
        sub.add_argument("--lang", choices=("cpp", "python"), required=True)
        if command == "bindings":
            sub.add_argument("file", type=Path)
    opt = parser.parse_args(args)
    try:
        contract = check(root)
        if opt.command == "emit":
            print(emit(opt.lang, contract))
        elif opt.command == "bindings":
            expected = declaration(opt.lang, contract.control, contract.binary, contract.digest)
            require(
                canonical(document(opt.file.read_bytes())) == canonical(expected), "binding drift"
            )
        else:
            check_services(root / "services", contract.digest, contract.control)
            print("Checked steps", {k: contract.counts[k] for k in ("positive", "shape")})
            print(
                "Decisions skipped by class",
                {
                    k: contract.counts[k]
                    for k in ("negotiation", "order", "state", "event", "admission")
                },
            )
    except ContractError as error:
        print(f"Schema check failed ({error})", file=sys.stderr)
        return 1
    except (ValueError, KeyError, TypeError, OSError, IndexError, RecursionError, StopIteration):
        print("Schema check failed (invalid declaration)", file=sys.stderr)
        return 1
    return 0


if __name__ == "__main__":
    sys.exit(main())
