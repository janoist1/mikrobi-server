"""Read one JSON batch. Never expose a rejected field, path or partial result."""

import json
import sys
from pathlib import Path

from tools.legacy_timing import import_turns


def _unique(pairs: list[tuple[str, object]]) -> dict[str, object]:
    result = dict(pairs)
    if len(result) != len(pairs):
        raise ValueError("duplicate field")
    return result


def main(args: list[str]) -> int:
    if len(args) != 1:
        return 2
    try:
        data = json.loads(Path(args[0]).read_text(encoding="utf-8"), object_pairs_hook=_unique)
        records = import_turns(data)
    except (ValueError, OSError, RecursionError):
        return 1
    print(json.dumps(records, allow_nan=False))
    return 0


if __name__ == "__main__":
    sys.exit(main(sys.argv[1:]))
