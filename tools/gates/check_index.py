"""Reject partially staged changes before the working-tree fast gate."""

import subprocess
import sys


def changed(*options: str) -> set[bytes]:
    output = subprocess.check_output(["git", "diff", "--name-only", "-z", "--no-renames", *options])
    return set(output.split(b"\0")) - {b""}


if __name__ == "__main__" and changed("--cached") & changed():
    sys.exit("Quality hook: finish staging partial changes before running the fast gate")
