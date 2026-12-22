import re
import sys
from typing import Any

import pytest
from packaging.licenses import canonicalize_license_expression

from tools.gates import dependencies

LEDGER = "docs/provenance/server.toml"
DISPOSITIONS = {"port", "rewrite", "use", "replace", "hold", "drop"}
REQUIRED_CANDIDATES = set(
    """
    endpoint-rules asr-phrase-rules phrase-learning tts-segmentation tts-robot-effects
    tts-ssml story-policy dialogue-exit-rules home-control-formatting departures-formatting
    speaker-decisions speaker-enrollment-decisions legacy-runtime legacy-timing legacy-asr-adapter
    legacy-gateway-adapter legacy-storage legacy-admin-service endpoint-tests asr-stream-tests
    phrase-learning-tests tts-tests story-tests turn-timing-tests home-control-tests departures-tests
    speaker-tests redaction-tests demo-admission demo-session demo-tests azure-speech-sdk aiohttp
    websockets opuslib-next libopus onnxruntime numpy sqlite silero-vad-weights speaker-backend
    speaker-embedding-weights speaker-training-provenance azure-asr-service-terms
    gateway-llm-service-terms azure-tts-service-terms robot-prompt demo-prompt audio-media fonts
    admin-ui-assets transit-service-terms vision-service-terms bag-cloud-service-terms
    paid-generation-service-terms onnxruntime-eigen numpy-libgfortran
    """.split()
)
# A held wheel must stay visible to the runtime gate under its distribution name.
WHEEL_CANDIDATES = {
    "azure-speech-sdk": "azure-cognitiveservices-speech",
    "aiohttp": "aiohttp",
    "websockets": "websockets",
    "opuslib-next": "opuslib-next",
    "onnxruntime": "onnxruntime",
    "numpy": "numpy",
    "speaker-backend": "sherpa-onnx",
}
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
        assert entry["approval"] in {"policy", "approved", "pending-owner"}, "approval"
        assert isinstance(entry.get("verified"), bool), "verified"
        if entry["approval"] == "pending-owner":
            assert entry["disposition"] == "hold", "use before the owner decision"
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
        if entry["approval"] == "policy":
            assert entry["license_kind"] == "spdx", "policy license kind"
            terms = canonicalize_license_expression(entry["license"])
            assert dependencies.is_permissive_license(terms), "policy license"
    validate_inventory(ledger["candidate"], seen)


def validate_inventory(candidates: list[dict[str, Any]], seen: set[str]) -> None:
    missing = REQUIRED_CANDIDATES - seen
    assert not missing, f"missing required candidates: {', '.join(sorted(missing))}"
    wheels = {
        entry["id"]: entry.get("distribution")
        for entry in candidates
        if entry.get("distribution") != "" or entry["id"] in WHEEL_CANDIDATES
    }
    assert wheels == WHEEL_CANDIDATES, "wheel candidates and distribution names differ"
    task_cards = (dependencies.ROOT / "docs/TASKS.md").read_text(encoding="utf-8")
    active = set(re.findall(r"^### ((?:SV|PR)-\d{3}) · ", task_cards, re.MULTILINE))
    for entry in candidates:
        for task in entry["consumers"]:
            assert task in active, f"{entry['id']}: unknown consumer {task}"


def test_ledger_contract() -> None:
    validate_ledger(dependencies.load(LEDGER))


def test_ledger_rejects_deleted_candidate() -> None:
    ledger = dependencies.load(LEDGER)
    ledger["candidate"] = ledger["candidate"][:1]
    with pytest.raises(AssertionError, match="missing required candidates"):
        validate_ledger(ledger)


def test_ledger_rejects_unknown_consumer() -> None:
    ledger = dependencies.load(LEDGER)
    ledger["candidate"][0]["consumers"] = ["SV-999"]
    with pytest.raises(AssertionError, match="unknown consumer SV-999"):
        validate_ledger(ledger)


@pytest.mark.parametrize(
    ("name", "consumer"),
    [
        ("transit-service-terms", "SV-035"),
        ("vision-service-terms", "SV-036"),
        ("bag-cloud-service-terms", "SV-037"),
        ("paid-generation-service-terms", "SV-038"),
    ],
)
def test_peripheral_service_has_provenance(name: str, consumer: str) -> None:
    candidates = {entry["id"]: entry for entry in dependencies.load(LEDGER)["candidate"]}
    assert name in candidates
    assert consumer in candidates[name]["consumers"]


@pytest.mark.parametrize("name", ["azure-speech-sdk", "aiohttp", "websockets", "opuslib-next"])
def test_arm64_verification_follows_sv004_runtime(name: str) -> None:
    candidates = {entry["id"]: entry for entry in dependencies.load(LEDGER)["candidate"]}
    step = candidates[name]["verification_step"]
    assert "interpreter and ABI selected by SV-004" in step
    assert not re.search(r"CPython \d+\.\d+", step)


@pytest.mark.parametrize("change", [None, "numpi"])
def test_wheel_candidate_requires_its_distribution_name(change: str | None) -> None:
    ledger = dependencies.load(LEDGER)
    entry = next(entry for entry in ledger["candidate"] if entry["id"] == "numpy")
    entry["distribution"] = change
    if change is None:
        del entry["distribution"]
    with pytest.raises(AssertionError, match="wheel candidates"):
        validate_ledger(ledger)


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
        "approval": "policy",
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
        ({"disposition": "use", "approval": "pending-owner"}, "before the owner decision"),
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
        dependencies.load("uv.lock")["package"],
    )


def runtime_record(name: str, policy: dict[str, Any]) -> dict[str, Any]:
    wheel = policy["packages"][name]
    return {
        "distribution": name,
        "revision": wheel["version"],
        "disposition": "use",
        "verified": True,
        "approval": "approved",
        "license": wheel["license"],
    }


def set_package_inputs(
    monkeypatch: pytest.MonkeyPatch,
    project: dict[str, Any],
    policy: dict[str, Any],
    records: list[dict[str, Any]],
    lock: dict[str, Any],
) -> None:
    # The synthetic records cover the declarations of the test, not the real speech extra.
    project["project"].get("optional-dependencies", {}).pop("speech", None)
    inputs = {
        dependencies.PROJECT: project,
        LEDGER: {"candidate": records},
        "docs/quality/dependencies.toml": policy,
        "uv.lock": lock,
    }
    monkeypatch.setattr(dependencies, "load", inputs.__getitem__)
    monkeypatch.setattr(
        "addon.build.context.tracked", lambda _root: ["docs/provenance/notices/utf8_range.txt"]
    )
    monkeypatch.setattr(sys, "argv", ["dependencies.py", "--installed"])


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
        ("conflicting-license", [{"license": "MIT"}]),
        ("canonical-license", [{"license": "apache-2.0   or  bsd-2-clause"}]),
        ("policy-approved", [{"approval": "policy"}]),
        ("policy-unverified", [{"approval": "policy", "verified": False}]),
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
        project["project"]["dependencies"] = []
        project["project"]["optional-dependencies"] = {"fixture": [requirement]}
    else:
        project["project"]["dependencies"] = [requirement]
    approved = runtime_record("packaging", policy)
    set_package_inputs(
        monkeypatch,
        project,
        policy,
        [approved | patch for patch in record],
        dependencies.load("uv.lock"),
    )
    if outcome in {"approved", "optional-approved", "canonical-license", "policy-approved"}:
        dependencies.main()
    else:
        with pytest.raises(ValueError, match="runtime provenance for packaging"):
            dependencies.main()


@pytest.mark.parametrize("held", [None, "pluggy", "colorama"])
def test_package_gate_checks_locked_transitives(
    monkeypatch: pytest.MonkeyPatch, held: str | None
) -> None:
    project = dependencies.load(dependencies.PROJECT)
    project["project"]["dependencies"] = ["pytest==9.0.2"]
    policy = dependencies.load("docs/quality/dependencies.toml")
    records = [runtime_record("pytest", policy)]
    if held:
        records.append(
            runtime_record(held, policy)
            | {"disposition": "hold", "verified": False, "license": "NOASSERTION"}
        )
    set_package_inputs(monkeypatch, project, policy, records, dependencies.load("uv.lock"))
    if held:
        with pytest.raises(ValueError, match=f"runtime provenance for {held}"):
            dependencies.main()
    else:
        dependencies.main()


@pytest.mark.parametrize("field", [{}, {"distributon": "attrs"}, {"distribution": ""}])
def test_hold_without_its_distribution_is_rejected(field: dict[str, str]) -> None:
    # attrs is a permissive transitive wheel, so an invisible hold would let it pass.
    hold = {"id": "attrs", "disposition": "hold", "verified": False} | field
    with pytest.raises(ValueError, match="runtime provenance for attrs: missing distribution"):
        dependencies.validate_runtime_provenance(
            dependencies.load(dependencies.PROJECT)["project"],
            [*dependencies.load(LEDGER)["candidate"], hold],
            dependencies.load("docs/quality/dependencies.toml")["packages"],
            dependencies.load("uv.lock")["package"],
        )


@pytest.mark.parametrize("direct", [True, False])
def test_nonpermissive_wheel_terms_require_owner_approval(
    monkeypatch: pytest.MonkeyPatch, direct: bool
) -> None:
    project = dependencies.load(dependencies.PROJECT)
    project["project"]["dependencies"] = ["pluggy" if direct else "pytest"]
    policy = dependencies.load("docs/quality/dependencies.toml")
    policy["packages"]["pluggy"]["license"] = "MIT OR MPL-2.0"
    records = [runtime_record("pluggy" if direct else "pytest", policy)]
    if direct:
        records[0]["approval"] = "policy"
    set_package_inputs(monkeypatch, project, policy, records, dependencies.load("uv.lock"))
    with pytest.raises(ValueError, match="runtime provenance for pluggy"):
        dependencies.main()


@pytest.mark.parametrize("requested", [False, True])
def test_package_gate_checks_activated_transitive_extras(
    monkeypatch: pytest.MonkeyPatch, requested: bool
) -> None:
    project = dependencies.load(dependencies.PROJECT)
    project["project"]["dependencies"] = ["pytest", "packaging"]
    policy = dependencies.load("docs/quality/dependencies.toml")
    lock = dependencies.load("uv.lock")
    pytest_wheel = next(wheel for wheel in lock["package"] if wheel["name"] == "pytest")
    packaging_wheel = next(wheel for wheel in lock["package"] if wheel["name"] == "packaging")
    edge: dict[str, Any] = {"name": "packaging"}
    if requested:
        edge["extra"] = ["fixture"]
    pytest_wheel["dependencies"] = [edge]
    packaging_wheel["optional-dependencies"] = {"fixture": [{"name": "pluggy"}]}
    records = [runtime_record(name, policy) for name in ("packaging", "pytest")]
    records.append(runtime_record("pluggy", policy) | {"disposition": "hold"})
    set_package_inputs(monkeypatch, project, policy, records, lock)
    if requested:
        with pytest.raises(ValueError, match="runtime provenance for pluggy"):
            dependencies.main()
    else:
        dependencies.main()
