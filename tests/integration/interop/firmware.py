"""The sim robot of the pinned firmware revision: find it, check its contract, build it once.

    build = prepare()          # build.sim, build.identity
    python -m tests.integration.interop.firmware      only this step

`firmware.lock.json` names the revision and the digests of the voice and the service contract. The checkout is
MIKROBI_FIRMWARE_DIR, or `mikrobi-firmware` beside the main checkout of this repository. It
only has to contain the pinned commit. What gets built is always that commit, copied to
build/interop, so other work in the checkout neither helps nor hurts. Nothing is written there.

Everything that does not fit raises Mismatch. Nothing here is skipped.
"""

import io
import json
import os
import re
import subprocess
import sys
import tarfile
from dataclasses import dataclass
from hashlib import sha256
from pathlib import Path
from typing import Any

from mikrobi.adapters.v1.hello.negotiation import SCHEMA_DIGEST, VECTOR_DIGEST

ROOT = Path(__file__).resolve().parents[3]
LOCK = Path(__file__).with_name("firmware.lock.json")
VARIABLE = "MIKROBI_FIRMWARE_DIR"
PRESET = "host-debug"  # With the address and undefined behavior sanitizers.
TARGETS = ("mikrobi_sim", "wire_test", "harness_test")
PROGRAMS = ("app/mikrobi_sim", "tests/FW-018/wire_test", "harness_test")
SERVICE_VECTORS = ("release.json",)
RECEIPT = "receipt.json"
CONTRACT = "tests/harness/contract"
KEPT_ENVIRONMENT = ("PATH", "HOME", "TMPDIR", "LC_ALL", "DEVELOPER_DIR")


class Mismatch(Exception):
    """The two sides do not belong together, or one of them is missing."""


@dataclass(frozen=True, slots=True)
class Build:
    tree: Path
    sim: Path
    vector_tests: tuple[tuple[Path, str, int], ...]
    """Binary, filter and the number of cases that have to run."""
    identity: dict[str, Any]


def environment() -> dict[str, str]:
    """Without GIT_DIR of a hook, compiler flags or anything private."""
    return {name: os.environ[name] for name in KEPT_ENVIRONMENT if name in os.environ}


def git(directory: Path, *args: str) -> bytes:
    done = subprocess.run(["git", *args], cwd=directory, env=environment(), capture_output=True)
    if done.returncode:
        raise Mismatch(f"git {args[0]} failed in the checkout {directory.name}")
    return done.stdout


def find_checkout() -> Path:
    if named := os.environ.get(VARIABLE):
        found = Path(named).resolve()
    else:
        common = git(ROOT, "rev-parse", "--path-format=absolute", "--git-common-dir")
        found = Path(common.decode().strip()).parent.parent / "mikrobi-firmware"
    if not (found / ".git").exists():
        raise Mismatch(f"no firmware checkout: clone it as a sibling or set {VARIABLE}")
    return found


def materialize(checkout: Path, revision: str, tree: Path) -> None:
    """Copy the commit. Only files that differ are written, so an old build stays valid.

    A file that had to be written again makes the receipt of the build void.
    """
    found = subprocess.run(
        ["git", "rev-parse", "--verify", "--quiet", f"{revision}^{{commit}}"],
        cwd=checkout,
        env=environment(),
        capture_output=True,
    )
    # A tag object also has a digest, but not that of its commit.
    if found.returncode or found.stdout.decode().strip() != revision:
        raise Mismatch(f"the firmware checkout has no commit {revision}: fetch it")
    with tarfile.open(fileobj=io.BytesIO(git(checkout, "archive", revision))) as archive:
        for member in archive:
            target = tree / member.name
            if member.isdir():
                target.mkdir(parents=True, exist_ok=True)
                continue
            source = archive.extractfile(member)
            if source is None:
                raise Mismatch(f"{member.name} is no regular file")
            data = source.read()
            if not target.is_file() or target.read_bytes() != data:
                (tree / RECEIPT).unlink(missing_ok=True)
                target.parent.mkdir(parents=True, exist_ok=True)
                target.write_bytes(data)
                target.chmod(member.mode & 0o777)


def check_contract(lock: dict[str, Any], tree: Path) -> None:
    """One contract on both sides, byte for byte where both carry the same file."""
    pinned = lock["contract"]
    theirs = json.loads((tree / CONTRACT / "lock.json").read_text())
    claims = {
        "server": (SCHEMA_DIGEST, VECTOR_DIGEST),
        "firmware": (theirs["schema"]["digest"], theirs["v1_manifest_digest"]),
    }
    for side, claim in claims.items():
        if claim != (pinned["schema"], pinned["vectors"]):
            raise Mismatch(f"the {side} implements another contract than the lock names")
    if theirs["schema"]["contract_revision"] != pinned["revision"]:
        raise Mismatch("the firmware names another contract revision")
    ours, others = ROOT / "contracts/v1/vectors", tree / CONTRACT / "v1/vectors"
    names = sorted(path.name for path in ours.iterdir())
    if not names or names != sorted(path.name for path in others.iterdir()):
        raise Mismatch("the two sides have different vector files")
    compare(ours, others, names)
    check_services(lock["services"], theirs["services"], tree)


def check_services(pinned: dict[str, str], theirs: dict[str, str], tree: Path) -> None:
    """The service contract. The firmware carries only the vector files that it implements."""
    ours = json.loads((ROOT / "contracts/services/lock.json").read_text())
    wanted = (pinned["revision"], pinned["digest"], SCHEMA_DIGEST)
    for side, claim in {"server": ours, "firmware": theirs}.items():
        if (claim["service_revision"], claim["digest"], claim["voice_digest"]) != wanted:
            raise Mismatch(f"the {side} implements another service contract than the lock names")
    others = tree / CONTRACT / "services/vectors"
    names = sorted(path.name for path in others.iterdir())
    if not set(SERVICE_VECTORS) <= set(names):
        raise Mismatch("the firmware lacks a service vector file")
    compare(ROOT / "contracts/services/vectors", others, names)


def compare(ours: Path, others: Path, names: list[str]) -> None:
    for name in names:
        ours_has = (ours / name).is_file()
        if not ours_has or (ours / name).read_bytes() != (others / name).read_bytes():
            raise Mismatch(f"{name} differs between the two sides")


def digests(built: Path) -> dict[str, str]:
    return {name: sha256((built / name).read_bytes()).hexdigest() for name in PROGRAMS}


def built_tree(checkout: Path, tree: Path) -> Path:
    """The build directory. The receipt lets the hosted job build beside the container."""
    built, receipt = tree / "build" / PRESET, tree / RECEIPT
    if not receipt.is_file():
        compile_tree(checkout, tree)
        receipt.write_text(json.dumps(digests(built)))
    elif json.loads(receipt.read_text()) != digests(built):
        raise Mismatch(f"the programs are not the ones that were built: delete {tree.name}")
    return built


def compile_tree(checkout: Path, tree: Path) -> None:
    tools = checkout / ".venv"
    if not (tools / "bin/ninja").exists():
        raise Mismatch("the firmware checkout has no .venv: run `uv sync --locked` in it")
    link = tree / ".venv"
    if not link.is_symlink() or link.readlink() != tools:
        link.unlink(missing_ok=True)
        link.symlink_to(tools)
    mac = sys.platform == "darwin"
    compilers = (
        {"CC": "clang", "CXX": "clang++"} if mac else {"CC": "clang-18", "CXX": "clang++-18"}
    )
    cmake = str(tools / "bin/cmake")
    log = tree / "build.log"
    with log.open("wb") as output:
        for step in (
            ("--preset", PRESET),
            ("--build", "--preset", PRESET, "--parallel", "3", "--target", *TARGETS),
        ):
            if subprocess.run(
                [cmake, *step],
                cwd=tree / "host",
                env=environment() | compilers,
                stdin=subprocess.DEVNULL,
                stdout=output,
                stderr=subprocess.STDOUT,
            ).returncode:
                tail = "\n".join(log.read_text(errors="replace").splitlines()[-30:])
                raise Mismatch(f"the firmware does not build:\n{tail}")


def prepare(lock_file: Path = LOCK) -> Build:
    lock = json.loads(lock_file.read_text())
    revision = lock["firmware"]["revision"]
    if not re.fullmatch("[0-9a-f]{40}", revision):  # Git would resolve any expression.
        raise Mismatch("the lock needs a full firmware revision")
    checkout = find_checkout()
    tree = ROOT / "build/interop" / revision
    materialize(checkout, revision, tree)
    check_contract(lock, tree)
    built = built_tree(checkout, tree)
    sim, wire, harness = (built / name for name in PROGRAMS)
    return Build(
        tree,
        sim,
        (
            (wire, "*", 13),
            (harness, "*vector*,*release*,*job*", 8),  # The voice contract and PR-016.
        ),
        {
            "contract": lock["contract"],
            "services": lock["services"],
            "firmware": {
                "revision": revision,
                "preset": PRESET,
                "sim_sha256": sha256(sim.read_bytes()).hexdigest(),
            },
            "server": {
                "revision": git(ROOT, "rev-parse", "HEAD").decode().strip(),
                "working_tree_changes": bool(git(ROOT, "status", "--porcelain")),
            },
        },
    )


if __name__ == "__main__":
    try:
        print(json.dumps(prepare().identity, indent=2))
    except Mismatch as error:
        sys.exit(f"Interoperability: {error}")
