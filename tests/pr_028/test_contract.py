"""PR-028 acceptance. Mutate synthetic documents in memory or owned temporary copies."""

import json
import struct
from pathlib import Path
from typing import Any

import pytest

from tools.schema.__main__ import main
from tools.schema.bindings import declaration
from tools.schema.check import _vectors, check, pin
from tools.schema.media import header, validate_layout
from tools.schema.validator import Schema
from tools.schema.vectors import EXCEPTIONS, check_vector

ROOT = Path("contracts")


def read(name: str) -> dict[str, Any]:
    return dict(json.loads((ROOT / "schema" / name).read_bytes()))


def test_known_packet() -> None:
    packet = struct.pack(">BBHIII", 1, 0, 0, 2, 1, 480) + b"\xd8"
    assert packet == bytes.fromhex("010000000000000200000001000001e0d8")
    assert header(read("binary.json"), packet) == dict(
        kind=1, flags=0, reserved=0, stream=2, seq=1, sample=480
    )


@pytest.mark.parametrize("key", ["width", "offset", "maximum"])
def test_layout_drift(key: str) -> None:
    layout = read("binary.json")
    layout["fields"][3][key] += 1
    with pytest.raises(ValueError):
        validate_layout(layout)


def _schema_copy(tmp_path: Path) -> Path:
    # Keep the frozen input tree read-only even for the negative test.
    schema = tmp_path / "schema"
    schema.mkdir()
    for path in (ROOT / "schema").glob("*.json"):
        (schema / path.name).write_bytes(path.read_bytes())
    (tmp_path / "v1").symlink_to((ROOT / "v1").resolve(), target_is_directory=True)
    return schema


def test_relocked_layout(tmp_path: Path, capsys: pytest.CaptureFixture[str]) -> None:
    schema = _schema_copy(tmp_path)
    layout = read("binary.json")
    layout["directions"]["up"]["rate_hz"] = 24000
    (schema / "binary.json").write_text(json.dumps(layout))
    manifest = json.loads((ROOT / "v1/manifest.json").read_bytes())
    (schema / "lock.json").write_text(json.dumps(pin(tmp_path, manifest)))
    assert main(["check"], tmp_path) == 1
    assert "binary layout" in capsys.readouterr().err


def test_schema_gate(tmp_path: Path, capsys: pytest.CaptureFixture[str]) -> None:
    step = """gate 'schema and vectors' "$py" -m tools.schema check"""
    assert step in Path("tools/ci.sh").read_text().splitlines()
    assert main(["check"], ROOT) == 0
    report = capsys.readouterr().out
    for category in ("negotiation", "order", "state", "admission"):
        assert category in report
    schema = _schema_copy(tmp_path)
    path = schema / "control.schema.json"
    doc = read("control.schema.json")
    doc["$defs"]["hello"]["properties"]["v"]["const"] = 2
    path.write_text(json.dumps(doc))
    assert main(["check"], tmp_path) == 1
    assert "digest" in capsys.readouterr().err
    # Even a recomputed lock cannot turn a changed major into a valid v1 shape.
    manifest = json.loads((ROOT / "v1/manifest.json").read_bytes())
    (schema / "lock.json").write_text(json.dumps(pin(tmp_path, manifest)))
    assert main(["check"], tmp_path) == 1
    assert "control outcome" in capsys.readouterr().err


def test_vector_digest(tmp_path: Path) -> None:
    (tmp_path / "schema").symlink_to((ROOT / "schema").resolve(), target_is_directory=True)
    v1 = tmp_path / "v1"
    (v1 / "vectors").mkdir(parents=True)
    for path in (ROOT / "v1").rglob("*"):
        if path.is_file():
            (v1 / path.relative_to(ROOT / "v1")).symlink_to(path.resolve())
    # Check the per-file declarations independently of the aggregate digest.
    manifest_path = v1 / "manifest.json"
    original = manifest_path.read_bytes()
    manifest = json.loads(original)
    manifest["files"]["telemetry.json"] = "0" * 64
    manifest_path.unlink()
    manifest_path.write_text(json.dumps(manifest))
    with pytest.raises(ValueError, match="manifest"):
        check(tmp_path)
    manifest_path.write_bytes(original)
    path = v1 / "vectors" / "new.json"
    with path.open("x") as new_file:
        new_file.write("{}")
    with pytest.raises(ValueError, match="manifest"):
        check(tmp_path)
    path.unlink()
    vector = sorted((v1 / "vectors").glob("*.json"))[0]
    vector.unlink()
    vector.write_text("{}")
    with pytest.raises(ValueError, match="manifest"):
        check(tmp_path)


def test_vector_shape_and_state() -> None:
    schema = Schema(read("control.schema.json"))
    layout = read("binary.json")
    msg = dict(type="cancel", v=1, sid="s1", turn=2, reason="timeout")
    v: dict[str, Any] = dict(
        id="fixture",
        direction="D->S",
        preconditions={"session": "open"},
        rules=["IDS-1"],
        input=[dict(text=json.dumps(msg), **{"from": "D"})],
        expected=[dict(result="close", code="invalid_control", close=1002)],
    )
    assert check_vector(v, schema, layout)["state"] == 1
    v["rules"] = ["ENV-4"]
    with pytest.raises(ValueError):
        check_vector(v, schema, layout)
    v["input"][0]["text"] = json.dumps(msg | {"turn": 0})
    check_vector(v, schema, layout)
    for rule in ("IDS-1", "UNKNOWN-1"):
        v["rules"] = [rule]
        with pytest.raises(ValueError):
            check_vector(v, schema, layout)
    v["expected"] = [{"result": "accept"}]
    v["rules"] = ["IDS-1"]
    with pytest.raises(ValueError):
        check_vector(v, schema, layout)


def test_media_vector_drift() -> None:
    schema = Schema(read("control.schema.json"))
    layout = read("binary.json")
    media = dict(
        stream=1,
        seq=0,
        sample=0,
        end=320,
        samples=320,
        duration_ms=20,
        final=False,
        payload_bytes=1,
    )
    v: dict[str, Any] = dict(
        id="fixture",
        direction="D->S",
        rules=["MED-3"],
        preconditions={
            "session": "open",
            "negotiated": {
                "up": 20,
                "down": 20,
                "max_payload": 512,
                "caps": ["half_duplex", "playout", "cancel"],
            },
        },
        input=[{"from": "D", "hex": "0100000000000001000000000000000048"}],
        expected=[dict(result="accept", media=media)],
    )
    check_vector(v, schema, layout)
    for key in media:
        old = media[key]
        media[key] = 1 if key == "final" else old + 1
        with pytest.raises(ValueError):
            check_vector(v, schema, layout)
        media[key] = old
    profile = v["preconditions"]["negotiated"]
    for key, bad in [("max_payload", 511), ("down", 50), ("caps", ["playout"])]:
        v["preconditions"]["negotiated"] = profile | {key: bad}
        with pytest.raises(ValueError, match="profile"):
            check_vector(v, schema, layout)


@pytest.mark.parametrize("lang", ["cpp", "python"])
def test_binding_drift(lang: str, tmp_path: Path) -> None:
    doc, layout = read("control.schema.json"), read("binary.json")
    binding = declaration(lang, doc, layout, read("lock.json")["digest"])
    path = tmp_path / "export.json"
    args = ["bindings", "--lang", lang, str(path)]
    path.write_text(json.dumps(binding))
    assert main(args, ROOT) == 0
    binding["controls"]["D"]["hello"]["required"].remove("build")
    path.write_text(json.dumps(binding))
    assert main(args, ROOT) == 1
    binding["controls"]["D"]["hello"]["required"].append("build")
    binding["controls"]["D"]["hello"]["required"].sort()
    binding["binary"]["fields"][0]["offset"] = False
    path.write_text(json.dumps(binding))
    assert main(args, ROOT) == 1


@pytest.mark.parametrize("lang", ["cpp", "python"])
def test_emit(lang: str, capsys: pytest.CaptureFixture[str]) -> None:
    args = ["emit", "--lang", lang]
    assert main(args, ROOT) == 0
    first = capsys.readouterr().out
    assert main(args, ROOT) == 0
    assert capsys.readouterr().out == first
    assert read("lock.json")["digest"] in first
    if lang == "python":
        for item in ("STREAM_OFFSET = 4", "HEADER_BYTES = 16", "DOWN_SAMPLES_60 = 1440"):
            assert item in first
        compile(first, "<constants>", "exec")
    else:
        # No compiler in the locked Python tools. Avoid platform macros such as BYTE_ORDER.
        names = [line.split()[3] for line in first.splitlines() if line.startswith("inline ")]
        assert all(name.startswith("k") and name[1].isupper() for name in names)
        for item in ('kByteOrder = "big"', "kStreamOffset = 4", "kDownSamples60 = 1440"):
            assert f"inline constexpr auto {item};" in first


def test_revision_pin() -> None:
    manifest = json.loads((ROOT / "v1/manifest.json").read_bytes())
    lock = read("lock.json")
    assert pin(ROOT, manifest) == lock
    for key in ("vector_revision", "contract_revision", "digest"):
        assert pin(ROOT, manifest | {key: "changed"})["digest"] != lock["digest"]


def test_telemetry_declarations() -> None:
    registry = json.loads((ROOT / "v1/telemetry.json").read_bytes())
    defs = read("control.schema.json")["$defs"]
    for group in ("marks", "counters"):
        bounds = {
            k: registry["types"][kind] for kind, keys in registry[group].items() for k in keys
        }
        if group == "counters":
            bounds.update({k: [1, len(names)] for k, names in registry["codes"].items()})
        declared = defs[group]
        assert declared["additionalProperties"] is False
        assert declared["properties"].keys() == bounds.keys()
        for key, rule in declared["properties"].items():
            if "$ref" in rule:
                rule = defs[rule["$ref"].split("/")[-1]]
            assert rule == dict(type="integer", minimum=bounds[key][0], maximum=bounds[key][1])


def test_mislabelled_denial() -> None:
    # The header is valid. Stereo is MED-3 even though MED-1 has the same close code.
    vector = dict(
        id="fixture",
        direction="D->S",
        rules=["MED-1"],
        preconditions={
            "negotiated": dict(
                up=20, down=20, max_payload=512, caps=["half_duplex", "cancel", "playout"]
            )
        },
        input=[{"from": "D", "hex": "010000000000000100000000000000004c"}],
        expected=[dict(result="close", code="invalid_media", close=1002)],
    )
    schema = Schema(read("control.schema.json"))
    with pytest.raises(ValueError, match="binary outcome"):
        check_vector(vector, schema, read("binary.json"))
    vector["rules"] = ["MED-3"]
    assert check_vector(vector, schema, read("binary.json"))["shape"] == 1


def test_duplicate_vector(tmp_path: Path) -> None:
    doc = {"kind": "admission", "vectors": [{"id": "fixture"}, {"id": "fixture"}]}
    path = tmp_path / "synthetic.json"
    path.write_text(json.dumps(doc))
    with pytest.raises(ValueError, match="duplicate vector"):
        _vectors([path], Schema(read("control.schema.json")), read("binary.json"))


def test_stale_exception(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setitem(EXCEPTIONS, "absent-fixture", "shape")
    with pytest.raises(ValueError, match="stale exception"):
        check(ROOT)


def test_reply_shape() -> None:
    msg = dict(type="cancel", v=1, sid="s1", turn=1, reason="timeout")
    vector = dict(
        id="fixture",
        direction="D->S",
        preconditions={"session": "open"},
        rules=["FEN-3"],
        input=[{"from": "D", "text": json.dumps(msg)}],
        expected=[dict(result="accept", replies=[{"type": "cancelled"}])],
    )
    with pytest.raises(ValueError, match="reply shape"):
        check_vector(vector, Schema(read("control.schema.json")), read("binary.json"))


def test_distinct_resume_jobs() -> None:
    jobs = [dict(id="j", revision=1), dict(id="j", revision=2)]
    hello = dict(
        type="hello",
        v=1,
        minor=0,
        board="sim",
        build="x",
        up=[20],
        down=[20],
        max_payload=512,
        caps=["half_duplex", "cancel", "playout", "resume"],
        resume=dict(sid="s1", turn=0, jobs=jobs),
    )
    vector = dict(
        id="fixture",
        direction="D->S",
        preconditions={"session": "negotiating"},
        rules=["ENV-4"],
        input=[{"from": "D", "text": json.dumps(hello)}],
        expected=[dict(result="close", code="invalid_control", close=1002)],
    )
    schema = Schema(read("control.schema.json"))
    assert schema.matches(hello, "D")  # JSON uniqueItems compares whole objects.
    assert check_vector(vector, schema, read("binary.json"))["shape"] == 1


def _unblock(message: dict[str, Any], direction: str = "D->S") -> dict[str, Any]:
    # The receiver under test becomes the sender when its writer unblocks.
    profile = dict(up=40, down=20, max_payload=512, caps=["half_duplex", "cancel", "playout"])
    return dict(
        id="fixture",
        direction=direction,
        rules=["MED-3"],
        preconditions={"session": "open", "negotiated": profile},
        input=[{"event": "unblock"}],
        expected=[dict(result="committed", messages=[message])],
    )


def test_unblocked_media() -> None:
    schema = Schema(read("control.schema.json"))
    layout = read("binary.json")
    down = dict(type="media", stream=2, seq=0, sample=0, final=False, payload="d8" + "00" * 511)
    up = dict(type="media", stream=1, seq=0, sample=0, final=True, payload="50")
    for direction, message in (("D->S", down), ("S->D", up)):
        assert check_vector(_unblock(message, direction), schema, layout)["event"] == 1
        assert not schema.matches(dict(message, v=1, sid="x"))
    blocked = _unblock(down)
    blocked["input"] = [{"event": "block"}]
    with pytest.raises(ValueError, match="committed media event"):
        check_vector(blocked, schema, layout)
    reply = _unblock(down)
    reply["expected"] = [dict(result="committed", replies=[down])]
    with pytest.raises(ValueError, match="reply shape"):
        check_vector(reply, schema, layout)


@pytest.mark.parametrize(
    "field,value",
    [
        ("extra", 1),
        ("sample", None),
        ("stream", 1),
        ("stream", 2.0),
        ("seq", False),
        ("seq", 2**32 - 1),
        ("sample", -1),
        ("sample", 2**32 - 1),
        ("final", 0),
        ("payload", 48),
        ("payload", ""),
        ("payload", "50"),
        ("payload", "d8" + "00" * 512),
        ("payload", "zz"),
    ],
    ids=[
        "extra",
        "missing",
        "parity",
        "float",
        "boolean",
        "sequence",
        "negative",
        "end",
        "final",
        "payload-type",
        "empty",
        "duration",
        "cap",
        "hex",
    ],
)
def test_invalid_unblocked_media(field: str, value: object) -> None:
    message: dict[str, Any] = dict(
        type="media", stream=2, seq=0, sample=0, final=False, payload="d8"
    )
    if value is None:
        del message[field]
    else:
        message[field] = value
    with pytest.raises(ValueError, match="committed media|binary outcome|binary overflow"):
        check_vector(_unblock(message), Schema(read("control.schema.json")), read("binary.json"))
