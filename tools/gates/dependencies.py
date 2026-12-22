"""Reconcile reviewed wheel artifacts, platform installations and workflow actions."""

import argparse
import hashlib
import json
import re
import sys
import tomllib
from importlib.metadata import Distribution, distributions
from pathlib import Path
from typing import Any
from urllib.parse import urlsplit

ROOT = Path(__file__).resolve().parents[2]
HEX = re.compile(r"[0-9a-f]{64}")
ACTION_SHA = re.compile(r"[0-9a-f]{40}")
NOTICE_PLATFORMS = {"mac": "darwin", "linux": "linux", "windows": "win32"}
PROJECT = "pyproject.toml"
NOTICE_DIRECTORY = Path("docs/provenance/notices")
SPDX_TOKEN = re.compile(r"[^()\s]+")
PERMISSIVE_LICENSES = frozenset(
    "MIT BSD-2-Clause BSD-3-Clause 0BSD Apache-2.0 ISC Zlib CC0-1.0 PSF-2.0".split()
)

# Exact proprietary terms that the owner approved for one version of one package: the reference,
# the version and the digest of its LICENSE.md. No other package may use them.
PACKAGE_TERMS = {
    "azure-cognitiveservices-speech": (
        "LicenseRef-Microsoft-Speech-SDK-1.53.2",
        "1.53.2",
        "3339202801c0a08939229159994a66bc18425f87218ba176f220f61d340679a3",
    )
}


def load(path: str) -> dict[str, Any]:
    return tomllib.loads((ROOT / path).read_text(encoding="utf-8"))


def digest(data: bytes) -> str:
    return hashlib.sha256(data).hexdigest()


def validate_artifacts(package: dict[str, Any], approval: dict[str, Any]) -> None:
    artifacts = {}
    for artifact in [*package["wheels"], *([package["sdist"]] if "sdist" in package else [])]:
        url, checksum = artifact["url"], artifact["hash"]
        parsed = urlsplit(url)
        if (
            parsed.scheme != "https"
            or parsed.netloc != "files.pythonhosted.org"
            or parsed.query
            or parsed.fragment
            or not parsed.path.startswith("/packages/")
            or not checksum.startswith("sha256:")
            or not HEX.fullmatch(checksum[7:])
            or url in artifacts
        ):
            raise ValueError(f"{package['name']}: invalid artifact origin, digest or duplicate")
        artifacts[url] = checksum
    actual = digest(json.dumps(artifacts, sort_keys=True, separators=(",", ":")).encode())
    if actual != approval["artifacts_sha256"]:
        raise ValueError(f"{package['name']}: locked artifact inventory differs from approval")


def validate_lock(policy: dict[str, Any]) -> None:
    project = load(PROJECT)
    local = project["project"]["name"]
    permitted = policy["packages"]
    seen: set[str] = set()
    for package in load("uv.lock")["package"]:
        name, version, source = (package[key] for key in ("name", "version", "source"))
        if name == local and source in ({"virtual": "."}, {"editable": "."}):
            continue
        entry = permitted.get(name)
        if (
            source != {"registry": policy["registry"]}
            or not entry
            or entry["version"] != version
            or not package.get("wheels")
            or name in seen
        ):
            raise ValueError(f"unlisted wheel dependency, version or source: {name}=={version}")
        validate_artifacts(package, entry)
        seen.add(name)
    if seen != permitted.keys():
        raise ValueError(f"unused allow-list entries: {', '.join(sorted(permitted.keys() - seen))}")
    for requirement in project.get("build-system", {}).get("requires", []):
        name, _, version = requirement.partition("==")
        if name not in permitted or permitted[name]["version"] != version:
            raise ValueError(f"unlisted build dependency: {requirement}")


def validate_terms(name: str, entry: dict[str, Any]) -> None:
    from packaging.licenses import InvalidLicenseExpression, canonicalize_license_expression

    expression = entry["metadata_spdx"]
    try:
        license_terms = canonicalize_license_expression(entry["license"])
    except InvalidLicenseExpression:
        raise ValueError(f"{name}: unapproved license expression") from None
    if expression and license_terms not in {expression, f"{expression} AND PSF-2.0"}:
        raise ValueError(f"{name}: declared license disagrees with wheel SPDX terms")
    approved = PERMISSIVE_LICENSES | {"MPL-2.0", "LLVM-exception", "OR", "AND", "WITH"}
    if name in PACKAGE_TERMS:
        reference, version, license_sha256 = PACKAGE_TERMS[name]
        texts = [value for key, value in entry["notices"].items() if key.endswith("/LICENSE.md")]
        if entry["version"] != version or not texts or any(t != [license_sha256] for t in texts):
            raise ValueError(f"{name}: unapproved license version or text")
        approved = frozenset({reference})
    if set(SPDX_TOKEN.findall(license_terms)) - approved or not entry["notices"]:
        raise ValueError(f"{name}: unapproved license expression or missing notice declarations")
    for notice in entry["notices"]:
        notice_selector(name, notice)


def validate_bundled(packages: dict[str, Any], shipped: set[str], root: Path = ROOT) -> None:
    """Check notices kept in this repository for bundled code whose wheel ships none.

    `shipped` names the notices in the image context. They must be exactly the recorded ones.
    """
    from packaging.licenses import InvalidLicenseExpression, canonicalize_license_expression

    from tools.gates.inventory import regular_file

    recorded = set()
    for name, entry in packages.items():
        for component, record in entry.get("bundled", {}).items():
            label = f"{name}: bundled {component}"
            try:
                permissive = is_permissive_license(
                    canonicalize_license_expression(record["license"])
                )
            except InvalidLicenseExpression:
                raise ValueError(f"{label} has an invalid license expression") from None
            if not permissive:
                raise ValueError(f"{label} needs owner approval")
            notice = Path(record["notice"])
            if notice.parent != NOTICE_DIRECTORY or notice.suffix != ".txt":
                raise ValueError(f"{label} needs a .txt notice in {NOTICE_DIRECTORY}")
            data = regular_file(root, notice).read_bytes()
            if not data.strip() or digest(data) != record["sha256"]:
                raise ValueError(f"{label} has an empty or changed notice")
            recorded.add(notice.as_posix())
    if recorded != shipped:
        raise ValueError(f"tracked and recorded notices differ: {sorted(recorded ^ shipped)}")


def is_permissive_license(expression: str) -> bool:
    """Check that a canonical SPDX expression uses only the permissive set."""
    return set(SPDX_TOKEN.findall(expression)) <= PERMISSIVE_LICENSES | {"AND", "OR"}


def locked_runtime_graph(
    project: dict[str, Any], locked: list[dict[str, Any]]
) -> tuple[set[str], dict[str, str]]:
    """Return the runtime roots and all locked wheel versions they reach across platforms."""
    from packaging.requirements import Requirement
    from packaging.utils import canonicalize_name

    requirements = [
        *project.get("dependencies", []),
        *(item for extra in project.get("optional-dependencies", {}).values() for item in extra),
    ]
    roots: set[str] = set()
    pending: list[tuple[str, str]] = []
    for requirement in map(Requirement, requirements):
        root_name = canonicalize_name(requirement.name)
        roots.add(root_name)
        pending.append((root_name, ""))
        pending.extend(
            (root_name, canonicalize_name(extra)) for extra in sorted(requirement.extras)
        )

    by_name = {package["name"]: package for package in locked}
    visited: set[tuple[str, str]] = set()
    versions: dict[str, str] = {}
    while pending:
        name, extra = pending.pop()
        if (name, extra) in visited:
            continue
        visited.add((name, extra))
        if name not in by_name:
            raise ValueError(f"runtime provenance for {name}: missing locked distribution")
        package = by_name[name]
        versions[name] = package["version"]
        if extra:
            edges = package.get("optional-dependencies", {}).get(extra, [])
        else:
            edges = package.get("dependencies", [])
        for edge in edges:
            pending.append((edge["name"], ""))
            pending.extend((edge["name"], requested) for requested in edge.get("extra", []))
    return roots, versions


def validate_runtime_provenance(
    project: dict[str, Any],
    candidates: list[dict[str, Any]],
    packages: dict[str, Any],
    locked: list[dict[str, Any]],
) -> None:
    """Require verified use at runtime roots and allow permissive wheel approvals for transitives."""
    from packaging.licenses import InvalidLicenseExpression, canonicalize_license_expression
    from packaging.utils import canonicalize_name

    roots, versions = locked_runtime_graph(project, locked)
    by_name: dict[str, dict[str, Any]] = {}
    for candidate in candidates:
        # Every record states its wheel, or "" for anything else, so that a missing or misspelled
        # field cannot hide a hold from the permissive path below.
        name = candidate.get("distribution")
        record_id = str(candidate.get("id", ""))
        if not isinstance(name, str) or (not name and canonicalize_name(record_id) in versions):
            raise ValueError(f"runtime provenance for {record_id}: missing distribution")
        if not name:
            continue
        distribution = canonicalize_name(name, validate=True)
        if distribution in by_name:
            raise ValueError(f"runtime provenance for {distribution}: duplicate distribution")
        by_name[distribution] = candidate

    for name, version in versions.items():
        package = packages.get(name)
        if not package or package["version"] != version:
            raise ValueError(
                f"runtime provenance for {name}: missing wheel approval at locked version"
            )
        try:
            approved = canonicalize_license_expression(package["license"])
            permissive = is_permissive_license(approved)
            record = by_name.get(name)
            if record is None and name not in roots and permissive:
                continue
            validate_runtime_use(name, version, record, approved, permissive)
        except InvalidLicenseExpression:
            raise ValueError(f"runtime provenance for {name}: invalid license expression") from None


def validate_runtime_use(
    name: str, version: str, candidate: dict[str, Any] | None, approved: str, permissive: bool
) -> None:
    from packaging.licenses import canonicalize_license_expression

    if (
        candidate is None
        or candidate.get("disposition") != "use"
        or candidate.get("verified") is not True
        or candidate.get("revision") != version
        or candidate.get("approval") not in {"approved", "policy"}
    ):
        raise ValueError(f"runtime provenance for {name}: expected verified use at locked version")
    if canonicalize_license_expression(candidate.get("license", "")) != approved:
        raise ValueError(f"runtime provenance for {name}: license differs from wheel approval")
    if candidate["approval"] == "policy" and not permissive:
        raise ValueError(f"runtime provenance for {name}: license needs owner approval")


def notice_selector(name: str, notice: str) -> tuple[str | None, str]:
    selector, separator, path = notice.partition(":")
    if not separator:
        return None, selector
    if selector not in NOTICE_PLATFORMS:
        raise ValueError(f"{name}: unknown notice selector {selector}")
    return NOTICE_PLATFORMS[selector], path


def validate_notice_files(
    name: str, wheel: Distribution, notices: dict[str, list[str]], platform: str = sys.platform
) -> None:
    files = {str(path): path for path in wheel.files or []}
    metadata = [
        path.removesuffix("/METADATA") for path in files if path.endswith(".dist-info/METADATA")
    ]
    if len(metadata) != 1:
        raise ValueError(f"{name}: expected one distribution metadata directory")
    verified = 0
    for key, checksums in notices.items():
        selector, notice = notice_selector(name, key)
        if selector is not None and selector != platform:
            continue
        relative = Path(notice)
        if not relative.parts or relative.is_absolute() or ".." in relative.parts:
            raise ValueError(f"{name}: invalid notice path")
        exact = f"{metadata[0]}/{notice}" if notice.startswith(("LICENSE", "licenses/")) else notice
        file = files.get(exact)
        if file is None or not Path(file.locate()).is_file():
            raise ValueError(f"missing installed notice for {name}: {notice}")
        data = Path(file.locate()).read_bytes()
        if not data.strip() or digest(data) not in checksums:
            raise ValueError(f"{name}: installed notice digest mismatch: {notice}")
        verified += 1
    if not verified:
        raise ValueError(f"{name}: no applicable installed notice for {platform}")


def validate_installation(
    policy: dict[str, Any],
    wheels: list[Distribution],
    local: str,
    platform: str,
) -> None:
    entries = {
        name: entry
        for name, entry in policy["packages"].items()
        if entry.get("platform", platform) == platform
    }
    installed: dict[str, Distribution] = {}
    for wheel in wheels:
        name = re.sub(r"[-_.]+", "-", wheel.name.lower())
        if name == local:
            continue
        if name in installed:
            raise ValueError(f"duplicate installed distribution: {name}")
        installed[name] = wheel
    if installed.keys() != entries.keys():
        raise ValueError(
            f"installed distribution mismatch: missing {sorted(entries.keys() - installed.keys())}, "
            f"extra {sorted(installed.keys() - entries.keys())}"
        )
    for name, entry in entries.items():
        wheel = installed[name]
        if wheel.version != entry["version"]:
            raise ValueError(f"unexpected installed version for {name}")
        if wheel.metadata.get("License-Expression", "") != entry["metadata_spdx"]:
            raise ValueError(f"{name}: installed SPDX metadata differs from approval")
        validate_notice_files(name, wheel, entry["notices"], platform)


def validate_actions(policy: dict[str, Any], workflows: list[Path]) -> None:
    import yaml  # type: ignore[import-untyped]

    approved = policy["actions"]
    seen = set()
    for path in workflows:
        try:
            # Inspect nodes so duplicate keys cannot hide an earlier reference.
            pending = [yaml.compose(path.read_text(encoding="utf-8"), Loader=yaml.BaseLoader)]
        except yaml.YAMLError:
            raise ValueError(f"{path.name}: invalid workflow YAML") from None
        visited: set[int] = set()
        while pending:
            node = pending.pop()
            if id(node) in visited:
                continue
            visited.add(id(node))
            if isinstance(node, yaml.SequenceNode):
                pending.extend(node.value)
            if not isinstance(node, yaml.MappingNode):
                continue
            for key, value in node.value:
                pending.extend((key, value))
                if not isinstance(key, yaml.ScalarNode) or key.value != "uses":
                    continue
                reference = value.value if isinstance(value, yaml.ScalarNode) else ""
                action, _, revision = reference.partition("@")
                entry = approved.get(action)
                if (
                    not ACTION_SHA.fullmatch(revision)
                    or not entry
                    or revision != entry["revision"]
                    or entry["license"] != "MIT"
                ):
                    raise ValueError(f"{path.name}: unapproved workflow action or missing full SHA")
                notice = entry.get("notice")
                if not isinstance(notice, str) or not notice.strip():
                    raise ValueError(f"{path.name}: missing notice for workflow action {action}")
                seen.add(action)
    if approved.keys() != seen:
        raise ValueError("unused workflow action approvals")


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--installed", action="store_true")
    args = parser.parse_args()
    policy = load("docs/quality/dependencies.toml")
    if args.installed:
        from addon.build.context import tracked

        project = load(PROJECT)["project"]
        validate_runtime_provenance(
            project,
            load("docs/provenance/server.toml")["candidate"],
            policy["packages"],
            load("uv.lock")["package"],
        )
        for name, entry in policy["packages"].items():
            validate_terms(name, entry)
        prefix = f"{NOTICE_DIRECTORY}/"
        shipped = {name for name in tracked(ROOT) if name.startswith(prefix)}
        validate_bundled(policy["packages"], shipped)
        # Server is editable. Its own metadata is checked by the separate build gate.
        validate_installation(policy, list(distributions()), project["name"], sys.platform)
        workflow_dir = ROOT / ".github/workflows"
        validate_actions(
            policy, sorted([*workflow_dir.glob("*.yml"), *workflow_dir.glob("*.yaml")])
        )
    else:
        validate_lock(policy)
    print(f"Verified {len(policy['packages'])} locked wheel entries")


if __name__ == "__main__":
    try:
        main()
    except (OSError, KeyError, TypeError, ValueError) as error:
        sys.exit(f"Dependency allow-list: {error}")
