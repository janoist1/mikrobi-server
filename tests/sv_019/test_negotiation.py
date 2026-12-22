"""Check the first device message of each negotiation against frozen outcomes."""

import json
from pathlib import Path
from typing import Any

import pytest
from hypothesis import given
from hypothesis import strategies as st

from mikrobi.adapters.v1.control import ControlError
from mikrobi.adapters.v1.hello.negotiation import (
    SCHEMA_DIGEST,
    VECTOR_DIGEST,
    Resume,
    Server,
    negotiate,
)
from mikrobi.identity.principals import DemoPrincipal, RobotPrincipal, Scope, SimPrincipal
from tools.schema.validator import Schema

ROOT = Path("contracts")
SCHEMA = Schema(json.loads((ROOT / "schema/control.schema.json").read_bytes()))
CASES = json.loads((ROOT / "v1/vectors/hello.json").read_bytes())["vectors"]
BASE = json.loads(CASES[0]["input"][0]["text"])
SCOPE = Scope("a", "b", "c", 1)
ROBOT = RobotPrincipal(SCOPE, frozenset({"tools", "resume", "overlap", "unknown"}))


def test_pins() -> None:
    assert SCHEMA_DIGEST == json.loads((ROOT / "schema/lock.json").read_bytes())["digest"]
    assert VECTOR_DIGEST == json.loads((ROOT / "v1/manifest.json").read_bytes())["digest"]


@pytest.mark.parametrize(
    "case",
    [
        v
        for v in CASES
        if v["direction"] == "D->S" and v["preconditions"]["session"] == "negotiating"
    ],
    ids=lambda v: v["id"],
)
def test_hello_vectors(case: dict[str, Any]) -> None:
    pre, step, expected = case["preconditions"], case["input"][0], case["expected"][0]
    params = pre["server"]
    scope = Scope(**pre["scope"], epoch=0) if "scope" in pre else SCOPE
    server = Server(
        frozenset(params["caps"]),
        params["minor"],
        frozenset(params["durations"]),
        params["max_payload"],
    )
    principals: dict[str, RobotPrincipal | SimPrincipal | DemoPrincipal] = {
        "t25s": RobotPrincipal(scope, server.caps),
        "sim": SimPrincipal(scope, server.caps),
        "web": DemoPrincipal(),
    }
    principal = principals[params["board"]]
    restored: list[int] = []

    def lookup(bound: Scope, offer: Resume) -> bool:
        # Stand in for the SV-022 record owner without consuming any state.
        record = pre.get("records", {}).get(offer.sid)
        if not record or bound != Scope(**record["scope"], epoch=0):
            return False
        if record["age_ms"] > 60000 or offer.turn > record["last_retired_turn"]:
            return False
        restored.extend(range(1, offer.turn + 1))
        return True

    names = iter(("s1", "s2"))
    frame = step["text"] if "text" in step else bytes.fromhex(step["hex"])
    if expected["result"] == "close":
        with pytest.raises(ControlError) as caught:
            negotiate(principal, frame, server, names.__next__, lambda: 7, lookup)
        assert (caught.value.code, caught.value.close) == (expected["code"], expected["close"])
        assert not restored
        return
    selected = negotiate(principal, frame, server, names.__next__, lambda: 7, lookup)
    ack = json.loads(selected.wire())
    sid = "s2" if json.loads(frame).get("resume", {}).get("sid") == "s1" else "s1"
    assert ack == dict(expected["selected"], type="hello_ack", v=1, sid=sid, utc_ms=7)
    assert SCHEMA.matches(ack, "S")
    assert restored == expected["restored_turns"]


@pytest.mark.parametrize(
    "change",
    [
        {"build": "z" * 65},
        {"build": "ok\n"},
        {"build": "é"},
        {"build": ""},
        {"v": True},
        {"minor": -1},
        {"minor": 2**32},
        {"minor": False},
        {"resume": None},
        {"resume": {"sid": "s", "turn": 0}},
        {"resume": []},
        {"resume": {"sid": "s", "turn": 0, "jobs": [None]}},
        {"resume": {"sid": "s", "turn": True, "jobs": []}},
        {"resume": {"sid": "s", "turn": 0, "jobs": [{"id": "a", "revision": 2**32}]}},
        {"up": None},
        {"down": [20, {}]},
        {"caps": "cancel"},
        {"caps": [[]]},
        {"max_payload": 512.0},
        {"max_payload": -1},
        {"max_payload": 2**32},
        {"type": []},
        {"board": None},
    ],
)
def test_malformed_offer(change: dict[str, object]) -> None:
    with pytest.raises(ControlError) as caught:
        negotiate(ROBOT, json.dumps(BASE | change), Server(), lambda: "s", lambda: 0)
    assert (caught.value.code, caught.value.close) == ("invalid_control", 1002)


@pytest.mark.parametrize("name", list(BASE))
def test_required(name: str) -> None:
    offer = BASE.copy()
    del offer[name]
    with pytest.raises(ControlError) as caught:
        negotiate(ROBOT, json.dumps(offer), Server(), lambda: "s", lambda: 0)
    assert caught.value.code == "invalid_control"


def test_feature_intersection() -> None:
    extras = ["tools", "unknown", "overlap", "vision", "resume"]
    offer = json.dumps(BASE | {"caps": extras + BASE["caps"], "sid": "ignored", "turn": -1})
    server = Server(frozenset(BASE["caps"] + extras[:-1]))
    selected = negotiate(ROBOT, offer, server, lambda: "s", lambda: 0)
    assert selected.caps == ("tools", *BASE["caps"])
    with pytest.raises(ControlError) as caught:
        negotiate(ROBOT, offer, Server(frozenset({"tools"})), lambda: "s", lambda: 0)
    assert caught.value.code == "unsupported_profile"


def test_demo_denied_even_with_server_support() -> None:
    caps = BASE["caps"] + ["tools", "resume"]
    msg = json.dumps(
        BASE | {"board": "web", "caps": caps, "resume": {"sid": "s", "turn": 0, "jobs": []}}
    )
    ack = negotiate(DemoPrincipal(), msg, Server(frozenset(caps)), lambda: "a", lambda: 8)
    assert ack.caps == tuple(BASE["caps"]) and ack.resume_state == "fresh"


def test_resume_handoff() -> None:
    caps = [*BASE["caps"], "resume"]
    server = Server(frozenset(caps))
    resume = {"sid": "old", "turn": 0, "jobs": [{"id": "j", "revision": 3, "private": True}]}
    msg = json.dumps(BASE | {"caps": caps, "resume": resume})
    seen: list[tuple[Scope, Resume]] = []

    def lookup(scope: Scope, offer: Resume) -> bool:
        seen.append((scope, offer))
        return True

    ack = negotiate(ROBOT, msg, server, lambda: "s", lambda: 0, lookup)
    assert seen == [(SCOPE, Resume("old", 0, (("j", 3),)))]
    assert ack.resume_state == "context"
    assert negotiate(ROBOT, msg, server, lambda: "s", lambda: 0).resume_state == "expired"
    with pytest.raises(ControlError, match="overload"):
        negotiate(ROBOT, msg, server, lambda: "old", lambda: 0)


@pytest.mark.parametrize(
    "bad",
    [
        {"minor": True},
        {"minor": -1},
        {"max_payload": 1276},
        {"max_payload": 511},
        {"durations": frozenset({20})},
        {"durations": frozenset({20, 60, 80})},
        {"durations": frozenset({20.0, 60})},
        {"caps": ["tools"]},
    ],
)
def test_bad_server(bad: dict[str, Any]) -> None:
    with pytest.raises(ValueError):
        Server(**bad)


@given(
    st.permutations([20, 40, 60]),
    st.permutations([20, 40, 60]),
    st.integers(512, 1275),
    st.integers(512, 1275),
    st.integers(0, 2**32 - 1),
)
def test_shared_limits(up: list[int], down: list[int], cap: int, offer: int, minor: int) -> None:
    msg = json.dumps(BASE | dict(up=up, down=down, max_payload=offer, minor=minor))
    server = Server(max_payload=cap, minor=4)
    ack = negotiate(ROBOT, msg, server, lambda: "s", lambda: 0)
    assert (ack.up, ack.down) == (next(d for d in up if d != 40), next(d for d in down if d != 40))
    assert (ack.max_payload, ack.minor) == (min(cap, offer), min(4, minor))


@pytest.mark.parametrize(
    "offer",
    [
        {"v": 0},
        {"max_payload": 1276},
        {"max_payload": 0},
        {"max_payload": 2**32 - 1},
        {"down": [40]},
        {"caps": ["cancel", "playout", "overlap"]},
    ],
)
def test_unsupported_profile(offer: dict[str, object]) -> None:
    with pytest.raises(ControlError) as caught:
        negotiate(ROBOT, json.dumps(BASE | offer), Server(), lambda: "s", lambda: 0)
    assert (caught.value.code, caught.value.close) == ("unsupported_profile", 1002)
