"""One damaged, foreign or outdated message. The receiver refuses it as the contract says.

Every case disturbs the first question. A second question then has to work, on the same session
or on a new one, and only its reply is heard to the end.
"""

import asyncio
from collections.abc import Sequence
from dataclasses import dataclass, replace

import pytest

from addon.v1.providers import ANSWER
from tests.integration.interop.disturb import (
    Change,
    Once,
    cut,
    dropped,
    fields,
    grown,
    patched,
    repeated,
    shifted,
    text,
)
from tests.integration.interop.firmware import Build
from tests.integration.interop.relay import Call, relaying
from tests.integration.interop.rig import DENIED, Run, Server, serving, talk
from tests.integration.interop.scripted import played

pytestmark = pytest.mark.asyncio

STEPS = ("wait online", "talk c3", "wait idle", "wait online", "sleep 100", "talk c3", "wait idle")
OTHER = {"D": "S", "S": "D"}
# Changes of a media message, with the code and the close number of the refusal.
MEDIA: dict[str, tuple[Change, str, int]] = {
    "version": (patched(0, 2), "invalid_media", 1002),
    "flags": (patched(1, 2), "invalid_media", 1002),
    "reserved": (patched(2, 1), "invalid_media", 1002),
    "header": (cut(15), "invalid_media", 1002),
    "empty": (cut(16), "invalid_media", 1002),
    "stereo": (patched(16, 0x4C), "invalid_media", 1002),
    "duration": (patched(16, 0x58), "invalid_media", 1002),
    "unknown stream": (shifted(4, 2), "invalid_media", 1002),
    "size": (grown(16 + 513), "too_large", 1009),
}
GAPS: dict[str, Change] = {"lost": dropped, "seq": shifted(8, 1), "sample": shifted(12, 1)}
CONTROL: dict[str, tuple[Change, str, int]] = {
    "json": (text(b'{"type":'), "invalid_control", 1002),
    "twice": (text(b'{"type":"cancel","type":"cancel"}'), "invalid_control", 1002),
    "encoding": (text(b'{"type":"\xff"}'), "invalid_control", 1007),
    "kind": (fields(type="listen_start"), "invalid_control", 1002),
    "session": (fields(sid="f" * 32), "invalid_control", 1002),
    "future turn": (fields(turn=9), "invalid_control", 1002),
}
# The robot is quiet when a transcript arrives, so its close always finds an empty writer.
TARGETS = {"D": "listen_open", "S": "transcript"}


@dataclass(frozen=True)
class Case:
    name: str
    plan: Once
    code: str
    close: int


def fatal_cases(sender: str) -> list[Case]:
    media = [
        Case(f"{sender} media {name}", Once(sender, "media", change, 5), code, close)
        for name, (change, code, close) in MEDIA.items()
    ]
    control = [
        Case(f"{sender} control {name}", Once(sender, TARGETS[sender], change), code, close)
        for name, (change, code, close) in CONTROL.items()
    ]
    return media + control


FATAL = [*fatal_cases("D"), *fatal_cases("S")]


async def disturb(
    build: Build, server: Server, plan: Once, robot: int, steps: Sequence[str] = STEPS
) -> tuple[Run, list[Call]]:
    async with relaying(server, plan) as relay:
        run = await talk(build.sim, relay, [*steps, "quit"], "--no-follow", robot=robot)
        assert plan.done, "nothing was disturbed"
        return run, relay.calls


def closed(call: Call, receiver: str, close: int, *, quiet: bool) -> bool:
    """The robot closes its socket with a reset. While the server still sends, that can overtake
    the close frame, so then a missing number is no fault here. A wrong one always is."""
    found = call.closes.get(receiver)
    return found == close or (found is None and receiver == "D" and not quiet)


async def check_fatal(build: Build, server: Server, case: Case, robot: int) -> None:
    receiver, quiet = OTHER[case.plan.sender], case.plan.kind != "media"
    run, calls = await disturb(build, server, replace(case.plan), robot)
    if receiver == "D" and quiet and "D" not in calls[0].closes:
        # Even then the reset is faster in a few of a hundred runs. Never sent, it is missing twice.
        # Only the number may be missing: everything else has to hold in this run too.
        check_broken(run, calls, case)
        run, calls = await disturb(build, server, replace(case.plan), robot)
    assert closed(calls[0], receiver, case.close, quiet=quiet), case.name
    if receiver == "S":  # ERR-1: the number is normative. This robot sends no message with it.
        assert [m["code"] for m in calls[0].sent("S", "error")] == [case.code], case.name
    check_broken(run, calls, case)


def check_broken(run: Run, calls: list[Call], case: Case) -> None:
    """The broken turn has no result, and the next connection works."""
    assert calls[0].sent("S", "turn_end") == [], case.name
    assert run.report["turns_broken"] == 1, case.name
    if case.plan.sender == "S" and case.close != 1002:
        # FW-017 leaves open whether 1007 and 1009 deny the server for good.
        assert run.code == DENIED or run.report["turns_completed"] == 1, case.name
        return
    run.check(turns_broken=1, turns_completed=1, sessions=2, resumed=1, disconnects=1)
    assert len(calls) == 2 and calls[0].ack["sid"] != calls[1].ack["sid"]
    (end,) = calls[1].sent("S", "media_end")
    assert end["samples"] == played(ANSWER), case.name


@pytest.mark.parametrize("group", range(0, len(FATAL), 4))
async def test_a_broken_message_ends_the_session(sim: Build, group: int) -> None:
    async with serving() as server:
        await asyncio.gather(
            *(
                check_fatal(sim, server, case, robot)
                for robot, case in enumerate(FATAL[group : group + 4])
            )
        )


async def check_gap(build: Build, server: Server, sender: str, name: str, robot: int) -> None:
    receiver, plan = OTHER[sender], Once(sender, "media", GAPS[name], 5)
    run, (call,) = await disturb(build, server, plan, robot)
    (cancel,) = call.sent(receiver, "cancel")
    assert (cancel["turn"], cancel["reason"]) == (1, "media_gap")
    (cancelled,) = call.sent(sender, "cancelled")
    assert cancelled["turn"] == 1
    run.check(turns_broken=1, turns_completed=1, sessions=1, transport_aborts=0)
    assert run.report["cancels" if receiver == "D" else "peer_cancels"] == 1


@pytest.mark.parametrize("sender", "DS")
async def test_a_gap_cancels_the_turn_and_keeps_the_session(sim: Build, sender: str) -> None:
    async with serving() as server:
        await asyncio.gather(
            *(check_gap(sim, server, sender, name, robot) for robot, name in enumerate(GAPS))
        )


async def test_retired_ids(sim: Build) -> None:
    """Late media of the first turn is dropped unheard. An old opener is no crossing but fatal."""
    late_up = Once("D", "listen_open", repeated("D", "media"), 1)
    late_down = Once("S", "media_begin", repeated("S", "media"), 1)
    reopened = Once("D", "listen_open", repeated("D", "listen_open"), 1)
    begun = Once("S", "media_begin", repeated("S", "media_begin"), 1)
    async with serving() as server:
        results = await asyncio.gather(
            *(
                disturb(sim, server, plan, robot)
                for robot, plan in enumerate((late_up, late_down, reopened, begun))
            )
        )
    for run, _ in results[:2]:
        run.check(turns_completed=2, sessions=1, played_samples=2 * played(ANSWER), underruns=0)
    for (run, calls), receiver in zip(results[2:], "SD", strict=True):
        assert closed(calls[0], receiver, 1002, quiet=False)
        run.check(turns_completed=1, turns_broken=1)
