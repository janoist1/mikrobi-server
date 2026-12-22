"""The automatic half of PR-023: one scripted Hungarian conversation, twice, with equal results.

Greeting, two exchanges with an automatic follow-up, a manual stop, a cancel, a retry, a provider
timeout and the sleep phrase, in one session of the real robot with the real server.
"""

import asyncio
import json
from collections.abc import Callable
from copy import deepcopy
from dataclasses import dataclass
from typing import Any

import pytest
import pytest_asyncio

from tests.integration.interop.firmware import ROOT, Build
from tests.integration.interop.relay import SenderRules, relaying
from tests.integration.interop.rig import Run, serving, talk
from tests.integration.interop.scripted import LONG, SHORT, played

SET = "tests.evidence.w1-dialogue.doubles:conversation"
REPORT = ROOT / "build/gate-evidence/w1-dialogue.json"
GREETING, FAREWELL = "Szia!", "Rendben, szia!"
ANSWERS = [GREETING, SHORT, LONG, SHORT, FAREWELL]
# An opener that is not out yet would be withdrawn with its session.
STOP = ("wait listening", "sleep 200", "cancel", "wait idle")
STEPS = (
    *("wait online", "greet", "wait playing"),
    *("wait listening", "say c3", "wait playing"),  # The robot listens again on its own.
    *("wait listening", "say c31", "wait playing", *STOP),  # A stop while it listens.
    *("talk c31", "sleep 600", "finish", "wait playing", "sleep 200", "cancel", "wait idle"),
    *("talk c3", "wait playing", *STOP),
    *("talk c3", "wait idle"),  # The recognition never answers.
    *("talk c3", "wait idle", "quit"),
)
EXPECTED = {
    "exit_code": 0,
    "sessions": 1,
    "turns_broken": 1,  # The provider timeout. No user asked for that end.
    "steps_ignored": 0,
    "underruns": 0,
    "capture_gaps": 0,
}
COUNTS = EXPECTED.keys() | {
    *("turns_completed", "turns_empty", "turns_failed", "cancels", "cancels_settled"),
    *("peer_cancels", "transcripts", "replies_sounded", "uploads", "steps_done"),
}
# These depend on when a pass of the robot or a cancel falls, not on what was said.
TIMED = {"mute", "listen_stop", "listen_closed", "listen_open"}


@dataclass(frozen=True)
class Evidence:
    run: Run
    log: list[tuple[str, dict[str, Any]]]
    ack: dict[str, Any]
    files: tuple[set[str], set[str]]
    """In the private directory of the server, before and after the conversation."""

    def sent(self, sender: str, kind: str) -> list[dict[str, Any]]:
        return [m for who, m in self.log if who == sender and m["type"] == kind]


def ordered(run: Run) -> list[tuple[str, int, int, int]]:
    """What happened, in order, without the times and without the sampled face."""
    return [
        (e["name"], e["turn"], e["stream"], 0 if e["name"] in TIMED else e["value"])
        for e in run.events
        if not e["name"].startswith("eyes_")
    ]


def judge(evidence: Evidence) -> None:
    """The whole conversation, as the robot reports it and as the wire shows it."""
    found = {name: evidence.run.report[name] for name in EXPECTED}
    assert found == EXPECTED, evidence.run.names
    rules = {side: SenderRules(side) for side in "DS"}
    for sender, message in evidence.log:
        rules[sender].check(message, 320 if sender == "D" else 480)
    ends = [m["samples"] for m in evidence.sent("S", "media_end")]
    assert ends == [played(text) for text in ANSWERS], "not the whole answers"
    drained = [e["value"] for e in evidence.run.events if e["name"] == "drained"]
    assert drained == ends, "the robot did not play them to the end"


async def converse(sim: Build) -> Evidence:
    async with serving(SET, households=1) as server, relaying(server) as relay:
        before = {path.name for path in server.root.iterdir()}
        run = await talk(sim.sim, relay, STEPS)
        (call,) = relay.calls
        after = {path.name for path in server.root.iterdir()}
        root = server.root
    assert not root.exists()
    return Evidence(run, call.log, call.ack, (before, after))


# asyncio.run() would drop the loop that the plugin keeps for the tests after these.
@pytest_asyncio.fixture(scope="module", loop_scope="module")
async def runs(sim: Build) -> list[Evidence]:
    async with asyncio.TaskGroup() as group:
        pair = [group.create_task(converse(sim)) for _ in range(2)]
    return [task.result() for task in pair]


def test_whole_conversation_twice_with_equal_results(runs: list[Evidence]) -> None:
    for run in runs:
        judge(run)
    first, second = runs
    assert ordered(first.run) == ordered(second.run)
    # The played samples and their digest cover the part that was heard before the cancel, and
    # that depends on the moment. The whole answers are compared by judge().
    record = [
        {name: run.run.report[name] for name in sorted(COUNTS)}
        | {"played_whole": sum(e["value"] for e in run.run.events if e["name"] == "drained")}
        for run in runs
    ]
    assert record[0] == record[1]
    REPORT.parent.mkdir(parents=True, exist_ok=True)
    REPORT.write_text(json.dumps({"runs": 2, "cost_eur": 0} | record[0], indent=2) + "\n")


def test_what_each_turn_did(runs: list[Evidence]) -> None:
    run = runs[0]
    opened = [m["origin"] for m in run.sent("D", "listen_open")]
    assert opened[:3] == ["resume"] * 3, "the robot listens again without a button"
    outcomes = [(m["turn"], m["outcome"], m["next"]) for m in run.sent("S", "turn_end")]
    assert outcomes == [
        (1, "ok", "listen"),
        (2, "ok", "listen"),
        (3, "ok", "listen"),
        (6, "ok", "listen"),
        (9, "ok", "sleep"),
    ]
    assert [m["turn"] for m in run.sent("D", "cancel")] == [4, 5, 7]
    assert [m["turn"] for m in run.sent("S", "cancelled")] == [4, 5, 7]
    assert [(m["turn"], m["reason"]) for m in run.sent("S", "cancel")] == [(8, "timeout")]
    stops = [m["turn"] for m in run.sent("D", "listen_close")]
    assert stops == [5], "the button ends the upload of the fifth turn"


def test_no_tool_and_no_household_state(runs: list[Evidence]) -> None:
    for run in runs:
        assert not {"tools", "jobs", "schedule", "bag", "vision"} & set(run.ack["caps"])
        kinds = {m["type"] for _, m in run.log}
        assert not kinds & {"capabilities", "result", "command"}
        assert run.files[0] == run.files[1] == {"ca.crt", "server.key", "h1d1"}


def truncated(run: Evidence) -> None:
    """The last frame of the second answer is missing, and both sides agree about it."""
    end = run.sent("S", "media_end")[2]
    end["samples"] -= 480
    drained = [e for e in run.run.events if e["name"] == "drained"][2]
    drained["value"] -= 480
    media = [i for i, (who, m) in enumerate(run.log) if (who, m["type"]) == ("S", "media")]
    last = max(i for i in media if run.log[i][1]["stream"] == end["stream"])
    del run.log[last]
    end["packets"] -= 1


def stale(run: Evidence) -> None:
    """One more packet of the cancelled answer comes after the acknowledgement."""
    at = next(i for i, (_, m) in enumerate(run.log) if m["type"] == "cancelled" and m["turn"] == 5)
    tail = next(m for who, m in reversed(run.log[:at]) if (who, m["type"]) == ("S", "media"))
    run.log.insert(at + 1, ("S", tail | {"seq": tail["seq"] + 1, "sample": tail["sample"] + 480}))


@pytest.mark.parametrize("seed,reason", [(truncated, "whole answers"), (stale, "stale media")])
def test_a_seeded_fault_is_found(
    runs: list[Evidence], seed: Callable[[Evidence], None], reason: str
) -> None:
    broken = deepcopy(runs[0])
    judge(broken)
    seed(broken)
    with pytest.raises(AssertionError, match=reason):
        judge(broken)
