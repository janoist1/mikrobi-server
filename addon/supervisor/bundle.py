"""Write the add-on folder that the Supervisor builds to stdout, as a tar.

    python3.12 -m addon.supervisor.bundle > mikrobi_v1.tar            without the Speech SDK
    python3.12 -m addon.supervisor.bundle --speech > mikrobi_v1.tar   for the owner's own host

As addon/build/context.py: only tracked files get in. The Supervisor wants config.yaml and one
Dockerfile at the top, so the two Dockerfiles become one. An image with the Speech SDK must not
be published (docs/provenance/README.md).
"""

import sys
from pathlib import Path
from typing import IO

from addon.build import context
from tools.gates.inventory import ROOT

HERE = "addon/supervisor"
BASE, REST = "addon/build/Dockerfile", f"{HERE}/Dockerfile"
TOP = {f"{HERE}/config.yaml": "config.yaml", f"{HERE}/translations/hu.yaml": "translations/hu.yaml"}
CODE = [
    "addon/speech/*.py",
    "addon/supervisor/*.py",
    "addon/v1/*.py",
    "tools/talk/folder.py",
    "tools/talk/home_server.py",
    "tools/talk/live.py",
]
SWITCH = "ARG SPEECH=no\n"


def dockerfile(root: Path, *, speech: bool) -> bytes:
    text = "\n".join((root / name).read_text() for name in (BASE, REST))
    if text.count(SWITCH) != 1:
        raise ValueError(f"{REST}: expected one {SWITCH!r}")
    return (text.replace(SWITCH, "ARG SPEECH=yes\n") if speech else text).encode()


def write(root: Path, output: IO[bytes], *, speech: bool) -> None:
    names = context.tracked(root, [*context.PATHSPECS, *TOP, *(f":(glob){path}" for path in CODE)])
    if missing := {BASE, *TOP} - set(names):
        raise ValueError(f"not tracked: {sorted(missing)}")
    names.remove(BASE)
    context.write(root, names, output, TOP, {"Dockerfile": dockerfile(root, speech=speech)})


if __name__ == "__main__":
    if sys.argv[1:] not in ([], ["--speech"]):
        sys.exit("Usage: python3.12 -m addon.supervisor.bundle [--speech]")
    write(ROOT, sys.stdout.buffer, speech=bool(sys.argv[1:]))
