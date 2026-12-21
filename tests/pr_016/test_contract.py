"""Cross-check the shared cases independently of the schema check command."""

import json
from pathlib import Path
from shutil import copytree

import pytest

from contracts.services.check import ServiceSchemas, expand, pin, read
from tests.pr_016.http import decide
from tests.pr_016.models import Job, Key, Ledger, Result, Scope, Update
from tests.pr_016.release import Release, compatible, verified
from tools.schema.__main__ import main
from tools.schema.validator import Object, canonical

ROOT = Path("contracts")
BASE = ROOT / "services"
VECTORS = BASE / "vectors"
HTTP = read(VECTORS / "http.json")
ROUTES = read(BASE / "routes.json")
SHAPES = read(VECTORS / "shapes.json")["cases"]


def test_service_pin(tmp_path: Path, capsys: pytest.CaptureFixture[str]) -> None:
    for folder in ("schema", "v1"):
        (tmp_path / folder).symlink_to((ROOT / folder).resolve(), target_is_directory=True)
    root = copytree(BASE, tmp_path / "services", ignore=lambda d, names: {"__pycache__"})
    assert main(["check"], tmp_path) == 0
    file = root / "vectors/shapes.json"
    cases = read(file)
    cases["cases"][0]["value"]["ttl_ms"] = 0
    file.write_text(json.dumps(cases))
    assert main(["check"], tmp_path) == 1
    assert "service digest" in capsys.readouterr().err
    voice = read(ROOT / "schema/lock.json")["digest"]
    (root / "lock.json").write_text(json.dumps(pin(root, voice)))
    assert main(["check"], tmp_path) == 1
    assert "service shape" in capsys.readouterr().err


def test_schema_metadata() -> None:
    schemas = ServiceSchemas(BASE, read(ROOT / "schema/control.schema.json"))
    for name, metadata in schemas.catalog.items():
        assert metadata["sender"] and metadata["response"]
        assert metadata["bound_bytes"] > 0 and metadata["timeout_ms"] > 0
        if name not in ("effect_step", "job_step", "http"):
            assert {c["valid"] for c in SHAPES if c["schema"] == name} == {True, False}
    for case in SHAPES:
        assert schemas.matches(case["schema"], case["sender"], case["value"]) is case["valid"], (
            case["id"]
        )
    for sender in ("D", "S"):
        assert not schemas.matches("call", sender, {"type": "job"})
    assert not schemas.matches("http", "D", {})
    assert not schemas.matches("effect_step", "harness", dict(action="unknown", expect="reserved"))
    assert not schemas.matches("job_step", "harness", dict(action="job", expect="dispatch"))
    assert not schemas.matches("effect_step", "harness", dict(action="call", expect="reserved"))
    assert not schemas.matches("job_step", "harness", dict(action="job", expect="stored"))


def test_manifest() -> None:
    manifest = next(c["value"] for c in SHAPES if c["schema"] == "manifest" and c["valid"])
    assert compatible(manifest)
    for field in ("board", "layout", "image_format", "bootloader", "app", "pack", "store"):
        assert not compatible(manifest | {field: "other"})
    assert verified(manifest, b"abc")
    assert not verified(manifest, b"abd")
    assert not verified(manifest | {"size": 4}, b"abc")
    assert not verified(manifest | {"pack": "other"}, b"abc")
    downloading = Release().step("offer").step("download")
    assert downloading.verify(manifest, b"abc").phase == "verified"
    assert downloading.verify(manifest, b"ab") == downloading


@pytest.mark.parametrize("case", HTTP["cases"], ids=lambda c: c["id"])
def test_https(case: Object) -> None:
    request = expand(HTTP, case)
    outcome = decide(ROUTES, request, now=50)
    assert outcome == case["expect"]
    if isinstance(outcome, int) and outcome < 400:
        assert str(outcome) in ROUTES[case["base"]]["response"]


def test_route_coverage() -> None:
    statuses = {case["expect"] for case in HTTP["cases"]}
    assert {
        200,
        202,
        204,
        400,
        401,
        403,
        404,
        409,
        413,
        415,
        426,
        429,
        503,
        "timeout",
        "reject",
    } <= statuses
    for name, route in ROUTES.items():
        assert route["timeout_ms"] > 0 and route["response"] and route["content_type"]
        profiles = {c["id"] for c in HTTP["cases"] if c["base"] == name}
        assert {
            f"{name}-{p}"
            for p in ("robot", "sim", "demo", "method", "timeout", "limit", "range", "type")
        } <= profiles


def test_grant_consumption() -> None:
    request = expand(HTTP, next(c for c in HTTP["cases"] if c["id"] == "vision-robot"))
    assert decide(ROUTES, request, now=99) == 200
    assert decide(ROUTES, request, now=99) == 403
    assert decide(ROUTES, HTTP["requests"]["vision"], now=100) == 403


def test_effect_vectors() -> None:
    for case in read(VECTORS / "effects.json")["cases"]:
        key = Key(Scope(**case["owner"]), "a")
        ledger = Ledger()
        now = 0
        for step in case["steps"]:
            msg = step.get("message", {})
            match step["action"]:
                case "call":
                    assert msg["id"] == key.id
                    result = ledger.call(Scope(**step["actor"]), key, msg, now)
                    outcome = result.status
                    if outcome == "accepted":
                        assert result.data == canonical({"job_id": "j"})
                case "claim":
                    outcome = "dispatch" if ledger.claim(key, now) else "blocked"
                case "finish":
                    assert msg["id"] == key.id
                    ledger.finish(key, Result(msg["status"], canonical(msg["data"])))
                    outcome = msg["status"]
                case "restart":
                    ledger = ledger.restart()
                    outcome = "restarted"
                case "expire":
                    now = 10
                    ledger.expire(now)
                    outcome = "interrupted"
                case "cancel":
                    ledger.interrupt(key)
                    outcome = "interrupted"
                case _:
                    pytest.fail("unknown event")
            assert outcome == step["expect"], case["id"]


def test_job_vectors() -> None:
    for case in read(VECTORS / "jobs.json")["cases"]:
        job = Job(Key(Scope(**case["owner"]), "j"))
        for step in case["steps"]:
            if step["action"] == "restart":
                job = job.restart()
                outcome = "restarted"
            else:
                msg = step["message"]
                actor = Scope(**step["actor"])
                if step["action"] == "job":
                    update = Update(
                        msg["revision"], msg["state"], msg["progress"], msg.get("reason")
                    )
                    outcome = job.receive(actor, msg["id"], step["sender"], update)
                else:
                    outcome = job.ack(actor, msg["id"], step["sender"], msg["revision"])
            assert outcome == step["expect"], case["id"]
