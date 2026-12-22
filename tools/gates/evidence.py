"""Write an allowlisted gate result for local or hosted CI."""

import hashlib
import json
import subprocess
import sys
from pathlib import Path

stage, outcome, mode = sys.argv[1:4]
root = Path("build/gate-evidence")
root.mkdir(parents=True, exist_ok=True)
path = root / "run.json"
if stage == "start":
    for name in ("server.json", "interop.json"):
        (root / name).unlink(missing_ok=True)
    prior = {
        "revision": subprocess.check_output(["git", "rev-parse", "HEAD"], text=True).strip(),
        "working_tree_changes": bool(subprocess.check_output(["git", "status", "--porcelain"])),
        "mode": mode,
        "python": Path(".python-version").read_text().strip(),
        "uv": Path("docs/quality/uv-bootstrap.txt").read_text().split()[0].removeprefix("uv=="),
        "lock_sha256": hashlib.sha256(Path("uv.lock").read_bytes()).hexdigest(),
        "stages": {},
    }
else:
    prior = json.loads(path.read_text())
    prior["stages"][stage] = int(outcome)
path.write_text(json.dumps(prior, indent=2) + "\n")
