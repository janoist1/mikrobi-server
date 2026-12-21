import sys
from typing import Any

import pytest
from packaging.licenses import canonicalize_license_expression

from tools.gates import dependencies

LEDGER = "docs/provenance/server.toml"
DISPOSITIONS = {"port", "rewrite", "use", "replace", "hold", "drop"}
TEXT_FIELDS = (
    "id",
    "source",
    "revision",
    "owner",
    "license",
    "permitted_use",
    "notice_duty",
    "approval",
)


def validate_ledger(ledger: dict[str, Any]) -> None:
    assert ledger["schema_version"] == 1
    assert isinstance(ledger["candidate"], list) and ledger["candidate"]
    seen: set[str] = set()
    for entry in ledger["candidate"]:
        for field in TEXT_FIELDS:
            assert isinstance(entry.get(field), str) and entry[field].strip(), field
        assert entry["id"] not in seen, "duplicate candidate ID"
        seen.add(entry["id"])
        for field in ("consumers", "evidence"):
            values = entry.get(field)
            assert isinstance(values, list) and values, field
            assert all(isinstance(value, str) and value.strip() for value in values), field
        assert entry.get("disposition") in DISPOSITIONS, "disposition"
        assert entry["approval"] in {"approved", "pending-owner", "not-required"}, "approval"
        assert isinstance(entry.get("verified"), bool), "verified"
        if entry["disposition"] in {"hold", "replace"}:
            assert entry.get("replacement", "").strip(), "replacement"
        if not entry["verified"]:
            assert entry.get("verification_step", "").strip(), "verification step"
            assert entry["disposition"] in {"hold", "use"}, "unverified disposition"
        if entry.get("license_kind") == "unresolved":
            assert entry["license"] == "NOASSERTION" and not entry["verified"]
        elif entry.get("license_kind") != "terms":
            assert entry.get("license_kind") == "spdx", "license kind"
            canonicalize_license_expression(entry["license"])


def test_ledger_contract() -> None:
    validate_ledger(dependencies.load(LEDGER))


@pytest.fixture
def candidate() -> dict[str, Any]:
    return {
        "id": "fixture",
        "source": "fixture.py",
        "revision": "1.0.0",
        "owner": "Fixture authors",
        "license": "MIT",
        "license_kind": "spdx",
        "permitted_use": "Synthetic test data",
        "notice_duty": "Keep the MIT notice",
        "approval": "not-required",
        "consumers": ["SV-003"],
        "evidence": ["fixture.py:1"],
        "disposition": "port",
        "verified": True,
    }


@pytest.mark.parametrize(
    ("change", "message"),
    [
        ({"source": ""}, "source"),
        ({"disposition": "ignore"}, "disposition"),
        ({"disposition": "replace"}, "replacement"),
        ({"disposition": "hold"}, "replacement"),
        ({"license": "MIT OR"}, "license expression"),
        ({"verified": False}, "verification step"),
    ],
)
def test_ledger_contract_rejects_bad_candidate(
    candidate: dict[str, Any], change: dict[str, Any], message: str
) -> None:
    ledger = {"schema_version": 1, "candidate": [candidate | change]}
    with pytest.raises((AssertionError, ValueError), match=message):
        validate_ledger(ledger)


def test_ledger_contract_rejects_duplicate_id(candidate: dict[str, Any]) -> None:
    ledger = {"schema_version": 1, "candidate": [candidate, candidate.copy()]}
    with pytest.raises(AssertionError, match="duplicate candidate ID"):
        validate_ledger(ledger)


def test_project_runtime_dependencies_have_verified_use() -> None:
    dependencies.validate_runtime_provenance(
        dependencies.load(dependencies.PROJECT)["project"],
        dependencies.load(LEDGER)["candidate"],
        dependencies.load("docs/quality/dependencies.toml")["packages"],
    )


@pytest.mark.parametrize(
    ("outcome", "record"),
    [
        ("unlisted", []),
        ("held", [{"disposition": "hold"}]),
        ("pending", [{"approval": "pending-owner"}]),
        ("unverified", [{"verified": False}]),
        ("unresolved-license", [{"license": "NOASSERTION"}]),
        ("wrong-version", [{"revision": "0.0.0"}]),
        ("duplicate", [{}, {"distribution": "Packaging"}]),
        ("approved", [{}]),
        ("optional-approved", [{}]),
        ("optional-unlisted", []),
    ],
)
def test_package_gate_requires_verified_runtime_use(
    monkeypatch: pytest.MonkeyPatch, outcome: str, record: list[dict[str, Any]]
) -> None:
    # Use an already locked development wheel as a synthetic runtime declaration.
    project = dependencies.load(dependencies.PROJECT)
    policy = dependencies.load("docs/quality/dependencies.toml")
    requirement = "Packaging>=26; python_version >= '3.12'"
    if outcome.startswith("optional-"):
        project["project"]["optional-dependencies"] = {"fixture": [requirement]}
    else:
        project["project"]["dependencies"] = [requirement]
    approved = {
        "distribution": "packaging",
        "revision": policy["packages"]["packaging"]["version"],
        "disposition": "use",
        "verified": True,
        "approval": "approved",
        "license": policy["packages"]["packaging"]["license"],
    }
    inputs = {
        dependencies.PROJECT: project,
        LEDGER: {"candidate": [approved | patch for patch in record]},
        "docs/quality/dependencies.toml": policy,
    }
    monkeypatch.setattr(dependencies, "load", inputs.__getitem__)
    monkeypatch.setattr(sys, "argv", ["dependencies.py", "--installed"])
    if outcome in {"approved", "optional-approved"}:
        dependencies.main()
    else:
        with pytest.raises(ValueError, match="runtime provenance for packaging"):
            dependencies.main()
