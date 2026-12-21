"""Lint, type-check and compile precisely the authored Python inventory."""

import py_compile
import subprocess
import sys
from pathlib import Path

from tools.gates.inventory import ROOT, inventory, python_files


def main(check: str) -> None:
    files = python_files(ROOT, inventory())
    if not files:
        raise ValueError("no authored Python sources")
    ruff = Path(sys.executable).absolute().parent / "ruff"
    if check == "lint":
        for start in range(0, len(files), 100):
            batch = files[start : start + 100]
            for args in (["format", "--check"], ["check", "--ignore-noqa"]):
                subprocess.run([ruff, *args, "--config", "pyproject.toml", *batch], check=True)
    else:
        subprocess.run([sys.executable, "-m", "mypy", "--strict", *files], check=True)
        subprocess.run([sys.executable, "-m", "compileall", "-q", "src"], check=True)
        for file in files:
            py_compile.compile(str(file), doraise=True)


if __name__ == "__main__":
    try:
        main(sys.argv[1])
    except (OSError, ValueError, subprocess.SubprocessError, py_compile.PyCompileError) as error:
        sys.exit(f"Python gate: {error}")
