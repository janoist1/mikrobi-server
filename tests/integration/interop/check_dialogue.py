"""Whole conversations of the C++ robot with the Python server, in every audio profile."""

import asyncio

import pytest

from tests.integration.interop.delivery import check_underruns, once_more
from tests.integration.interop.firmware import Build
from tests.integration.interop.relay import Call, relaying
from tests.integration.interop.rig import Run, serving, talk
from tests.integration.interop.scripted import LONG, OWN, SHORT, played, question

pytestmark = pytest.mark.asyncio

GREETING = "Szia!"
VARIED = "tests.integration.interop.scripted:varied"
# What the robot offers up and down, and what the server has to select. 40 ms is optional in the
# contract and this server does not have it, so the next offer counts.
PROFILES = [
    ("20,60", "20,60", (20, 20)),
    ("60,20", "60,20", (60, 60)),
    ("20", "60", (20, 60)),
    ("40,60", "40,20", (60, 20)),
]
BESIDE = {"media", "call"}  # The state read of a robot that has tools comes beside the turns.
EMPTY, SPOKEN = ["listen_close", "turn_end"], ["transcript", "reply_begin", "media_begin"]
REPLY = ["reply_begin", "media_begin", "media_end", "turn_end"]


def check_counts(run: Run, call: Call) -> None:
    """Both programs and the observer between them counted the same packets and samples."""
    up, down = call.sent("D", "media"), call.sent("S", "media")
    # The robot counts a packet when it queues it. After the server's close it withdraws the rest.
    assert run.report["packets_up"] >= len(up) > 0
    assert run.report["packets_down"] == len(down)
    ends = call.sent("S", "media_end")
    assert run.report["played_samples"] == sum(m["samples"] for m in ends)
    assert run.report["capture_gaps"] == 0
    check_underruns(run, call)
    assert call.sent("S", "error") == call.sent("D", "error") == []
    assert set(call.closes.values()) == {1000}


@once_more
async def test_dialogue_in_every_profile(sim: Build) -> None:
    """A greeting, a short, a long and an empty turn. Four households at the same time, and each
    robot shows and plays the texts of its own."""
    steps = ["wait online", "greet", "wait playing", "wait idle"]
    for clip in ("c3", "c31", "c3"):
        steps += [f"talk {clip}", "wait idle"]
    async with serving(VARIED) as server, relaying(server) as relay:
        runs = await asyncio.gather(
            *(
                talk(sim.sim, relay, [*steps, "quit"], *flags(up, down), robot=robot)
                for robot, (up, down, _) in enumerate(PROFILES)
            )
        )
        calls = {(call.ack["up"], call.ack["down"]): call for call in relay.calls}
        assert len(relay.calls) == len(calls) == len(PROFILES), "a connection too many"
        assert len({call.ack["sid"] for call in relay.calls}) == len(PROFILES)
    for run, (_, _, selected), own in zip(runs, PROFILES, OWN, strict=True):
        call = calls[selected]
        run.check(
            sessions=1,
            turns_completed=3,
            turns_empty=1,
            transcripts=2,
            replies_sounded=3,
            played_samples=played(GREETING, SHORT, own, LONG, own),
        )
        check_counts(run, call)
        ends = [m["samples"] for m in call.sent("S", "media_end")]
        assert ends == [played(GREETING), played(SHORT, own), played(LONG, own)]
        texts = [m["text"] for m in call.sent("S", "transcript")]
        assert texts == [f"{question(3)} {own}", f"{question(31)} {own}"]
        flow = [m["type"] for who, m in call.log if who == "S" and m["type"] not in BESIDE]
        answered = ["listen_close", "transcript", *REPLY]
        assert flow == ["hello_ack", *REPLY, *answered, *answered, *EMPTY]


def flags(up: str, down: str) -> tuple[str, ...]:
    return "--no-follow", "--up-ms", up, "--down-ms", down


async def test_manual_capture_with_padded_ends(sim: Build) -> None:
    """The button ends the upload anywhere in a frame of 60 ms. The capture has blocks of 10 ms."""

    async def press(robot: int) -> Run:
        steps = ("wait online", "talk c3", f"sleep {600 + 10 * robot}", "finish", "wait idle")
        up_60 = ("--up-ms", "60", "--down-ms", "60", "--no-follow", "--manual")
        return await talk(sim.sim, relay, [*steps, "quit"], *up_60, robot=robot)

    async with serving() as server, relaying(server) as relay:
        runs = await asyncio.gather(*map(press, range(4)))
        for run in runs:
            run.check(turns_completed=1, uploads=1)
        # Four robots decode the same reply with the same codec.
        assert len({run.report["played_digest"] for run in runs}) == 1
        padded = {"D": 0, "S": 0}
        for call in relay.calls:
            (close,) = call.sent("D", "listen_close")
            assert close["packets"] == len(call.sent("D", "media")) > 0
            for side in padded:
                padded[side] += sum(m["final"] for m in call.sent(side, "media"))
    # Six block positions per frame, so at least three of the four ends are inside one.
    assert padded["D"] >= 2 and padded["S"] == 4


async def test_automatic_follow_up(sim: Build) -> None:
    """The server advises to listen again, and the robot does so without a button."""
    steps = ("wait online", "talk c3", "wait playing", "wait listening", "say c31", "wait playing")
    async with serving(VARIED) as server, relaying(server) as relay:
        run = await talk(sim.sim, relay, [*steps, "cancel", "wait idle", "quit"])
        (call,) = relay.calls
        first, second = call.sent("D", "listen_open")[:2]
        assert (first["turn"], second["turn"]) == (1, 2)
        assert (first["origin"], second["origin"]) == ("button", "resume")
    run.check(turns_completed=1, cancels=1, cancels_settled=1, transcripts=2)
