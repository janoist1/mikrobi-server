import json
from copy import deepcopy
from dataclasses import dataclass
from pathlib import Path

import pytest
from hypothesis import given
from hypothesis import strategies as st

from tools.legacy_timing import Record, import_turns
from tools.legacy_timing.__main__ import main
from tools.metrics.contract import duration, load_object, load_registry, validate_record

METRICS = Path(__file__).resolve().parents[2] / "contracts/metrics"
REGISTRY = load_registry(METRICS / "metrics.v1.json")


def turn(attempt: int = 1, *, aborted: bool = False) -> Record:
    fixture = "abort" if aborted else "missing_marker"
    record = load_object(METRICS / "examples" / f"{fixture}.json")["record"]
    del record["markers"]
    if not aborted:
        record["outcome"] = "ok"
    return dict(record, attempt=attempt, ordinal=attempt, observations=[])


@dataclass
class FakeClock:
    elapsed_us: int = 0

    def mark(self, owner: Record, event: str, **counters: int) -> Record:
        reading: Record = dict(attempt=owner["attempt"], event=event, elapsed_us=self.elapsed_us)
        if counters:
            reading["counters"] = counters
        self.elapsed_us += 10
        return reading


def replay(*turns: Record) -> list[Record]:
    records = import_turns(list(turns))
    assert len(records) == len(turns)
    for record in records:
        validate_record(REGISTRY, record)
    return records


def normal_trace() -> Record:
    trace = turn()
    clock = FakeClock()
    events = (
        "server_packet_received",
        "server_first_usable_pcm",
        "speech_end",
        "eot",
        "asr_final",
        "llm_start",
        "llm_first",
        "llm_first",
        "seg_first",
        "server_synthesis_requested",
        "pcm_first",
        "opus_first",
        "server_socket_write",
    )
    trace["observations"] = [clock.mark(trace, name) for name in events]
    trace["observations"].extend(
        [
            clock.mark(trace, "server_queue_sampled", server_queue_age_us=0),
            clock.mark(trace, "server_loop_sampled", event_loop_lag_us=8),
            clock.mark(trace, "server_resources_sampled", active_workers=2, rss_bytes=4096),
        ]
    )
    return trace


def test_normal_trace() -> None:
    (record,) = replay(normal_trace())
    marks = record["markers"]["server"]
    assert {k: v for k, v in marks.items() if v is not None} == {
        "server_packet_received": 1,
        "server_first_usable_pcm": 11,
        "server_endpoint_decided": 31,
        "server_asr_final": 41,
        "server_reply_dispatched": 51,
        "server_first_model_text": 61,
        "server_first_speakable_segment": 81,
        "server_synthesis_requested": 91,
        "server_first_synthesis_pcm": 101,
        "server_first_opus": 111,
        "server_socket_write": 121,
        "server_queue_sampled": 131,
        "server_loop_sampled": 141,
        "server_resources_sampled": 151,
    }
    assert marks["server_last_voiced_sample"] is None
    assert record["counters"] == dict(
        server_queue_age_us=0, event_loop_lag_us=8, active_workers=2, rss_bytes=4096
    )


def test_aborted_attempt_keeps_observations() -> None:
    trace = turn(aborted=True)
    clock = FakeClock()
    trace["observations"] = [
        clock.mark(trace, name)
        for name in (
            "asr_final",
            "server_abort_received",
            "server_abort_turn_fenced",
            "server_cancel_dispatch_complete",
        )
    ]
    (record,) = replay(trace)
    assert record["outcome"] == "cancelled"
    marks = record["markers"]["server"]
    assert marks["server_asr_final"] == 1
    assert marks["server_abort_received"] == 11
    assert marks["server_abort_turn_fenced"] == 21
    assert marks["server_cancel_dispatch_complete"] is None
    assert marks["server_tts_cancel_completed"] is None
    assert marks["server_socket_write"] is None


def test_cancel_aggregate_needs_every_applicable_dispatch() -> None:
    names = (
        "server_abort_received",
        "server_asr_cancel_dispatched",
        "server_tts_cancel_dispatched",
        "server_cancel_dispatch_complete",
    )
    for excluded, expected in ((["model", "tool"], 21), (["tool"], None)):
        trace = turn(aborted=True)
        trace["inapplicable"] = excluded
        clock = FakeClock()
        trace["observations"] = [clock.mark(trace, name) for name in names[:3]]
        trace["observations"].append({**trace["observations"][-1], "event": names[3]})
        (record,) = replay(trace)
        validate_record(REGISTRY, record)
        assert record["markers"]["server"][names[3]] == expected


def test_missing_stages_and_encoded_only() -> None:
    trace = turn()
    trace["outcome"] = "failed"
    trace["observations"] = [FakeClock().mark(trace, "opus_first")]
    (record,) = replay(trace)
    marks = record["markers"]["server"]
    assert marks["server_first_opus"] == 1
    for name in (
        "server_packet_received",
        "server_first_usable_pcm",
        "server_endpoint_decided",
        "server_asr_final",
        "server_first_model_text",
        "server_first_synthesis_pcm",
        "server_socket_write",
        "server_queue_sampled",
        "server_loop_sampled",
    ):
        assert marks[name] is None
    assert record["counters"]["event_loop_lag_us"] is None
    assert record["counters"]["server_queue_age_us"] is None
    assert duration(record, REGISTRY["intervals"]["opus_to_socket_write"], "server") is None
    assert record["outcome"] == "failed"


def test_reversed_clock_invalidates_span_but_equal_ticks_are_valid() -> None:
    trace = turn()
    clock = FakeClock(40)
    trace["observations"] = [clock.mark(trace, "pcm_first"), clock.mark(trace, "opus_first")]
    clock.elapsed_us = 49
    trace["observations"].extend(
        [clock.mark(trace, "server_socket_write"), clock.mark(trace, "server_output_drained")]
    )
    (record,) = replay(trace)
    marks = record["markers"]["server"]
    assert marks["server_first_opus"] == 51
    assert marks["server_socket_write"] is None
    assert marks["server_output_drained"] is None
    trace["observations"][2]["elapsed_us"] = 50
    (record,) = replay(trace)
    assert duration(record, REGISTRY["intervals"]["opus_to_socket_write"], "server") == 0


def test_late_callback_after_new_turn() -> None:
    old, new = turn(aborted=True), turn(2)
    clock = FakeClock()
    new["observations"] = [
        clock.mark(new, "eot"),
        FakeClock(900).mark(old, "opus_first"),
        clock.mark(new, "asr_final"),
    ]
    first, second = replay(old, new)
    for record in (first, second):
        assert record["markers"]["server"]["server_first_opus"] is None
    assert second["markers"]["server"]["server_asr_final"] == 11
    new["environment"]["block"] += 1
    assert second["environment"]["block"] != new["environment"]["block"]


LATE_EVENTS = [
    key
    for key, spec in REGISTRY["events"].items()
    if spec["clock"] == "server" and key != REGISTRY["server_capture_projection"]["projected_event"]
] + ["eot", "llm_first", "pcm_first", "opus_first", "filler"]


@given(
    st.lists(
        st.tuples(
            st.sampled_from([(0, 1), (0, 2), (1, 2)]),
            st.integers(0, 1000),
            st.sampled_from(LATE_EVENTS),
            st.integers(0, 60),
        ),
        max_size=60,
    )
)
def test_late_interleavings_do_not_change_any_turn(
    schedule: list[tuple[tuple[int, int], int, str, int]],
) -> None:
    traces = [turn(1, aborted=True), turn(2), turn(3)]
    for trace in traces:
        clock = FakeClock()
        trace["observations"] = [clock.mark(trace, name) for name in ("eot", "llm_first")]
    expected = deepcopy(replay(*traces))
    for (old, new), tick, name, position in schedule:
        counts = REGISTRY["events"].get(name, {}).get("counters", [])
        event = FakeClock(tick).mark(traces[old], name, **dict.fromkeys(counts, tick))
        traces[new]["observations"].insert(position, event)
    assert replay(*traces) == expected


@pytest.mark.parametrize("where", ["turn", "environment", "event", "counter", "late"])
def test_reject_content_even_on_late_callback(where: str) -> None:
    old, trace = turn(), turn(2)
    event = FakeClock().mark(
        old if where == "late" else trace, "server_loop_sampled", event_loop_lag_us=2
    )
    trace["observations"] = [event]
    targets = {
        "turn": trace,
        "environment": trace["environment"],
        "event": event,
        "late": event,
        "counter": event["counters"],
    }
    targets[where]["payload"] = "synthetic"
    with pytest.raises(ValueError) as caught:
        import_turns([old, trace])
    assert "synthetic" not in str(caught.value) and "payload" not in str(caught.value)


@pytest.mark.parametrize(
    "changes",
    [
        {"elapsed_us": True},
        {"elapsed_us": -1},
        {"elapsed_us": 604800000001},
        {"elapsed_us": 1.0},
        {"elapsed_us": "synthetic"},
        {"attempt": True},
        {"attempt": 2},
        {"event": "device_hello_complete"},
        {"event": "server_last_voiced_sample"},
        {"event": "synthetic"},
        {"event": []},
        {"counters": {"active_workers": 1}},
        {"counters": {"event_loop_lag_us": -1}},
        {"counters": {"event_loop_lag_us": "synthetic"}},
    ],
)
def test_reject_invalid_observation(changes: Record) -> None:
    trace = turn()
    trace["observations"] = [FakeClock().mark(trace, "server_loop_sampled") | changes]
    with pytest.raises(ValueError):
        import_turns([trace])


@pytest.mark.parametrize(
    "changes",
    [
        {"run": 2},
        {"ordinal": 1},
        {"attempt": 1},
        {"attempt": False},
        {"origin": "synthetic"},
        {"revision": "unknown"},
        {"cohort": "wake_display_dim"},
        {"markers": {}},
        {"environment": {}},
        {"observations": {}},
    ],
)
def test_reject_invalid_turn(changes: Record) -> None:
    with pytest.raises(ValueError):
        import_turns([turn(), turn(2) | changes])


def test_cli_outputs_only_records(tmp_path: Path, capsys: pytest.CaptureFixture[str]) -> None:
    source = tmp_path / "input.json"
    traces = [turn(), turn(2, aborted=True)]
    source.write_text(json.dumps(traces))
    assert main([str(source)]) == 0
    captured = capsys.readouterr()
    assert json.loads(captured.out) == replay(*traces)
    assert captured.err == ""


@pytest.mark.parametrize("bad", ["duplicate", "content", "nonfinite"])
def test_cli_rejects_without_echo_or_partial_output(
    tmp_path: Path, capsys: pytest.CaptureFixture[str], bad: str
) -> None:
    source = tmp_path / "synthetic.json"
    second = turn(2)
    second["observations"] = [FakeClock().mark(second, "eot")]
    replacement = {
        "duplicate": '"elapsed_us": 1, "elapsed_us": 0',
        "content": '"elapsed_us": 0, "payload": "synthetic"',
        "nonfinite": '"elapsed_us": NaN',
    }
    text = json.dumps([turn(), second]).replace('"elapsed_us": 0', replacement[bad])
    source.write_text(text)
    assert main([str(source)]) == 1
    captured = capsys.readouterr()
    assert captured.out == "" and captured.err == ""


def test_encoded_only_fixture_matches_pr_001() -> None:
    source = Path(__file__).parent / "fixtures" / "encoded_only.json"
    (record,) = import_turns(json.loads(source.read_text()))
    validate_record(REGISTRY, record)
    expected = load_object(METRICS / "examples/missing_marker.json")["record"]
    marks = record.pop("markers")["server"]
    assert "server_abort_received" not in marks
    assert expected.pop("markers")["server"].items() <= marks.items()
    assert all(value is None for value in record.pop("counters").values())
    assert record == expected


def test_filler_cannot_supply_answer_or_write() -> None:
    trace = turn()
    trace["observations"] = [FakeClock().mark(trace, "filler")]
    (record,) = replay(trace)
    assert record["markers"]["server"]["server_first_opus"] is None
    assert record["markers"]["server"]["server_socket_write"] is None


def test_last_legacy_endpoint_before_final() -> None:
    trace = turn()
    trace["observations"] = [
        FakeClock(500_000).mark(trace, "eot"),
        FakeClock(4_000_000).mark(trace, "eot"),
        FakeClock(4_500_000).mark(trace, "asr_final"),
    ]
    (record,) = replay(trace)
    assert duration(record, REGISTRY["intervals"]["endpoint_to_asr_final"], "server") == 500_000


@pytest.mark.parametrize(
    "events",
    [
        ("asr_final", "server_asr_final"),
        ("server_output_drained", "server_output_drained"),
        ("server_endpoint_decided", "server_endpoint_decided"),
        ("eot", "asr_final", "eot"),
        ("server_socket_write", "server_socket_write"),
        ("server_queue_sampled", "server_queue_sampled"),
    ],
)
def test_reject_repeated_commit_or_sample(events: tuple[str, ...]) -> None:
    trace = turn()
    clock = FakeClock()
    trace["observations"] = [clock.mark(trace, name) for name in events]
    with pytest.raises(ValueError, match="repeated"):
        import_turns([trace])


def test_turn_lag_retains_peak_and_its_time() -> None:
    trace = turn()
    clock = FakeClock()
    trace["observations"] = [
        clock.mark(trace, "server_loop_sampled", event_loop_lag_us=lag) for lag in (0, 900_000, 20)
    ]
    (record,) = replay(trace)
    assert record["counters"]["event_loop_lag_us"] == 900_000
    assert record["markers"]["server"]["server_loop_sampled"] == 11


@pytest.mark.parametrize("cohort", ["mixed_load", "isolated_load"])
def test_load_lag_requires_separate_samples(cohort: str) -> None:
    probes = [turn(1), turn(2)]
    for trace, lag in zip(probes, (0, 900_000), strict=True):
        trace.update(cohort=cohort, phase="health", origin="health_probe")
        trace["observations"] = [
            FakeClock().mark(trace, "server_loop_sampled", event_loop_lag_us=lag)
        ]
    assert [r["counters"]["event_loop_lag_us"] for r in replay(*probes)] == [0, 900_000]
    probes[0]["observations"].append(
        FakeClock(10).mark(probes[0], "server_loop_sampled", event_loop_lag_us=900_000)
    )
    with pytest.raises(ValueError, match="repeated"):
        import_turns(probes)


def test_mixed_environment_load_requires_separate_samples() -> None:
    trace = turn()
    trace["environment"]["load"] = "mixed"
    clock = FakeClock()
    trace["observations"] = [
        clock.mark(trace, "server_loop_sampled", event_loop_lag_us=lag) for lag in (0, 900_000)
    ]
    with pytest.raises(ValueError, match="repeated"):
        import_turns([trace])


def test_endpoint_before_the_previous_endpoint_is_a_clock_reversal() -> None:
    trace = turn()
    trace["observations"] = [
        FakeClock(4_000_000).mark(trace, "eot"),
        FakeClock(500_000).mark(trace, "eot"),
        FakeClock(4_500_000).mark(trace, "asr_final"),
    ]
    (record,) = replay(trace)
    marks = record["markers"]["server"]
    assert marks["server_endpoint_decided"] == 4_000_001
    assert marks["server_asr_final"] is None


def test_backdated_azure_stream_marks() -> None:
    trace = turn()
    trace["observations"] = [
        FakeClock(0).mark(trace, "server_packet_received"),
        FakeClock(100).mark(trace, "server_first_usable_pcm"),
        FakeClock(2_700_000).mark(trace, "server_loop_sampled", event_loop_lag_us=40),
        FakeClock(2_000_000).mark(trace, "speech_end"),
        FakeClock(2_600_000).mark(trace, "eot"),
        FakeClock(2_800_000).mark(trace, "asr_final"),
        FakeClock(2_900_000).mark(trace, "opus_first"),
        FakeClock(3_000_000).mark(trace, "server_socket_write"),
    ]
    (record,) = replay(trace)
    marks = record["markers"]["server"]
    assert marks["server_last_voiced_sample"] is None
    assert marks["server_endpoint_decided"] == 2_600_001
    assert marks["server_asr_final"] == 2_800_001
    assert marks["server_first_opus"] == 2_900_001
    assert marks["server_socket_write"] == 3_000_001


def test_discarded_estimate_never_advances_clock() -> None:
    trace = turn()
    trace["observations"] = [
        FakeClock(500).mark(trace, "speech_end"),
        FakeClock(100).mark(trace, "asr_final"),
    ]
    (record,) = replay(trace)
    assert record["markers"]["server"]["server_asr_final"] == 101


def test_backdated_endpoint_cannot_hide_a_clock_reversal() -> None:
    trace = turn()
    trace["observations"] = [
        FakeClock(300).mark(trace, "server_loop_sampled"),
        FakeClock(100).mark(trace, "eot"),
        FakeClock(200).mark(trace, "asr_final"),
    ]
    (record,) = replay(trace)
    assert record["markers"]["server"]["server_endpoint_decided"] == 101
    assert record["markers"]["server"]["server_asr_final"] is None


def test_inapplicable_groups_are_absent() -> None:
    warm, aborted = turn(), turn(2, aborted=True)
    warm["inapplicable"] = ["abort"]
    aborted["inapplicable"] = ["tool", "model"]
    first, second = replay(warm, aborted)
    for key in first["markers"]["server"]:
        assert "abort" not in key and "cancel" not in key and key != "server_workers_reclaimed"
    marks = second["markers"]["server"]
    assert not any(key.startswith(("server_tool_cancel_", "server_model_cancel_")) for key in marks)
    assert marks["server_tts_cancel_completed"] is None
    assert marks["server_abort_received"] is None
    assert "inapplicable" not in second


@pytest.mark.parametrize(
    "groups", [["synthetic"], ["tool", "tool"], [True], "abort", [["tts"]], ["tool"]]
)
def test_invalid_or_contradictory_groups(groups: object) -> None:
    trace = turn(aborted=True)
    trace["inapplicable"] = groups
    trace["observations"] = [FakeClock().mark(trace, "server_tool_cancel_dispatched")]
    with pytest.raises(ValueError):
        import_turns([trace])


def test_reversed_pairs_are_counted_without_losing_attempts(
    tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    traces = [turn(1), turn(2), turn(3)]
    middle = traces[1]
    clock = FakeClock(100)
    middle["observations"] = [
        clock.mark(middle, "asr_final"),
        FakeClock(200).mark(middle, "eot"),
        FakeClock(210).mark(middle, "llm_start"),
        FakeClock(220).mark(middle, "server_socket_write"),
        FakeClock(230).mark(middle, "opus_first"),
    ]
    source = tmp_path / "input.json"
    source.write_text(json.dumps(traces))
    assert main([str(source)]) == 0
    captured = capsys.readouterr()
    assert json.loads(captured.err) == 2
    records = json.loads(captured.out)
    assert records == replay(*traces)
    assert [r["attempt"] for r in records] == [1, 2, 3]
    marks = records[1]["markers"]["server"]
    assert marks["server_reply_dispatched"] == 211
    assert marks["server_asr_final"] is None and marks["server_endpoint_decided"] is None
    assert marks["server_first_opus"] is None and marks["server_socket_write"] is None
