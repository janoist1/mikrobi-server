"""Write the Docker build context to stdout: a tar of the tracked files that the image needs.

Untracked and ignored files cannot enter, whatever their name. A new file enters after
`git add`. Git supplies the names, and the content comes from the working tree.
"""

import subprocess
import sys
import tarfile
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


def tracked(root: Path) -> list[str]:
    command = ["git", "ls-files", "-z", "--cached", "--", *PATHSPECS]
    return subprocess.check_output(command, cwd=root).decode().split("\0")[:-1]


def write(root: Path, names: list[str], output: IO[bytes]) -> None:
    with tarfile.open(fileobj=output, mode="w|") as context:
        for name in names:
            data = regular_file(root, Path(name)).read_bytes()
            entry = tarfile.TarInfo(name)  # A plain file without owner or time.
            entry.size = len(data)
            context.addfile(entry, BytesIO(data))


if __name__ == "__main__":
    write(ROOT, tracked(ROOT), sys.stdout.buffer)
