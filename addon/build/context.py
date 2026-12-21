"""Write the Docker build context to stdout: a tar of the tracked files that the image needs.

Untracked and ignored files cannot enter, whatever their name. A new file enters after
`git add`. Git supplies the names, and the content comes from the working tree.
"""

import subprocess
import sys
import tarfile
from pathlib import Path
from typing import IO

ROOT = Path(__file__).resolve().parents[2]
PATHSPECS = [
    "addon/build/Dockerfile",
    "docs/quality/uv-bootstrap.txt",
    ":(glob)docs/provenance/notices/*.txt",
    "pyproject.toml",
    "uv.lock",
    ":(glob)src/mikrobi/**/*.py",
]


def tracked(root: Path) -> list[str]:
    command = ["git", "ls-files", "-z", "--cached", "--", *PATHSPECS]
    return subprocess.check_output(command, cwd=root).decode().split("\0")[:-1]


def without_owner(entry: tarfile.TarInfo) -> tarfile.TarInfo:
    if not entry.isreg():
        raise ValueError(f"{entry.name}: the build context takes only regular files")
    entry.uid = entry.gid = 0
    entry.uname = entry.gname = ""
    return entry


def write(root: Path, names: list[str], output: IO[bytes]) -> None:
    with tarfile.open(fileobj=output, mode="w|") as context:
        for name in names:
            context.add(root / name, name, recursive=False, filter=without_owner)


if __name__ == "__main__":
    write(ROOT, tracked(ROOT), sys.stdout.buffer)
