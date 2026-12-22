"""Replay the same pinned synthetic media inputs as FW-018, in both directions."""

import json
from pathlib import Path
from typing import Any

import pytest

from mikrobi.adapters.v1.media.streams import End, Frame, Streams
from mikrobi.adapters.v1.media.wire import MediaError, MediaGap

ROOT = Path("contracts/v1/vectors")
type Row = dict[str, Any]


def vectors(name: str) -> list[Row]:
    rows: list[Row] = json.loads((ROOT / f"{name}.json").read_bytes())["vectors"]
    return rows


def start(case: Row) -> Streams:
    pre = case["preconditions"]
    p = pre["negotiated"]
    session = Streams(p["up"], p["down"], p["max_payload"], silence="silence" in p["caps"])
    state = pre.get("state", {})
    if not state:
        return session
    if "stream" not in state:
        session.open_upload(1, 1)
        session.stop_upload(1, 1, "timeout")
        session.open_playback(1, 2)
        session.fence(1)
        return session
    turn, stream = state["turn"]["id"], state["stream"]
    up = state["turn"]["phase"] == "capture"
    if state["opened"]["down"] and up:
        session.open_playback(1, 2)
        session.fence(1)
    if up:
        session.open_upload(turn, stream["id"])
    else:
        session.open_playback(turn, stream["id"])
    # PR-005 arithmetic probes seed the counters without touching native state.
    track = session._up if up else session._down
    track.packets, track.samples = stream["packets"], stream["samples"]
    return session


def describe(frame: Frame, raw: bytes) -> Row:
    h = frame.header
    assert h.encode(raw[16:], frame.fmt) == raw
    return dict(
        result="accept",
        media=dict(
            stream=h.stream,
            seq=h.seq,
            sample=h.sample,
            final=h.final,
            payload_bytes=len(raw) - 16,
            duration_ms=frame.fmt.frame_ms,
            samples=frame.fmt.samples,
            end=frame.end,
        ),
    )


def boundary(end: End | None) -> Row:
    if end is None:
        return dict(result="discard")
    return dict(
        result="accept", packets=end.packets, valid_samples=end.samples, trimmed_samples=end.trimmed
    )


def apply(session: Streams, step: Row) -> Row:
    if "hex" in step:
        raw = bytes.fromhex(step["hex"])
        packet = session.receive if step["from"] == "D" else session.commit
        frame = packet(raw)
        return describe(frame, raw) if frame else dict(result="discard")
    c = json.loads(step["text"])
    t = c["turn"]
    s = c.get("stream")
    match c["type"]:
        case "listen_open":
            session.open_upload(t, s, c["pre_samples"], manual=c["mode"] == "manual")
        case "listen_close":
            if step["from"] == "S":
                end = session.stop_upload(t, s, c["reason"])
                assert end and (end.packets, end.samples) == (c["packets"], c["samples"])
                return boundary(end)
            return boundary(session.listen_close(t, s, c["reason"], c["packets"], c["samples"]))
        case "media_begin":
            session.open_playback(t, s)
        case "media_end":
            return boundary(session.media_end(t, s, c["packets"], c["samples"]))
        case "silence":
            audio = session.silence(t, s, c["sample"], c["samples"])
            if audio is None:
                return dict(result="discard")
            assert (audio.start, len(audio.pcm)) == (c["sample"], 2 * c["samples"])
        case "playout":
            if not session.playout(
                t, s, c["accepted"], c["played"], c["queued_ms"], c["underruns"], c["drained"]
            ):
                return dict(result="discard")
        case "turn_end":
            assert not session.busy
            session.fence(t)
        case _:
            raise AssertionError(c["type"])
    return dict(result="accept")


def outcome(session: Streams, step: Row) -> Row:
    try:
        return apply(session, step)
    except MediaError as exc:
        return dict(result="close", code=exc.code, close=exc.close)
    except MediaGap as gap:
        return dict(result="cancel_turn", reason=gap.reason)


UP, DOWN = vectors("media_up"), vectors("media_down")


@pytest.mark.parametrize("case", UP + DOWN, ids=lambda c: c["id"])
def test_media_vector(case: Row) -> None:
    assert (len(UP), len(DOWN)) == (48, 23)
    session = start(case)
    try:
        for step, expected in zip(case["input"], case["expected"], strict=True):
            actual = outcome(session, step)
            if step["from"] == case["direction"][-1]:
                assert actual["result"] == "accept"
                actual = dict(result="sent")
            assert actual == expected
    finally:
        session.close()


CLOSES = [
    case
    for case in vectors("crossings")
    if any("listen_close" in step.get("text", "") for step in case["input"])
]


@pytest.mark.parametrize("case", CLOSES, ids=lambda c: c["id"])
def test_close_crossings(case: Row) -> None:
    if case["direction"] == "S->D":
        check_possible_server_closes(case)
        return
    session = start(case)
    blocked = False
    queued = []
    for step, expected in zip(case["input"], case["expected"], strict=True):
        if "event" in step:
            blocked = step["event"] == "block"
            assert expected == dict(result="committed", messages=queued)
        elif step["from"] == "S":
            assert outcome(session, step)["result"] == "accept"
            if blocked:
                control = json.loads(step["text"])
                queued.append({k: v for k, v in control.items() if k not in ("v", "sid")})
            assert expected == dict(result="queued" if blocked else "sent")
        else:
            assert outcome(session, step) == expected
    session.close()


def check_possible_server_closes(case: Row) -> None:
    # CLO-2. At the device a close is reachable iff some committed prefix
    # lets the server emit it. Never deliver queued uploads to that server.
    steps = case["input"]
    committed = []
    for step, expected in zip(steps, case["expected"], strict=True):
        if "event" in step:
            continue
        if step["from"] == "D":
            if expected["result"] == "sent":
                committed.append(step)
            continue
        c = json.loads(step["text"])
        if c["type"] != "listen_close":
            continue
        candidates = []
        for count in range(1, len(committed) + 1):
            session = start(case)
            for item in committed[:count]:
                assert apply(session, item)["result"] == "accept"
            try:
                end = session.stop_upload(c["turn"], c["stream"], c["reason"])
                if end:
                    candidates.append(boundary(end))
            except MediaError as exc:
                assert exc.code == "invalid_control"
            finally:
                session.close()
        requested = dict(
            result="accept", packets=c["packets"], valid_samples=c["samples"], trimmed_samples=0
        )
        if requested in candidates:
            assert expected == requested
        else:
            assert expected == dict(result="close", code="invalid_control", close=1002)


@pytest.mark.parametrize("case", vectors("playback"), ids=lambda c: c["id"])
def test_playback_boundaries(case: Row) -> None:
    session = start(case)
    blocked = crossed = False
    queue: list[Row] = []
    for step, expected in zip(case["input"], case["expected"], strict=True):
        if "event" in step:
            blocked = step["event"] == "block"
            if not blocked:
                for queued in queue:
                    assert apply(session, queued)["result"] == "accept"
                queue.clear()
            continue
        c = json.loads(step["text"]) if "text" in step else {"type": "media"}
        name = c["type"]
        if name in ("wake_event", "reply_begin"):
            continue
        if name == "cancel":
            session.fence(c["turn"])
            crossed |= step["from"] == "D"
            queue.clear()
        elif name == "cancelled":
            valid = step["from"] == "D" and session.valid_report(
                c["turn"], c.get("playback_stream"), c.get("played"), crossed=crossed
            )
            assert expected.get("code", "accept") == ("accept" if valid else "invalid_control")
        elif blocked and step["from"] == "S":
            queue.append(step)
        else:
            actual = outcome(session, step)
            if step["from"] == "S":
                assert actual["result"] == "accept"
            else:
                assert actual == expected
    session.close()
