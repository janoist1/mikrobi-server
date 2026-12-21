"""PR-001 statistics can describe a partial block. A passing verdict requires all evidence."""

import json
from pathlib import Path

import pytest

from tests.pr_002.test_compare import AUDIBLE, UPLINK, trace
from tools.compare.__main__ import main
from tools.compare.join import join
from tools.compare.report import report
from tools.metrics.contract import JsonObject


def answers(count: int = 20) -> dict[str, list[JsonObject]]:
    sources = {}
    for clock in ("device", "server", "recorder"):
        rows = [
            trace(clock, i, planned_reply_class="non_tool", counters={"clipped_prefixes": 0})
            for i in range(1, count + 1)
        ]
        if clock == "recorder":
            for row in rows:
                row["markers"][clock]["recorder_first_audible_answer"] = 1000021
        sources[clock] = rows
    return sources


def score(sources: dict[str, list[JsonObject]]) -> JsonObject:
    result = report(join(sources["device"], sources["server"], sources["recorder"]), [AUDIBLE])
    row: JsonObject = result["pooled"]["warm/wake"][0]["intervals"][AUDIBLE]
    return row


def uplink(sources: dict[str, list[JsonObject]]) -> JsonObject:
    result = report(join(sources["device"], sources["server"], sources["recorder"]), [UPLINK])
    row: JsonObject = result["pooled"]["warm/wake"][0]["intervals"][UPLINK]
    return row


@pytest.mark.parametrize("explicit", [False, True])
@pytest.mark.parametrize("planned_count", [0, 20, 25])
def test_unclassified_failures_in_block(
    tmp_path: Path, capsys: pytest.CaptureFixture[str], explicit: bool, planned_count: int
) -> None:
    sources = answers(25)
    for clock, rows in sources.items():
        for row in rows[planned_count:]:
            del row["planned_reply_class"]
        for row in rows[20:]:
            row.update(reply_class="unknown", outcome="failed")
            if clock == "recorder":
                row["markers"][clock]["recorder_first_audible_answer"] = None
        (tmp_path / clock).write_text(json.dumps(rows))
    args = [
        "report",
        str(tmp_path / "device"),
        "--server",
        str(tmp_path / "server"),
        "--acoustic",
        str(tmp_path / "recorder"),
    ]
    if explicit:
        args += ["--interval", AUDIBLE]
    assert main(args) == (3 if explicit and planned_count < 25 else 0)
    result = json.loads(capsys.readouterr().out)
    pooled = result["pooled"]["warm/wake"][0]["intervals"][AUDIBLE]
    assert pooled["observed"] == 20 and pooled["median_us"] == 1000000
    assert pooled["attempts"] == (25 if planned_count == 25 else 20)
    assert pooled["failed"] == (5 if planned_count == 25 else 0)
    assert pooled["gate_pass"] == (0 if planned_count == 25 else None)
    assert pooled["unplanned_attempts"] == 25 - planned_count
    assert pooled["unplanned_exclusions"] == (0 if planned_count == 25 else 5)


def test_unplanned_confirmed_turn_blocks_only_its_block() -> None:
    sources = answers(21)
    for rows in sources.values():
        del rows[-1]["planned_reply_class"]
    row = score(sources)
    assert row["attempts"] == 21 and row["gate_pass"] is None
    assert row["unplanned_attempts"] == 1 and row["unplanned_exclusions"] == 0
    for rows in sources.values():
        rows[-1]["environment"]["block"] = 2
    assert score(sources)["gate_pass"] == 1


@pytest.mark.parametrize("clock", ["device", "server", "recorder"])
@pytest.mark.parametrize("counter", [{}, {"clipped_prefixes": None}, {"clipped_prefixes": 1}])
def test_clipping_evidence_by_source(clock: str, counter: JsonObject) -> None:
    sources = answers()
    sources[clock][-1]["counters"] = counter
    scored = score(sources)
    assert scored["observed"] == 20
    assert scored["gate_pass"] == (0 if counter.get("clipped_prefixes") else None)
    assert scored["unknown_clipping"] == int(not counter.get("clipped_prefixes"))


def test_cancelled_answer_fails_even_with_timing() -> None:
    sources = answers()
    sources["server"][0]["outcome"] = "cancelled"
    scored = score(sources)
    assert scored["observed"] == 20 and scored["failed"] == 0
    assert scored["gate_pass"] == 0


def test_m0_relative_limit_remains_open() -> None:
    devices = [trace("device", i, origin="resume", cohort="automatic_resume") for i in range(1, 21)]
    for device in devices:
        device["markers"]["device"]["device_listen_started"] = 200001
    name = "resume_to_first_uplink"
    result = report(join(devices, [], []), [name])
    scored = result["pooled"]["automatic_resume/resume"][0]["intervals"][name]
    assert scored["observed"] == 20 and scored["median_us"] == 90000
    assert scored["gate_pass"] is None
    assert scored["unresolved_limits"] == 1


def test_mixed_settings_original_index(tmp_path: Path, capsys: pytest.CaptureFixture[str]) -> None:
    devices = [trace("device", i) for i in range(1, 4)]
    for device in devices[:2]:
        device["environment"]["fixture_id"] = 4
    devices[2]["environment"]["load"] = "mixed"
    path = tmp_path / "device.json"
    path.write_text(json.dumps(devices))
    assert main(["report", str(path), "--interval", UPLINK]) == 2
    assert json.loads(capsys.readouterr().err) == {"error": 3, "source": 1, "index": 3}


def test_clipping_counts_turns_and_ignores_unmatched_sources() -> None:
    sources = answers()
    for rows in sources.values():
        rows[0]["counters"]["clipped_prefixes"] = 2
        rows[1]["counters"]["clipped_prefixes"] = None
    sources["server"].append(trace("server", 21, counters={"clipped_prefixes": 1}))
    row = score(sources)
    assert row["clipped_attempts"] == row["unknown_clipping"] == 1
    assert row["gate_pass"] is None


def test_unplanned_turn_also_holds_visual_cue_gate_open() -> None:
    sources = answers()
    for rows in sources.values():
        del rows[-1]["planned_reply_class"]
    for row in sources["recorder"]:
        row["markers"]["recorder"].update(
            recorder_authoritative_endpoint_received=1, recorder_panel_heard_you=50001
        )
    name = "endpoint_receipt_to_visible_heard_you_cue"
    result = report(join(sources["device"], [], sources["recorder"]), [name])
    cue = result["pooled"]["warm/wake"][0]["intervals"][name]
    assert cue["median_us"] == 50000 and cue["unplanned_attempts"] == 1
    assert cue["gate_pass"] is None


@pytest.mark.parametrize(
    ("case", "records", "attempts"), [("mismatched", 1, 1), ("extra", 1, 0), ("repeated", 2, 1)]
)
def test_failure_outside_the_join_holds_the_verdict_open(
    case: str, records: int, attempts: int
) -> None:
    sources = answers()
    assert score(sources)["gate_pass"] == 1
    rows = sources["server"]
    if case == "mismatched":
        rows[0].update(sequence=rows[0]["sequence"] + 100, outcome="failed")
    elif case == "extra":
        rows.append(trace("server", 21, planned_reply_class="non_tool", outcome="failed"))
    else:
        rows.append(rows[0] | {"outcome": "failed"})
    row = score(sources)
    assert row["observed"] == 20 and row["failed"] == 0
    assert (row["unjoined_records"], row["unjoined_attempts"]) == (records, attempts)
    assert row["gate_pass"] is None


@pytest.mark.parametrize("clock", ["server", "recorder"])
def test_incomplete_source_holds_the_verdict_open(clock: str) -> None:
    sources = answers(21)
    del sources[clock][-1]
    # The device alone observes this interval, so only the gap itself can hold it open.
    row = uplink(sources)
    assert row["observed"] == 21 and row["gate_pass"] is None
    assert row["unjoined_attempts"] == 1


def test_attempt_missing_from_both_sources_counts_once() -> None:
    sources = answers(21)
    del sources["server"][-1], sources["recorder"][-1]
    row = uplink(sources)
    assert row["unjoined_attempts"] == 1 and row["gate_pass"] is None


@pytest.mark.parametrize("option", ["--server", "--acoustic"])
def test_named_source_without_records_is_rejected(
    tmp_path: Path, capsys: pytest.CaptureFixture[str], option: str
) -> None:
    device, empty = tmp_path / "device", tmp_path / "empty"
    device.write_text(json.dumps(answers()["device"]))
    empty.write_text("[]")
    args = ["report", str(device), "--interval", UPLINK]
    assert main(args) == 0
    capsys.readouterr()
    assert main([*args, option, str(empty)]) == 2
    out = capsys.readouterr()
    assert out.out == "" and json.loads(out.err) == {"error": 2, "source": 0, "index": 0}


def test_answer_gate_needs_the_server_file() -> None:
    sources = answers()
    sources["server"] = []
    row = score(sources)
    assert row["observed"] == 20 and row["unjoined_attempts"] == 0
    assert row["absent_server"] == 1 and row["gate_pass"] is None
