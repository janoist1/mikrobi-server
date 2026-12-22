"""The field tables against the frozen schema, and the text that goes back."""

import json
from pathlib import Path
from typing import Any

import pytest
from hypothesis import given, settings
from hypothesis import strategies as st

from contracts.services.check import CONTROLS, ServiceSchemas
from mikrobi.adapters.v1.control import ControlError, parse_control
from mikrobi.adapters.v1.turn.shape import FIELDS, check_control
from mikrobi.adapters.v1.turn.wire import EMOTIONS, shorten
from tests.sv_021.rig import ALL
from tools.schema.validator import Schema

SCHEMA = Schema(json.loads(Path("contracts/schema/control.schema.json").read_bytes()))
SERVICES = ServiceSchemas(Path("contracts/services"), SCHEMA.root)
CAPS = frozenset(ALL)
JOB_DONE = {"kind": "job_done", "args": {"id": "j-1"}}
BASE: dict[str, dict[str, Any]] = {
    "error": {"code": "busy", "fatal": False},
    "goodbye": {"reason": "sleep"},
    "wake_event": {"turn": 1, "source": "model_b", "greeting": True},
    "notify": {"turn": 1, "kind": "departure", "ref": "r-1", "args": {"stop": "x", "route": "a"}},
    "listen_open": {"turn": 1, "stream": 1, "origin": "wake", "mode": "auto", "pre_samples": 0},
    "speech_start": {"turn": 1, "stream": 1, "sample": 0},
    "speech_progress": {"turn": 1, "stream": 1, "sample": 0, "voiced": False},
    "speech_end": {"turn": 1, "stream": 1, "sample": 0},
    "silence": {"turn": 1, "stream": 1, "sample": 0, "samples": 320},
    "listen_close": {"turn": 1, "stream": 1, "reason": "stop", "packets": 1, "samples": 320},
    "playout": {
        **{"turn": 1, "stream": 2, "accepted": 1, "played": 1, "queued_ms": 0},
        **{"underruns": 0, "drained": True},
    },
    "cancel": {"turn": 1, "reason": "button"},
    "cancelled": {"turn": 1},
    "health": {"uptime_ms": 0, "counters": {}},
    "timing": {"turn": 1, "marks": {}},
    "capabilities": {"revision": 0, "tools": ["status"]},
    "result": {"id": "a-1", "status": "ok"},
    "job": {"id": "a-1", "revision": 0, "state": "done", "progress": 100},
    "job_ack": {"id": "a-1", "revision": 0},
}
WORDS = sorted(
    {
        word
        for definition in SCHEMA.defs.values()
        for rule in [definition, *definition.get("properties", {}).values()]
        if isinstance(rule, dict)
        for word in map(str, rule.get("enum", []))
    }
    | {"busy", "policy", "invalid_media", "media_gap", "", "Busy", "a b", "x" * 64, "x" * 65}
)
VALUES = st.one_of(
    st.sampled_from(WORDS),
    st.sampled_from([-1, 0, 1, 2, 3, 100, 101, 319, 320, 480, 640, 4800, 5120, 8000, 8001]),
    st.sampled_from([2**32 - 1, 2**32, 2**53 - 1, 2**53, 1.0, True, False, None]),
    st.sampled_from([[], {}, ["status", "volume"], ["status", "status"], ["radio"], [1], {"a": 1}]),
    st.sampled_from([{"job_id": "j"}, {"job_id": "?"}, {"id": "j"}, {"id": 1}, {"stop": "x"}]),
    st.sampled_from(["accepted", "job_done", "departure"]),
    st.sampled_from([-1, 0, 2**32 - 1, 2**32, 0.5, -0.0, True, "7"]).map(
        lambda n: {"id": "j", "stop": "x", "route": "a", "more": [{"n": n}]}
    ),
)
EXTRA = ["turn", "stream", "retry_ms", "data", "reason", "playback_stream", "played", "sid", "v"]


@st.composite
def controls(draw: st.DrawFn) -> dict[str, Any]:
    kind = draw(st.sampled_from(sorted(BASE)))
    message = {"type": kind, "v": 1, "sid": "s1", **BASE[kind]}
    names = [name for name in (*BASE[kind], *EXTRA) if name not in ("counters", "marks")]
    for name in draw(st.lists(st.sampled_from(names), max_size=3)):
        if draw(st.booleans()):
            message[name] = draw(VALUES)
        else:
            message.pop(name, None)
    return message


def legal(message: dict[str, Any]) -> bool:
    """The two frozen contracts, by their own checkers."""
    if message["type"] in CONTROLS:
        return SERVICES.matches(message["type"], "D", message)
    return bool(SCHEMA.matches(message, "D"))


def accepted(message: dict[str, Any], caps: frozenset[str] = CAPS) -> bool:
    try:
        check_control(message, "s1", caps)
    except ControlError:
        return False
    return True


@settings(max_examples=2000, deadline=None)
@given(controls())
def test_shapes_agree_with_the_schema(message: dict[str, Any]) -> None:
    ours = message.get("sid", "s1") == "s1"  # The schema does not know the name of the session.
    assert accepted(message) == (legal(message) and ours)


NUMBERS = [
    *[-1, 0, 1, 2, 3, 100, 101, 319, 320, 640, 641, 4800, 4801, 5120, 8000, 8001],
    *[2**32 - 1, 2**32, 2**53 - 1, 2**53, 1.0, True],
]


def test_every_member_has_the_limits_of_the_schema() -> None:
    """Each member alone, at and around every limit. Random messages can miss one."""
    values: list[Any] = [*NUMBERS, *WORDS, None, [], {}, ["status"], ["status", "status"]]
    accepting = 0
    for kind, base in BASE.items():
        members = {name.removesuffix("?") for name in FIELDS[kind]} - {"counters", "marks"}
        for name in members:
            for value in values:
                message = {"type": kind, "v": 1, "sid": "s1", **base, name: value}
                matches = legal(message)
                assert accepted(message) == matches, (kind, name, value)
                accepting += matches
    assert accepting > 200


def test_tables_declare_the_members_of_the_schema() -> None:
    refs = [ref["$ref"].split("/")[-1] for ref in SCHEMA.defs["D"]["anyOf"]]
    declared = {}
    for ref in refs:
        definition = SCHEMA.defs[ref]
        name = definition["properties"]["type"]["const"]
        members = {k for k, rule in definition["properties"].items() if rule is not False}
        required = set(definition["required"])
        declared[name] = {m if m in required else m + "?" for m in members} - {"type", "v", "sid"}
        declared[name] -= {"sid?"}
    del declared["hello"]
    assert (
        {name: set(rules) for name, rules in FIELDS.items()}
        == declared
        == {name: declared[name] for name in BASE}
    )


@pytest.mark.parametrize(
    ("kind", "cap", "changes"),
    [
        *[("silence", "silence", {}), ("capabilities", "tools", {}), ("result", "tools", {})],
        *[("job", "jobs", {}), ("job_ack", "jobs", {})],
        *[("notify", "schedule", {}), ("notify", "jobs", JOB_DONE)],
    ],
)
def test_a_feature_needs_its_capability(kind: str, cap: str, changes: dict[str, Any]) -> None:
    message = {"type": kind, "v": 1, "sid": "s1", **BASE[kind], **changes}
    assert accepted(message)
    assert not accepted(message, CAPS - {cap})


@pytest.mark.parametrize("raw", ["-0", "-1", "1.0", "1e2", "4294967296", "0", "4294967295", "true"])
def test_a_notice_has_only_digits_at_any_depth(raw: str) -> None:
    """services-v1.0. The spelling counts, so this starts from the text."""
    args = f'{{"stop": "x", "route": "a", "more": [{{"n": {raw}}}]}}'
    head = '{"type": "notify", "v": 1, "sid": "s1", "turn": 1, "kind": "departure", "ref": "r"'
    message = parse_control(f'{head}, "args": {args}}}')
    assert accepted(message) == (raw in ("0", "4294967295", "true"))


def test_undeclared_members_do_not_get_through() -> None:
    message = {"type": "health", "v": 1, "sid": "s1", "turn": "later", "x": 1, **BASE["health"]}
    known = check_control(message, "s1", CAPS)
    assert known == {"type": "health", "sid": "s1", **BASE["health"]}


def test_another_version_has_its_own_code() -> None:
    message = {"type": "goodbye", "v": 2, "sid": "s1", "reason": "idle"}
    with pytest.raises(ControlError) as error:
        check_control(message, "s1", CAPS)
    assert (error.value.code, error.value.close) == ("unsupported_profile", 1002)


@pytest.mark.parametrize("char", ["a", "é", "€", "🙂", '"', "\n", "\0", "\ud800"])
def test_long_text_fits_a_control_in_whole_characters(char: str) -> None:
    short = shorten("ab" + char * 5000)
    assert short.startswith("ab") and len(short.encode()) <= 2048
    assert char in '\n\0\ud800"' or short == "ab" + char * ((2048 - 2) // len(char.encode()))
    frame = json.dumps({"type": "transcript", "v": 1, "text": short}, ensure_ascii=False)
    assert len(frame.encode()) <= 8192 - 512
    assert parse_control(frame)["text"] == short


def test_short_text_stays_as_it_is() -> None:
    assert shorten("Árvíztűrő tükörfúrógép 🙂") == "Árvíztűrő tükörfúrógép 🙂"
    assert all(len(name) <= 16 and name.isascii() for name in EMOTIONS.values())
