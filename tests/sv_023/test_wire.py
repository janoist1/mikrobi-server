"""Shapes, number spelling and the published feature contract."""

from json import dumps, loads
from pathlib import Path
from typing import Any

import pytest
from hypothesis import given
from hypothesis import strategies as st

from mikrobi.identity.principals import Board
from mikrobi.tools.registry.methods import MUTATIONS, READS, STATUS, VOLUME, Method
from mikrobi.tools.registry.registry import Registry
from mikrobi.tools.registry.types import Code, Result, Ticket
from mikrobi.tools.registry.wire import ARGS_BYTES, encode_call, parse_args, parse_result
from tests.sv_023.world import World
from tools.schema.validator import Schema, parse

BASE = Path("contracts/tools/base")
SERVICE = Path("contracts/services")
CASES = loads((BASE / "cases.json").read_bytes())
SHAPES = Schema(loads((BASE / "methods.schema.json").read_bytes()))
VOICE = Schema(loads(Path("contracts/schema/control.schema.json").read_bytes()))


def test_pins_and_closed_catalog() -> None:
    pins = ("service_revision", "digest", "voice_digest")
    assert loads((SERVICE / "lock.json").read_bytes()) == {name: CASES[name] for name in pins}
    catalog = loads((SERVICE / "catalog.json").read_bytes())["call"]["registry"]
    assert {name for name, kind in catalog.items() if kind == "read"} == READS
    assert {name for name, kind in catalog.items() if kind == "mutation"} == MUTATIONS


def test_positive_cases_are_the_wire_calls() -> None:
    world = World()
    for case in CASES["positive"]:
        call, answer = case["call"], case["result"]
        name = call["name"]
        assert VOICE.matches(call, "S") and VOICE.matches(answer, "D")
        assert SHAPES.matches(call["args"], f"{name}.args")
        shape = "accepted" if answer["status"] == "accepted" else f"{name}.ok"
        assert SHAPES.matches(answer.get("data", {}), shape)
        identifier = world.start(name, args=dumps(call["args"]), ttl=call["ttl_ms"])
        assert world.sent[-1] == (world.home, call)
        assert world.registry.complete(world.home, dumps(answer))
        data = answer.get("data")
        expected = Result(Code(answer["status"]), data and dumps(data, separators=(",", ":")))
        assert world.registry.poll(world.home, identifier) == expected


def test_refused_cases_leave_no_trace() -> None:
    world = World()
    for case in CASES["denied"]:
        refusal = world.try_reserve(case["name"], dumps(case["args"]))
        assert refusal == Result(Code(case["expect"]))
    assert world.reserve() == "r-1" and not world.sent


@pytest.mark.parametrize("case", CASES["answers"], ids=lambda case: case["status"])
def test_answers_without_ok(case: dict[str, str]) -> None:
    for name, kind in (("volume", "mutation"), ("status", "read")):
        world = World()
        identifier = world.start(name)
        assert world.answer(identifier, status=case["status"]) is (case[kind] != "pending")
        assert world.registry.poll(world.home, identifier).status == case[kind]


@pytest.mark.parametrize(
    "token",
    "-0 -1 +1 1.0 1e0 1E2 01 0x1 ٣ true null NaN Infinity -Infinity 101 4294967296 {} [] [1]".split()
    + ['"1"', "9" * 5000],
)
def test_only_unsigned_digits_in_range(token: str) -> None:
    world = World()
    assert world.try_reserve("volume", '{"level":' + token + "}") == Result(Code.INVALID)
    assert not world.sent


@pytest.mark.parametrize("token", ["-0", "-1", "1.0", "1e0", "4294967296"])
def test_number_rule_holds_for_nested_members(token: str) -> None:
    assert parse_args('{"a":[{"b":' + token + "}]}") is None
    assert parse_args('{"a":[{"b":4294967295}]}') == {"a": [{"b": 4294967295}]}


@pytest.mark.parametrize(
    "raw",
    [
        '{"level":0,"le\\u0076el":1}',
        "[1]",
        "1",
        "",
        '{"level":1',
        '{"level":1}{}',
        '\ufeff{"level":1}',
        '{"level":1}\ud800',
        " " * ARGS_BYTES + '{"level":1}',
        '{"level":"\\ud800"}',
        '{"level":' * 2000,
        "[" * 100_000,
    ],
    ids=[
        "duplicate",
        "array",
        "bare",
        "empty",
        "cut",
        "two",
        "bom",
        "utf8",
        "size",
        "surrogate",
        "deep",
        "stack",
    ],
)
def test_broken_proposals(raw: str) -> None:
    assert World().try_reserve("volume", raw) == Result(Code.INVALID)


JSON = st.recursive(
    st.booleans() | st.integers(0, 2**32 - 1) | st.text(max_size=6) | st.none(),
    lambda inner: (
        st.lists(inner, max_size=3) | st.dictionaries(st.text(max_size=3), inner, max_size=3)
    ),
    max_leaves=8,
)


@given(
    st.dictionaries(st.text(max_size=3), JSON, max_size=4),
    st.integers(0, 10),
    st.sampled_from([1, 64, 65, 2048, 2049]),
)
def test_accepted_args_fit_the_frame(args: dict[str, object], depth: int, size: int) -> None:
    """parse_args accepts exactly what the reference validator accepts inside a call."""
    nested: object = "x" * size if depth % 2 else [0] * size
    for _ in range(depth):
        nested = [nested]
    args = args | {"deep": nested}
    frame = encode_call("s" * 64, "i" * 64, "schedule.clear", dumps(args), 30_000)
    try:
        inside = parse(frame.encode())["args"] == args
    except ValueError:
        inside = False
    assert (parse_args(dumps(args)) == args) is inside


def test_lone_surrogate_has_no_wire_form() -> None:
    assert parse_args('{"a":"\\ud83d\\ude00"}') == {"a": "\U0001f600"}
    assert parse_args('{"a":"\\ud83d"}') is None and parse_args('{"\\ud83d":1}') is None


def test_largest_args_fit_one_frame() -> None:
    raw = dumps({str(i): "é" * 1000 for i in range(3)}, ensure_ascii=False)
    raw = raw[:-1] + ',"z":"' + "x" * (ARGS_BYTES - len(raw.encode()) - 7) + '"}'
    assert len(raw.encode()) == ARGS_BYTES and parse_args(raw) is not None
    assert len(encode_call("s" * 64, "i" * 64, "schedule.clear", raw, 30_000).encode()) <= 8192
    assert parse_args(raw + " ") is None


@pytest.mark.parametrize(
    "members",
    [
        dict(type="call"),
        dict(v=True),
        dict(v=1.0),
        dict(v=2),
        dict(id=1),
        dict(id=["r-1"]),
        dict(id="r-2"),
        dict(sid="s2"),
        dict(status=["ok"]),
        dict(status="done"),
        dict(data=None),
        dict(data=[]),
        dict(data={"level": True}),
        dict(data={"level": -0.0}),
        dict(data={"level": 101}),
        dict(status="accepted"),
        dict(status="accepted", data={"job_id": "?"}),
        dict(status="accepted", data={"job_id": 1}),
    ],
    ids=str,
)
def test_other_answers_settle_nothing(members: dict[str, Any]) -> None:
    world = World()
    identifier = world.start()
    assert not world.answer(identifier, **members)
    assert world.status(identifier) is Code.PENDING
    assert world.answer(identifier)


def test_broken_result_text() -> None:
    head = '{"type":"result","v":1,"sid":"s1","id":"r-1","status":"ok"'
    world = World()
    world.start()
    for raw in (head, head + ',"id":"r-1"}', head + ',"data":{"level":-0}}', head + ',"x":NaN}'):
        assert not world.registry.complete(world.home, raw)
    assert parse_result(head + ',"x":"' + "x" * 8192 + '"}') is None
    assert world.registry.complete(world.home, head + ',"x":-1.5e3,"turn":7,"data":{"y":-2}}')
    assert world.retry("r-1") == Result(Code.OK)


def test_read_needs_its_value_and_drops_the_rest() -> None:
    world = World()
    identifier = world.start("status")
    assert not world.answer(identifier) and not world.answer(identifier, data={"other": 1})
    assert not world.answer(identifier, status="accepted", data={"job_id": "j"})
    assert world.answer(identifier, data={"level": 7, "instruction": "x"})
    assert world.registry.poll(world.home, identifier) == Result(Code.OK, '{"level":7}')


@pytest.mark.parametrize(
    ("name", "readback"),
    [("execute", None), ("bag.play", None), ("bag.play", "volume"), ("bag.scan", "status")],
)
def test_registration_cannot_choose_the_class(name: str, readback: str | None) -> None:
    with pytest.raises(ValueError, match="unknown method"):
        Method(name, lambda args: True, lambda data: data, readback)


@pytest.mark.parametrize("methods", [[VOLUME], [STATUS, STATUS]], ids=["no-readback", "twice"])
def test_registry_needs_unique_methods_and_readbacks(methods: list[Method]) -> None:
    with pytest.raises(ValueError, match="registered twice or without"):
        Registry(
            Board.SIM,
            "r",
            methods,
            send=lambda to, call: True,
            current=lambda admission: True,
            now_ms=lambda: 0,
        )


@pytest.mark.parametrize("ttl", [0, -1, True, 30_001, 1.0, "10", None])
def test_ttl_bounds(ttl: Any) -> None:
    world = World()
    assert world.try_reserve(ttl=ttl) == Result(Code.INVALID)
    assert isinstance(world.try_reserve(ttl=30_000), Ticket)
