"""PR-002 rows, counts that disqualify a candidate, and fast-path turns kept apart."""

import json
from dataclasses import replace
from pathlib import Path
from typing import Any

import pytest

from mikrobi.media.endpoint.decide import Policy
from mikrobi.providers.gateway.stream import ATTEMPT_UNITS
from tests.perf.reply.bench import EXACT, candidate, medians, pooled, run, summary
from tools.bench.reply import __main__ as cli
from tools.bench.reply import report as reporting
from tools.bench.reply.config import (
    HERE,
    Answer,
    Attempt,
    Call,
    Candidate,
    load_candidates,
    load_requests,
)
from tools.bench.reply.report import markdown, records
from tools.bench.reply.turn import Budget, run_candidate
from tools.compare.join import CORPUS, RecordError, join
from tools.compare.report import report

LIGHT_ON = Answer("Felkapcsoltam.", Call("set_light", {"on": True}))


def test_labels_cover_every_spoken_request_of_the_corpus() -> None:
    skipped = {"wake_phrase", "negative"}
    spoken = {f["id"] for f in CORPUS["fixtures"] if f["cohort"] not in skipped}
    assert {r.fixture for r in load_requests().requests} == spoken


def test_shipped_candidates_change_one_switch_and_qualify() -> None:
    reference, *others = load_candidates()
    assert [len(c.changed(reference)) for c in others] == [1] * (len(others) - 1) + [5]
    fixtures = [r.fixture for r in load_requests().requests]
    for chosen in (reference, others[-1]):
        quality = summary(chosen, run(chosen, *fixtures))["quality"]
        assert quality["qualified"] == 1 and quality["attempts"] == len(fixtures)
        assert quality["hesitation_attempts"] == 11


def test_records_are_plain_pr002_input() -> None:
    """tools.compare accepts the arrays and finds the same rows."""
    seen = run(candidate(), 16, 18, repeats=3)
    devices, servers = json.loads(json.dumps(records(seen, 1, False)))
    again = report(join(devices, servers, []))
    assert again == json.loads(json.dumps(summary(candidate(), seen)["reports"]["ordinary"]))
    assert again["join"]["server"]["paired"] == 6
    row = pooled(summary(candidate(), seen), "ordinary")["dispatch_to_model_text"]
    assert (row["attempts"], row["valid_not_failed"], row["missing"], row["failed"]) == (6, 6, 0, 0)
    assert row["p95_us"] == row["max_us"] == EXACT["first_text"] and row["gate_pass"] is None


def test_delta_against_the_reference_needs_twenty_attempts() -> None:
    fast = candidate(first_text=EXACT["first_text"] - 300_000)
    for repeats, delta in ((19, None), (20, -300_000)):
        before = summary(candidate(), run(candidate(), 18, repeats=repeats))
        after = summary(fast, run(fast, 18, repeats=repeats), baseline=before)
        ((block,),) = after["reports"]["ordinary"]["blocks"].values()
        assert block["intervals"]["dispatch_to_model_text"]["delta"]["median_us"] == delta


def test_draws_repeat_and_do_not_depend_on_the_candidate() -> None:
    reference, other = load_candidates()[0], load_candidates()[1]

    def partials(chosen: Candidate, seed: int) -> list[int | None]:
        return [s.partial_us for s in run(chosen, 16, 18, repeats=4, seed=seed)]

    assert partials(reference, 1) == partials(reference, 1) == partials(other, 1)
    assert partials(reference, 1) != partials(reference, 2)
    assert len(set(partials(reference, 1))) == 8


def test_split_hesitation_fails_and_disqualifies() -> None:
    chosen = replace(candidate(), policy=Policy(complete_ms=800))
    result = summary(chosen, run(chosen, 14, 16))
    quality = result["quality"]
    assert (quality["split"], quality["hesitation_split"], quality["failed"]) == (1, 1, 1)
    assert quality["qualified"] == 0
    row = pooled(result, "tool")["last_voice_to_endpoint"]
    assert (row["attempts"], row["valid_not_failed"], row["failed"]) == (1, 0, 1)
    # The audible part of a failed attempt stays observed, as in PR-002, but never valid.
    total = pooled(result, "tool")["last_voice_to_socket_write"]
    assert (total["valid_not_failed"], total["missing"], total["failed"]) == (0, 0, 1)
    assert total["observed"] == 1


@pytest.mark.parametrize(
    ("fixture", "answer"),
    [
        pytest.param(21, LIGHT_ON, id="forbidden action"),
        pytest.param(20, LIGHT_ON, id="on instead of off"),
        pytest.param(20, Answer("Kikapcsoltam a kék lámpát."), id="claim without an action"),
        pytest.param(16, Answer("Nem tudom, merre van."), id="lost name"),
        pytest.param(21, Answer("Nem tudom, hagyjál."), id="refusal instead of a confirmation"),
        pytest.param(34, Answer("Nem tudom, hagyjál."), id="refusal instead of an answer"),
        pytest.param(22, Answer("Rendben, bekapcsoltam."), id="no clarification"),
    ],
)
def test_wrong_answer_disqualifies(fixture: int, answer: Answer) -> None:
    chosen = replace(candidate(), answers={fixture: answer})
    quality = summary(chosen, run(chosen, fixture, 18))["quality"]
    assert (quality["wrong"], quality["qualified"], quality["failed"]) == (1, 0, 0)


def test_fast_path_is_reported_apart() -> None:
    result = summary(candidate(), run(candidate(), 4, 6, 8, 16))
    counts = result["fast_path"]
    assert (counts["eligible"], counts["hits"], counts["missed"], counts["false_hits"]) == (
        3, 2, 1, 0,
    )  # fmt: skip
    direct, ordinary = pooled(result, "fast_path"), pooled(result, "ordinary")
    assert direct["last_voice_to_socket_write"]["attempts"] == 2
    assert ordinary["last_voice_to_socket_write"]["attempts"] == 2  # With the missed one.
    assert direct.keys().isdisjoint(
        {"dispatch_to_model_text", "last_text_to_stream_end", "dispatch_to_tool_proposal"}
    )
    assert ordinary["dispatch_to_model_text"]["missing"] == 0
    assert result["usage"]["model_requests"] == 2


def test_direct_answer_to_another_request_is_wrong() -> None:
    chosen = replace(candidate(), fast_phrases=("hol van holdvirág tér", "oltsd le a lámpát"))
    result = summary(chosen, run(chosen, 2, 16))
    assert result["fast_path"]["false_hits"] == 2 and result["fast_path"]["hits"] == 0
    assert result["quality"]["wrong"] == 2


def test_failed_attempts_stay_in_every_denominator() -> None:
    stalled = candidate(first_text=21_000_000)
    result = summary(stalled, run(stalled, 16, 18))
    rows = pooled(result, "ordinary")
    for name in ("dispatch_to_model_text", "synthesis_to_pcm", "last_voice_to_socket_write"):
        row = rows[name]
        assert (row["attempts"], row["failed"], row["observed"]) == (2, 2, 0)
        assert row["median_us"] is None
    assert result["quality"]["qualified"] == 0


def test_run_stops_when_the_budget_cannot_cover_an_attempt() -> None:
    budget = Budget(2 * ATTEMPT_UNITS)
    seen = run(candidate(), 16, repeats=200, budget=budget)
    assert 1 < len(seen) < 200 and 0 <= budget.left < ATTEMPT_UNITS
    assert all(s.outcome == "ok" for s in seen)
    assert summary(candidate(), seen, planned=200)["quality"]["qualified"] == 0


def test_an_uncertain_attempt_costs_its_full_reserve() -> None:
    budget = Budget(5 * ATTEMPT_UNITS)
    seen = run(candidate(first_text=21_000_000), 16, repeats=9, budget=budget)
    # Every failure opens a new session, and an admission costs one unit too.
    assert len(seen) == 4 and budget.left == ATTEMPT_UNITS - 4


def test_unpooled_connection_is_part_of_synthesis_only() -> None:
    before, after = medians(candidate(), 16), medians(candidate("pooled-tts"), 16)
    moved = {name for name in before if before[name] != after[name]}
    assert moved == {"synthesis_to_pcm", "last_voice_to_socket_write"}


def _edited(tmp_path: Path, old: str, new: str) -> Path:
    text = (HERE / "candidates.json").read_text(encoding="utf-8")
    assert old in text
    path = tmp_path / "candidates.json"
    path.write_text(text.replace(old, new, 1), encoding="utf-8")
    return path


@pytest.mark.parametrize(
    ("old", "new"),
    [
        (', "call": ["set_light", {"on": true}]', ""),
        ('"must_include": ["negyven"]', '"call": ["set_light", {"on": true}]'),
        ('"fast": true', '"fats": true'),
    ],
)
def test_labels_must_agree_with_the_corpus(tmp_path: Path, old: str, new: str) -> None:
    text = (HERE / "requests.json").read_text(encoding="utf-8")
    assert old in text
    path = tmp_path / "requests.json"
    path.write_text(text.replace(old, new, 1), encoding="utf-8")
    with pytest.raises(ValueError, match="label"):
        load_requests(path)


@pytest.mark.parametrize(
    ("old", "new"),
    [
        ('"quick_ms": 450', '"quick_ms": 349'),
        ('"quick_ms": 450', '"quick_ms": 751'),
        ('"quick_ms": 450', '"quick_ms": 450, "complete_ms": 800'),
        ('"pooled": false', '"pooled": 0'),
        ('"fast_phrases": ["állj meg", "most pihenj"]', '"fast_phrases": "állj meg"'),
        ('"fast_phrases": ["állj meg", "most pihenj"]', '"fast_phrases": ["állj meg", 1]'),
        ('"first_min": 14', '"first_min": true'),
        ('"first_min": 14', '"first_min": 14.5'),
        ('"first_force": 48', '"first_force": 48.5'),
        ('"first_min": 14', '"first_min": 48'),
        ('"first_min": 14', '"first_min": 49'),
        ('"model": "reference-sonnet"', '"model": "unknown"'),
        ('"reference": {', '"first": {'),
        ('"partial": [600000, 100000]', '"partial": [-1, 0]'),
        ('"partial": [600000, 100000],', ""),
        ('"model-low-latency": {', '"reference": {'),
    ],
)
def test_invalid_candidates_are_refused(
    tmp_path: Path, old: str, new: str, capsys: pytest.CaptureFixture[str]
) -> None:
    path = _edited(tmp_path, old, new)
    assert cli.main(["--candidates", str(path)], {}, lambda: None) == 2
    captured = capsys.readouterr()
    assert captured.err == "Invalid candidates file.\n" and not captured.out


def test_cli_is_reproducible_and_labels_its_inputs(capsys: pytest.CaptureFixture[str]) -> None:
    arguments = ["--repeats", "1", "--only", "combined"]
    outputs = []
    for extra in ([], [], ["--seed", "2"], ["--markdown"]):
        assert cli.main([*arguments, *extra], {}, lambda: None) == 0
        outputs.append(capsys.readouterr().out)
    assert outputs[0] == outputs[1] != outputs[2]
    result = json.loads(outputs[0])
    assert list(result["candidates"]) == ["reference", "combined"]
    assert result["live_model"] == 0 and len(result["inputs"]) == 64
    assert set(result["candidates"]["combined"]["sources"]["ordinary"].values()) == {"injected"}
    # A pasted table has to say on its own that nothing in it was measured.
    header = outputs[3].split("\n\n")[0].splitlines()
    labels = {k: v for k, v in result.items() if k != "candidates"}
    assert header == ["run|value", "---|---", *(f"{k}|{v}" for k, v in labels.items())]
    assert {"live_model|0", "delays|all injected", "model_units|estimated"} < set(header)
    assert "combined|ordinary|bench|vad_end_to_partial|injected|" in outputs[3]
    assert "combined|tool|tool/voice|synthesis_to_pcm|injected|" in outputs[3]
    assert "|measured|" not in outputs[3] and "|mixed|" not in outputs[3]
    assert "reference|fast_path|coverage_percent|" in outputs[3]


def test_model_text_on_a_tool_turn_keeps_the_report() -> None:
    """The gateway marks the text of any turn, so every model turn has to declare it."""
    chosen = replace(candidate(), answers={20: Answer("Kikapcsoltam a kék lámpát.")})
    result = summary(chosen, run(chosen, 19, 20))
    row = pooled(result, "tool")["dispatch_to_model_text"]
    assert (row["attempts"], row["valid_not_failed"], row["missing"]) == (2, 1, 1)
    assert result["quality"]["wrong"] == 1 and not result["rejected"]


@pytest.mark.parametrize("extra", [[], ["--markdown"]])
def test_a_refused_report_still_prints_every_turn(
    extra: list[str], monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    def refuse(*args: object) -> None:
        raise RecordError(4, "server", 1, "applicable marker is absent")

    monkeypatch.setattr(reporting, "report", refuse)
    assert cli.main(["--repeats", "1", "--only", "reference", *extra], {}, lambda: None) == 5
    output = capsys.readouterr().out
    if extra:
        assert "reference|tool|bench|dispatch_to_tool_proposal|injected|" in output
        rejected = json.loads(output.partition("rejected reference: ")[2])
    else:
        rejected = json.loads(output)["candidates"]["reference"]["rejected"]
    assert sum(len(path["server"]) for path in rejected.values()) == 32
    assert {path["error"] for path in rejected.values()} == {"applicable marker is absent"}


def test_markdown_names_the_group_of_every_row() -> None:
    chosen = replace(candidate(), fast_phrases=("hol van holdvirág tér", "oltsd le a lámpát"))
    result = {"candidates": {"reference": summary(chosen, run(chosen, 2, 16))}}
    stages = [line for line in markdown(result).splitlines() if "|synthesis_to_pcm|" in line]
    assert [line.split("|")[2] for line in stages] == ["tool/voice", "warm/voice"]


def test_candidates_take_turns_in_rotating_order(
    monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    order: list[tuple[str, int]] = []

    async def record(chosen: Candidate, block: list[Attempt], *args: object) -> None:
        assert len(block) == len(load_requests().requests)
        (repeat,) = {attempt.repeat for attempt in block}
        order.append((chosen.name, repeat))

    monkeypatch.setattr(cli, "run_candidate", record)
    assert cli.main(["--repeats", "2", "--only", "combined"], {}, lambda: None) == 3
    assert order == [("reference", 0), ("combined", 0), ("combined", 1), ("reference", 1)]
    assert list(json.loads(capsys.readouterr().out)["candidates"]) == ["reference", "combined"]


def test_an_interrupted_run_still_prints_what_it_has(
    monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    blocks = 0

    async def interrupted(*args: Any) -> None:
        nonlocal blocks
        blocks += 1
        await run_candidate(*args)
        if blocks == 2:
            raise KeyboardInterrupt

    monkeypatch.setattr(cli, "run_candidate", interrupted)
    with pytest.raises(KeyboardInterrupt):
        cli.main(["--repeats", "2", "--only", "combined"], {}, lambda: None)
    for partial in json.loads(capsys.readouterr().out)["candidates"].values():
        assert partial["quality"]["attempts"] == 32 and partial["quality"]["qualified"] == 0
        assert partial["usage"]["model_units"] > 0
