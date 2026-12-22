"""Replay the pinned vectors that FW-018 replays, in both directions."""

import json
from pathlib import Path
from unittest.mock import patch

import pytest

from tests.pr_005 import test_vectors as reference
from tests.pr_005.model import Message
from tests.sv_020.owner import Mirror, outcome, seeded

ROOT = Path("contracts/v1/vectors")


def vectors(name: str, way: str) -> list[Message]:
    rows: list[Message] = json.loads((ROOT / f"{name}.json").read_bytes())["vectors"]
    return [row for row in rows if row["direction"] == way]


THEMES = ("media_up", "crossings", "playback", "fencing", "endings")
TO_SERVER = [
    case
    for name in THEMES
    for case in vectors(name, "D->S")
    if case["preconditions"]["session"] == "open"
]
TO_DEVICE = vectors("media_down", "S->D")


@pytest.mark.parametrize("case", TO_SERVER, ids=lambda case: case["id"])
def test_server_vector(case: Message) -> None:
    given = case["preconditions"]
    with patch.object(reference, "Server", Mirror):
        side = reference.Side("S", given)
    owner = side.end
    assert isinstance(owner, Mirror)
    owner.attach(seeded(given))
    for step, expected in zip(case["input"], case["expected"], strict=True):
        if "event" in step:
            assert side.local(step["event"]) == expected
            continue
        raw = bytes.fromhex(step["hex"]) if "hex" in step else step["text"].encode()
        if step["from"] == "S":
            assert side.emit(raw, "text" in step) == expected
            continue
        if "hex" in step:
            assert owner.media(raw) == expected
        # Mirror compares each stream control with the model, and this with the file.
        assert side.receive(raw, "text" in step)[0] == expected


@pytest.mark.parametrize("case", TO_DEVICE, ids=lambda case: case["id"])
def test_device_vector(case: Message) -> None:
    """The committed side applies the same checks that D applies on receipt."""
    streams = seeded(case["preconditions"])

    def apply(step: Message) -> Message:
        if "hex" in step:
            raw = bytes.fromhex(step["hex"])
            return outcome(lambda: streams.commit(raw), raw)
        m = json.loads(step["text"])
        match m["type"]:
            case "media_begin":
                return outcome(lambda: streams.open_playback(m["stream"]))
            case "media_end":
                return outcome(
                    lambda: streams.end_playback(m["stream"], m["packets"], m["samples"])
                )
            case "playout":
                names = ("stream", "accepted", "played", "queued_ms", "underruns", "drained")
                assert streams.playout(*(m[name] for name in names))
                return {"result": "sent"}
        return {"result": "accept"}  # Turn controls stay with the owner.

    assert [apply(step) for step in case["input"]] == case["expected"]


def test_vector_counts() -> None:
    """A filter that drops cases would otherwise pass unnoticed."""
    assert len(TO_DEVICE) == 23
    ids = {case["id"] for case in TO_SERVER}
    assert {case["id"] for case in vectors("media_up", "D->S")} <= ids
    assert (len(vectors("media_up", "D->S")), len(TO_SERVER), len(ids)) == (48, 110, 110)
