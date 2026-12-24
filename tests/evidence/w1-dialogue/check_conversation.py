"""The automatic half of PR-023: one scripted Hungarian conversation, twice, with equal results.

Greeting, two exchanges with an automatic follow-up, a manual stop, a cancel, a retry, a provider
timeout and the sleep phrase, in one session of the real robot with the real server.
"""

import asyncio
import json
import wave
from collections.abc import Callable
from copy import deepcopy
from dataclasses import dataclass
from hashlib import sha256
from importlib import import_module
from pathlib import Path
from typing import Any

import pytest
import pytest_asyncio

from mikrobi.language.hu.replies import CALLED
from mikrobi.providers.asr.ports import Event, Kind
from tests.integration.interop.firmware import ROOT, Build
from tests.integration.interop.relay import SenderRules, relaying
from tests.integration.interop.rig import Run, serving, talk
from tests.integration.interop.scripted import LONG, SHORT, played, write_clip

DOUBLES = "tests.evidence.w1-dialogue.doubles"
SET = f"{DOUBLES}:conversation"
REPORT = ROOT / "build/gate-evidence/w1-dialogue.json"
GREETING, FAREWELL = CALLED[0], "Rendben, szia!"
ANSWERS = [GREETING, SHORT, LONG, SHORT, FAREWELL]
# An opener that is not out yet would be withdrawn with its session.
STOP = ("wait listening", "sleep 200", "cancel", "wait idle")
STEPS = (
    *("wait online", "greet", "wait playing"),
    *("wait listening", "say c3", "wait playing"),  # The robot listens again on its own.
    *("wait listening", "say c31", "wait playing", *STOP),  # A stop while it listens.
    *("talk c31", "sleep 600", "finish", "wait playing", "sleep 200", "cancel", "wait idle"),
    # Speech in the acoustic tail of the cancelled answer would be lost.
    *("talk", "wait listening", "say c3", "wait playing", *STOP),
    *("talk c3", "wait idle"),  # The recognition never answers.
    *("talk c3", "wait idle", "quit"),
)
# No cancel, so the robot's own digest covers every sample of these answers.
UNCUT = (
    *("wait online", "greet", "wait playing", "wait listening", "say c3", "wait playing"),
    *("wait listening", "say c31", "wait playing", "wait listening", "quit"),
)
IN_DEVICE = 4_800  # 200 ms.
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
TIMED |= {"speech_peak", "speech_rms", "speech_clips"}  # The level up to that moment.


@dataclass(frozen=True)
class Evidence:
    run: Run
    log: list[tuple[str, dict[str, Any]]]
    ack: dict[str, Any]
    files: tuple[set[str], set[str]]
    """In the private directory of the server, before and after the conversation."""

    def sent(self, sender: str, kind: str) -> list[dict[str, Any]]:
        return [m for who, m in self.log if who == sender and m["type"] == kind]

    def answers(self) -> list[str]:
        """A digest of the audio of each whole answer, as it left the server."""
        found = {m["stream"]: sha256() for m in self.sent("S", "media_end")}
        for m in self.sent("S", "media"):
            if m["stream"] in found:
                found[m["stream"]].update(bytes.fromhex(m["payload"]))
        return [digest.hexdigest() for digest in found.values()]


def total(run: Run, *names: str) -> int:
    return sum(e["value"] for e in run.events if e["name"] in names)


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
    # With what was heard before the cancel. The device still plays what it had by then.
    more = evidence.run.report["played_samples"] - total(evidence.run, "drained", "mute")
    assert 0 <= more <= IN_DEVICE, "not what the robot played"


def compare(first: Evidence, second: Evidence) -> None:
    assert ordered(first.run) == ordered(second.run)
    assert first.answers() == second.answers(), "not the same audio"


def compare_played(first: Run, second: Run) -> None:
    """The robot's own count and digest of all it played."""
    whole = played(GREETING, SHORT, LONG)
    for run in (first, second):
        assert run.report["played_samples"] == whole
    assert first.report["played_digest"] == second.report["played_digest"], "not the same samples"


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
    compare(*runs)
    # The robot's digest also covers what was heard before a cancel, and that depends on the
    # moment. test_equal_played_samples() compares it in a run without a cancel.
    record = [
        {name: run.run.report[name] for name in sorted(COUNTS)}
        | {"played_whole": total(run.run, "drained")}
        for run in runs
    ]
    assert record[0] == record[1]
    REPORT.parent.mkdir(parents=True, exist_ok=True)
    REPORT.write_text(json.dumps({"runs": 2, "cost_eur": 0} | record[0], indent=2) + "\n")


async def once(sim: Build, steps: tuple[str, ...], *flags: str) -> Run:
    async with serving(SET, households=1) as server:
        return await talk(sim.sim, server, steps, *flags)


@pytest.mark.asyncio
async def test_equal_played_samples(sim: Build) -> None:
    first, second = await asyncio.gather(once(sim, UNCUT), once(sim, UNCUT))
    compare_played(first, second)
    second.report["played_digest"] = "0" * 16
    with pytest.raises(AssertionError, match="not the same samples"):
        compare_played(first, second)


@pytest.mark.asyncio
@pytest.mark.parametrize("clip,understood", [("c3", 1), ("c31", 0)])
async def test_the_wrong_question_is_not_understood(sim: Build, clip: str, understood: int) -> None:
    """Through both real processes. The first turn of the set waits for c3."""
    steps = ("wait online", f"talk {clip}", "wait idle", "quit")
    run = await once(sim, steps, "--no-follow")
    found = [run.report[name] for name in ("transcripts", "turns_completed", "turns_empty")]
    assert found == [understood, understood, 1 - understood]


async def recognized(pcm: bytes, fixture: int, *, cut: bool = False) -> bool:
    """Fed in packets of 20 ms, with silence around it as from the robot."""
    events: list[Event] = []
    listener = import_module(DOUBLES).Listener("text", fixture, cut=cut)
    await listener.begin((), events.append)
    whole = bytes(6_400) + pcm + bytes(6_400)
    for at in range(0, len(whole), 640):
        await listener.write(whole[at : at + 640])
    await listener.end()
    assert events[-1].kind is Kind.ENDED
    return len(events) == 2 and events[0].text == "text"


@pytest.mark.asyncio
async def test_the_recognizer_double_knows_its_clip(tmp_path: Path) -> None:
    clips = {}
    for fixture in (3, 31):
        with wave.open(str(write_clip(tmp_path / f"{fixture}.wav", fixture))) as file:
            clips[fixture] = file.readframes(file.getnframes())
    assert await recognized(clips[3], 3) and await recognized(clips[31], 31)
    assert await recognized(clips[31][: 600 * 32], 31, cut=True)
    silent = bytes(len(clips[31]))
    middle = len(clips[31]) // 2
    broken = clips[31][:middle] + clips[31][: len(clips[31]) - middle]
    for wrong in (silent, b"", clips[3], broken, clips[31][: 600 * 32]):
        assert not await recognized(wrong, 31)
    for wrong in (silent, b"", clips[3]):
        assert not await recognized(wrong, 31, cut=True)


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
        assert not {"jobs", "schedule", "bag", "vision"} & set(run.ack["caps"])
        # A robot with FW-027 is asked for its state when it connects, and for nothing else.
        assert {m["name"] for m in run.sent("S", "call")} <= {"status"}
        assert "command" not in {m["type"] for _, m in run.log}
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


def test_other_audio_or_another_count_is_found(runs: list[Evidence]) -> None:
    first, second = runs[0], deepcopy(runs[1])
    compare(first, second)
    end = second.sent("S", "media_end")[1]
    packet = next(m for m in second.sent("S", "media") if m["stream"] == end["stream"])
    packet["payload"] = packet["payload"][:-2] + ("00" if packet["payload"][-2:] != "00" else "01")
    with pytest.raises(AssertionError, match="not the same audio"):
        compare(first, second)
    second.run.report["played_samples"] = 0
    with pytest.raises(AssertionError, match="what the robot played"):
        judge(second)


@pytest.mark.parametrize("seed,reason", [(truncated, "whole answers"), (stale, "stale media")])
def test_a_seeded_fault_is_found(
    runs: list[Evidence], seed: Callable[[Evidence], None], reason: str
) -> None:
    broken = deepcopy(runs[0])
    judge(broken)
    seed(broken)
    with pytest.raises(AssertionError, match=reason):
        judge(broken)
