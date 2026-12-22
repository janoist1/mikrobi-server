"""Greeting, manual and automatic capture, follow-ups and cancels over real TLS."""

from collections.abc import AsyncIterator, Callable
from contextlib import asynccontextmanager

import pytest

from addon.speech.doubles import offline
from addon.v1.providers import ANSWER, QUESTION, Chosen
from mikrobi.metrics.trace import ABORT, SPEECH
from mikrobi.providers.asr.double import Script
from mikrobi.providers.asr.ports import Event, Kind
from mikrobi.providers.tts.text import Segmenter
from mikrobi.providers.tts.tone import CHAR_SAMPLES
from mikrobi.sessions.core.ports import Clock
from tests.integration.v1.rig import MS, SPOKEN_MS, Lab, Tls, lab
from tests.integration.v1.robot import CAPS, Robot

pytestmark = pytest.mark.asyncio
REPLY = ["reply_begin", "media_begin", "cue", "cue", "media_end", "turn_end"]
WINDOW = 512  # Samples of one voice decision.
TROUBLE = ("drops", "timeouts", "sample_gaps", "stale_outputs", "stale_effects")
MODES = [("auto", False), ("manual", False), ("auto", True), ("manual", True)]


def samples(text: str) -> int:
    """The exact length of the double's speech."""
    segmenter = Segmenter()
    parts = (*segmenter.feed(text), *segmenter.finish())
    return sum(len(part.text) for part in parts) * CHAR_SAMPLES


def check_reply(robot: Robot, text: str = ANSWER, first: int = 0) -> None:
    """From the very first sample to the very last one, and all of it was played."""
    stream = robot.last("media_begin")["stream"]
    length = samples(text)
    assert robot.heard(stream) == (first, -(-length // 480), length)
    played = robot.device.turn.outputs[-1]
    assert (played.id, played.played, played.position) == (stream, length, length)


async def test_greeting_and_one_spoken_turn(
    loopback_tls: Tls, monkeypatch: pytest.MonkeyPatch
) -> None:
    async with lab(loopback_tls, monkeypatch) as room:
        robot = room.robot()
        assert await room.connect(robot) == "fresh"
        assert robot.last("hello_ack")["caps"] == CAPS
        robot.wake()
        await room.finish(robot)
        assert robot.flow[1:] == ["reply_begin", "media_begin", "cue", "media_end", "turn_end"]
        check_reply(robot, "Igen?")
        robot.log.clear()
        await room.ask(robot)
        await room.finish(robot)
        assert robot.flow == ["listen_close", "transcript", *REPLY]
        assert robot.last("transcript")["text"] == QUESTION
        end = robot.last("turn_end")
        assert (end["outcome"], end["next"]) == ("ok", "listen")
        check_reply(robot)


async def test_twenty_followups_in_every_mode(
    loopback_tls: Tls, monkeypatch: pytest.MonkeyPatch
) -> None:
    """One session, twenty questions. No sample is lost or added in either direction."""
    async with lab(loopback_tls, monkeypatch) as room:
        robot = room.robot()
        await room.connect(robot)
        session = room.served(robot).session
        assert session is not None
        for number in range(1, 21):
            mode, reserved = MODES[number % 4]
            robot.log.clear()
            await room.ask(robot, mode, reserved=reserved)
            await room.finish(robot)
            assert robot.last("turn_end")["turn"] == number
            assert robot.flow == [
                *(["listen_close"] if mode == "auto" else []),
                "transcript",
                *REPLY,
            ]
            check_reply(robot)
            record = session.trace.snapshot()
            # The server's own view of the upload: from sample 0 to the end of the voice.
            voice = SPOKEN_MS * 16
            ends = {voice}
            if mode == "auto":  # The silence behind it completes the last window.
                # Opus lets the voice ring into one more, which counts or not by platform.
                last = -(-voice // WINDOW) * WINDOW
                ends = {last, last + WINDOW}
            assert record["server_capture_samples"] in [
                {"anchor": 0, "last_voiced": end} for end in ends
            ]
            marks = session.trace.markers
            seen = [marks[name] for name in SPEECH]
            assert None not in seen and seen == sorted(seen, key=lambda at: at or 0)
            counts = session.trace.counters
            assert counts["queue_high_water"] <= 28
            assert not any(counts.get(name) for name in TROUBLE)


@asynccontextmanager
async def thoughtful(clock: Clock) -> AsyncIterator[Chosen]:
    """A model that needs 300 ms, so that there is a moment to interrupt it."""
    heard = Script((Event(Kind.FINAL, QUESTION, 1),))
    yield Chosen(offline(clock, lambda: heard, lambda _: (300 * MS, ANSWER)), None)


def capture(robot: Robot) -> bool:
    return robot.device.streams["up"] is not None


def thinking(robot: Robot) -> bool:
    return robot.flow[-1:] == ["reply_begin"]


def begun(robot: Robot) -> bool:
    return "media_begin" in robot.flow


def speaking(robot: Robot) -> bool:
    stream = robot.device.streams["down"]
    return stream is not None and stream.played >= samples(ANSWER) // 2


def draining(robot: Robot) -> bool:
    return robot.flow[-1:] == ["media_end"]


async def test_five_clean_cancels(loopback_tls: Tls, monkeypatch: pytest.MonkeyPatch) -> None:
    """In five states of a turn: answered at once, silent from there on, and the next turn runs."""
    stages: list[Callable[[Robot], bool]] = [capture, thinking, begun, speaking, draining]
    async with lab(loopback_tls, monkeypatch, providers=thoughtful) as room:
        robot = room.robot()
        await room.connect(robot)
        session = room.served(robot).session
        assert session is not None
        for stage in stages:
            robot.log.clear()
            await cancel_at(room, robot, stage)
            cancelled = [m for m in robot.log if m["type"] == "cancelled"]
            assert [m["turn"] for m in cancelled] == [robot.device.turn.id]
            marks = session.trace.markers
            assert all(marks[name] is not None for name in ABORT)
            assert (marks[ABORT[-1]] or 0) - (marks[ABORT[0]] or 0) <= 100 * MS
            after = len(robot.log)
            await room.run(3_000 * MS)
            assert robot.log[after:] == [], "something of the old turn came later"
            await room.ask(robot)
            await room.finish(robot)
            check_reply(robot)


async def cancel_at(room: Lab, robot: Robot, stage: Callable[[Robot], bool]) -> None:
    robot.listen("manual")
    await room.say(robot, 200 if stage is capture else SPOKEN_MS)
    if stage is not capture:
        robot.stop()
    await room.until(lambda: stage(robot))
    robot.act("cancel", reason="button")
    asked = room.clock.now
    await room.until(lambda: robot.flow[-1:] == ["cancelled"])
    assert room.clock.now - asked <= 100 * MS


async def test_two_robots_of_one_home_speak_at_once(
    loopback_tls: Tls, monkeypatch: pytest.MonkeyPatch
) -> None:
    async with lab(loopback_tls, monkeypatch, households=1, devices=2) as room:
        robots = [room.robot(0), room.robot(1)]
        for robot in robots:
            await room.connect(robot)
            robot.listen("manual")
        for _ in range(SPOKEN_MS // 20):
            assert all([robot.speak(voiced=True) for robot in robots])
            await room.run(20 * MS)
        for robot in robots:
            robot.stop()
        for robot in robots:
            await room.finish(robot)
            check_reply(robot)
        assert robots[0].sid != robots[1].sid


async def test_manual_capture_waits_for_the_button(
    loopback_tls: Tls, monkeypatch: pytest.MonkeyPatch
) -> None:
    async with lab(loopback_tls, monkeypatch) as room:
        robot = room.robot()
        await room.connect(robot)
        robot.listen("manual")
        await room.say(robot)
        await room.say(robot, 5_000, voiced=False)
        assert capture(robot) and robot.flow == ["hello_ack"]
        robot.stop()
        await room.finish(robot)
        assert robot.last("turn_end")["next"] == "idle"
        check_reply(robot)
