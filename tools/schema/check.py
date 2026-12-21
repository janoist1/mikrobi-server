"""Reconcile PR-005's sorted shasum list and the combined PR-028 pin."""

from collections import Counter
from dataclasses import dataclass
from hashlib import sha256
from pathlib import Path

from tools.schema.media import validate_layout
from tools.schema.validator import Object, Schema, canonical, document, require
from tools.schema.vectors import EXCEPTIONS, check_vector

REVISION = "schema-v1.0-rc3.1"


@dataclass(frozen=True)
class Checked:
    control: Object
    binary: Object
    digest: str
    counts: Counter[str]


def pin(root: Path, manifest: Object) -> Object:
    revisions = dict(
        schema_revision=REVISION,
        contract_revision=manifest["contract_revision"],
        vector_revision=manifest["vector_revision"],
    )
    hashes = {
        name: sha256((root / "schema" / name).read_bytes()).hexdigest()
        for name in ("control.schema.json", "binary.json")
    }
    payload = canonical({**revisions, **hashes, "vectors": manifest["digest"]})
    return {**revisions, "digest": sha256(payload.encode()).hexdigest()}


def _manifest(v1: Path, paths: list[Path]) -> Object:
    manifest = document((v1 / "manifest.json").read_bytes())
    files = {
        path.relative_to(v1).as_posix(): sha256(path.read_bytes()).hexdigest()
        for path in [v1 / "lifecycle.md", v1 / "telemetry.json", *paths]
    }
    listing = "".join(f"{digest}  {name}\n" for name, digest in sorted(files.items()))
    require(
        paths
        and files == manifest["files"]
        and sha256(listing.encode()).hexdigest() == manifest["digest"],
        "vector manifest",
    )
    return manifest


def _vectors(paths: list[Path], schema: Schema, layout: Object) -> Counter[str]:
    counts: Counter[str] = Counter()
    seen: set[str] = set()
    for path in paths:
        doc = document(path.read_bytes())
        require(doc["kind"] in ("messages", "admission") and doc["vectors"], "vector file")
        for vector in doc["vectors"]:
            require(vector["id"] not in seen, "duplicate vector")
            seen.add(vector["id"])
            if doc["kind"] == "admission":
                counts["admission"] += 1
            else:
                counts.update(check_vector(vector, schema, layout))
    require(EXCEPTIONS.keys() <= seen, "stale exception")
    require(counts["positive"] and counts["shape"], "empty wire coverage")
    return counts


def check(root: Path) -> Checked:
    paths = sorted((root / "v1/vectors").glob("*.json"))
    manifest = _manifest(root / "v1", paths)
    lock = document((root / "schema/lock.json").read_bytes())
    require(lock == pin(root, manifest), "schema digest or revision")
    control = document((root / "schema/control.schema.json").read_bytes())
    binary = document((root / "schema/binary.json").read_bytes())
    schema = Schema(control)
    validate_layout(binary)
    return Checked(control, binary, lock["digest"], _vectors(paths, schema, binary))
