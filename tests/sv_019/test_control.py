"""ENV-1 through ENV-3 apply also to fields with no local meaning."""

import json
from pathlib import Path
from typing import Any

import pytest
from hypothesis import given
from hypothesis import strategies as st

from mikrobi.adapters.v1.control import ControlError, parse_control, uint

VECTORS = json.loads(Path("contracts/v1/vectors/envelope.json").read_bytes())["vectors"]


@pytest.mark.parametrize(
    "case",
    [v for v in VECTORS if {"ENV-1", "ENV-2", "ENV-3"}.intersection(v["rules"])],
    ids=lambda v: v["id"],
)
def test_envelope_vectors(case: dict[str, Any]) -> None:
    step = case["input"][0]
    expected = case["expected"][0]
    raw = step["text"].encode() if "text" in step else bytes.fromhex(step["hex"])
    if expected["result"] == "accept":
        assert parse_control(raw) == json.loads(raw)
    else:
        with pytest.raises(ControlError) as caught:
            parse_control(raw)
        assert (caught.value.code, caught.value.close) == (expected["code"], expected["close"])


@pytest.mark.parametrize(
    ("text", "close"),
    [
        (b'{"x":Infinity}', 1002),
        (b'{"x":' + b"9" * 5500 + b"}", 1002),
        (b'{"a":[{"\\udc00":0}]}', 1002),
        (b'{"x":[' * 900 + b"0" + b"]}" * 900, 1009),
        ('{"' + "a" * 2049 + '":1}', 1009),
        ('{"a":"' + "é" * 1025 + '"}', 1009),
        ('{"x":{},"y":' + "[" * 8 + "]" * 8 + "}", 1009),
        (b"\xff" + b" " * 8192, 1009),
        (b'{"hidden":0,"child":{"hidden":1,"h\\u0069dden":2}}', 1002),
        (b'{"hidden":', 1002),
    ],
)
def test_sizes_and_redaction(text: str | bytes, close: int) -> None:
    with pytest.raises(ControlError) as caught:
        parse_control(text)
    assert caught.value.close == close
    assert "hidden" not in repr(caught.value)
    assert caught.value.__context__ is None


@pytest.mark.parametrize("literal", ["-0", "1.0", "1e0", "-1", "true", "4294967296", "null"])
def test_unsigned_spelling(literal: str) -> None:
    value = parse_control('{"x":' + literal + "}")["x"]
    with pytest.raises(ControlError):
        uint(value)
    assert uint(0xFFFFFFFF) == 0xFFFFFFFF


@given(st.text(max_size=200), st.integers(0, 0xFFFFFFFF))
def test_round_trip(name: str, counter: int) -> None:
    obj = {name: [[[[[[[counter]]]]]]]}
    encoded = json.dumps(obj, ensure_ascii=False)
    assert parse_control(encoded) == obj
    assert parse_control(encoded.encode()) == obj
    with pytest.raises(ControlError) as caught:
        parse_control("{" + json.dumps(name) + ":0," + encoded[1:])
    assert caught.value.close == 1002


def test_deep_input_and_encoded_bytes() -> None:
    for text in ('{"x":' + "[" * 3000 + "]" * 3000 + "}", '{"x":"' + "é" * 4096 + '"}'):
        with pytest.raises(ControlError) as caught:
            parse_control(text)
        assert (caught.value.code, caught.value.close) == ("too_large", 1009)


def test_brackets_in_strings_do_not_open_containers() -> None:
    name = '["\\' * 50
    obj = {name: [[[[[[[name]]]]]]]}
    assert parse_control(json.dumps(obj)) == obj
