"""Write the Docker build context to stdout: a tar of the tracked files that the image needs.

Untracked and ignored files cannot enter, whatever their name. A new file enters after
`git add`. Git supplies the names, and the content comes from the working tree.
"""

import subprocess
import sys
import tarfile
from collections.abc import Mapping, Sequence
from io import BytesIO
from pathlib import Path
from typing import IO

from tools.gates.inventory import ROOT, regular_file

PATHSPECS = [
    "addon/build/Dockerfile",
    "docs/quality/uv-bootstrap.txt",
    ":(glob)docs/provenance/notices/*.txt",
    "pyproject.toml",
    "uv.lock",
    ":(glob)src/mikrobi/**/*.py",
]


def tracked(root: Path, pathspecs: Sequence[str] = PATHSPECS) -> list[str]:
    command = ["git", "ls-files", "-z", "--cached", "--", *pathspecs]
    return subprocess.check_output(command, cwd=root).decode().split("\0")[:-1]


def write(
    root: Path,
    names: list[str],
    output: IO[bytes],
    moved: Mapping[str, str] = {},
    made: Mapping[str, bytes] = {},
) -> None:
    """`moved` gives a file another name in the tar. `made` has files of no name here."""
    with tarfile.open(fileobj=output, mode="w|") as context:
        for name, data in (
            *((moved.get(n, n), regular_file(root, Path(n)).read_bytes()) for n in names),
            *made.items(),
        ):
            entry = tarfile.TarInfo(name)  # A plain file without owner or time.
            entry.size = len(data)
            context.addfile(entry, BytesIO(data))


if __name__ == "__main__":
    write(ROOT, tracked(ROOT), sys.stdout.buffer)
