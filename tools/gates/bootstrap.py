"""Require the same bootstrap interpreter and uv version locally and in CI."""

import re
import subprocess
import sys
from pathlib import Path

root = Path(__file__).resolve().parents[2]
python_version = ".".join(map(str, sys.version_info[:3]))
if (
    sys.implementation.name != "cpython"
    or python_version != (root / ".python-version").read_text().strip()
):
    sys.exit("Use the pinned CPython version in .python-version")
requirements = (root / "docs/quality/uv-bootstrap.txt").read_text()
pin = re.fullmatch(r"uv==([\d.]+)(?: --hash=sha256:[0-9a-f]{64})+\n", requirements)
if pin is None:
    sys.exit("Invalid hash-pinned uv bootstrap requirement")
actual = subprocess.check_output(["uv", "--version"], text=True).split()
if actual[:2] != ["uv", pin[1]]:
    sys.exit(f"Expected uv {pin[1]}")
print(f"CPython {python_version}, uv {pin[1]}")
