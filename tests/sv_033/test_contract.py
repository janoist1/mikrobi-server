"""The published shapes, and that the registry takes and refuses the same."""

from json import dumps, loads
from pathlib import Path
from typing import Any

import pytest

from mikrobi.identity.principals import Board
from mikrobi.tools.registry.methods import AUDIO_GET, AUDIO_SET, KNOBS
from mikrobi.tools.registry.registry import Registry
from mikrobi.tools.registry.types import Code, Result
from mikrobi.tools.robot.hearing import Knob
from tests.sv_023.world import World, peer
from tools.schema.validator import Schema

TUNING, SERVICE = Path("contracts/tools/tuning"), Path("contracts/services")
CASES = loads((TUNING / "cases.json").read_bytes())
SHAPES = Schema(loads((TUNING / "methods.schema.json").read_bytes()))
VOICE = Schema(loads(Path("contracts/schema/control.schema.json").read_bytes()))
NAMES = frozenset({AUDIO_GET.name, AUDIO_SET.name})


def tuned() -> World:
    world = World(peer(advertised=NAMES, allowed=NAMES))
    world.registry = Registry(
        Board.SIM,
        "r",
        [AUDIO_GET, AUDIO_SET],
        send=world._send,
        current=world.online.__contains__,
        now_ms=lambda: world.now,
    )
    return world


def test_the_pins_are_those_of_the_service_contract() -> None:
    pins = ("service_revision", "digest", "voice_digest")
    assert loads((SERVICE / "lock.json").read_bytes()) == {name: CASES[name] for name in pins}


def test_positive_cases_are_the_wire_calls() -> None:
    world = tuned()
    for case in CASES["positive"]:
        call, answer = case["call"], case["result"]
        name = call["name"]
        assert VOICE.matches(call, "S") and VOICE.matches(answer, "D")
        assert SHAPES.matches(call["args"], f"{name}.args")
        assert SHAPES.matches(answer["data"], f"{name}.ok")
        identifier = world.start(name, args=dumps(call["args"]), ttl=call["ttl_ms"])
        assert world.sent[-1] == (world.home, call)
        assert world.registry.complete(world.home, dumps(answer))
        result = world.registry.poll(world.home, identifier)
        assert result.status is Code.OK and result.data is not None
        assert loads(result.data) == answer["data"]


@pytest.mark.parametrize("case", CASES["denied"], ids=lambda case: dumps(case["args"]))
def test_wrong_arguments_never_leave_the_server(case: dict[str, Any]) -> None:
    world = tuned()
    assert not SHAPES.matches(case["args"], f"{case['name']}.args")
    refusal = world.try_reserve(case["name"], dumps(case["args"]))
    assert refusal == Result(Code(case["expect"])) and not world.sent


@pytest.mark.parametrize("case", CASES["malformed"], ids=lambda case: dumps(case["data"]))
def test_a_malformed_answer_settles_nothing(case: dict[str, Any]) -> None:
    world, name = tuned(), case["name"]
    assert not SHAPES.matches(case["data"], f"{name}.ok")
    args = '{"factory":true,"revision":7}' if name == AUDIO_SET.name else "{}"
    identifier = world.start(name, args=args)
    assert not world.answer(identifier, data=case["data"])
    assert world.registry.poll(world.home, identifier) == Result(Code.PENDING)


@pytest.mark.parametrize("count", [KNOBS, KNOBS + 1])
def test_the_number_of_values_is_bounded(count: int) -> None:
    (found,) = CASES["positive"][0]["result"]["data"]["values"]
    world = tuned()
    identifier = world.start(AUDIO_GET.name)
    data = {"revision": 7, "values": [found] * count, "later": 1}
    assert world.answer(identifier, data=data) == (count == KNOBS)


def test_a_change_without_an_outcome_needs_a_read_of_the_hearing() -> None:
    world = tuned()
    args = '{"factory":true,"revision":7}'
    lost = world.start(AUDIO_SET.name, args=args)
    world.now += 60_000
    assert world.registry.unresolved(world.home) == {lost: AUDIO_GET.name}
    assert world.try_reserve(AUDIO_SET.name, args) == Result(Code.BUSY)
    read = world.start(AUDIO_GET.name, readback_for=lost)
    assert world.answer(read, data={"revision": 7, "values": []})
    assert world.registry.unresolved(world.home) == {}


def test_the_ends_of_a_range_the_steps_and_the_value_of_the_image() -> None:
    knob = Knob("wake_a", "permille", 700, 700, 853, 500, 990, 5)
    allowed = [value for value in range(490, 1000) if knob.allows(value)]
    assert allowed == sorted([*range(500, 991, 5), 853])
