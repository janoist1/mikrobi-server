"""Injected delays come out of the stage they went into, and each switch reaches its owner."""

from dataclasses import replace

import pytest

from mikrobi.media.endpoint.decide import Policy
from mikrobi.media.endpoint.hungarian import Kind
from mikrobi.providers.tts.text import Segmenter
from tests.harness.clock import Clock
from tests.perf.reply.bench import EXACT, candidate, medians, requests, run, summary
from tools.bench.reply.config import Answer, load_requests
from tools.bench.reply.parts import ScriptedPool
from tools.bench.reply.speech import Upload, listen

# Fixture 18 answers in two sentences, the first of five words. Fixture 39 answers in one word.
TWO_SENTENCES, ONE_WORD = 18, 39
TOTAL = "last_voice_to_socket_write"


def test_each_stage_reports_its_injected_delay() -> None:
    stages = medians(candidate(), TWO_SENTENCES)
    # The next word shows that the first sentence has ended, five chunks after the first word.
    segment = 5 * EXACT["chunk"]
    expected = {
        "vad_end_to_partial": EXACT["partial"],
        "endpoint_to_asr_final": EXACT["asr_final"],
        "asr_final_to_dispatch": EXACT["dispatch"],
        "dispatch_to_model_text": EXACT["first_text"],
        "model_text_to_segment": segment,
        "segment_to_synthesis": 0,
        "synthesis_to_pcm": EXACT["synthesis"] + EXACT["connect"],
        "pcm_to_opus": EXACT["opus"],
        "opus_to_socket_write": EXACT["send"],
        "last_text_to_stream_end": EXACT["done"],
    }
    assert {name: stages[name] for name in expected} == expected
    parallel = stages["vad_end_to_partial"] + stages["last_text_to_stream_end"]
    assert stages[TOTAL] == stages["last_voice_to_endpoint"] + sum(expected.values()) - parallel


@pytest.mark.parametrize(
    ("stage", "moved"),
    [
        ("partial", {"vad_end_to_partial"}),
        ("asr_final", {"endpoint_to_asr_final", TOTAL}),
        ("dispatch", {"asr_final_to_dispatch", TOTAL}),
        ("first_text", {"dispatch_to_model_text", TOTAL}),
        ("chunk", {"model_text_to_segment", TOTAL}),
        ("done", {"last_text_to_stream_end"}),
        ("synthesis", {"synthesis_to_pcm", TOTAL}),
        ("connect", {"synthesis_to_pcm", TOTAL}),
        ("opus", {"pcm_to_opus", TOTAL}),
        ("send", {"opus_to_socket_write", TOTAL}),
    ],
)
def test_a_slower_stage_moves_only_its_own_rows(stage: str, moved: set[str]) -> None:
    before = medians(candidate(), TWO_SENTENCES)
    after = medians(candidate(**{stage: EXACT[stage] + 10_000}), TWO_SENTENCES)
    assert {name for name in before if after[name] != before[name]} == moved


def test_tool_proposal_waits_for_the_complete_stream() -> None:
    stages = medians(candidate(), 19, path="tool")
    assert stages["dispatch_to_tool_proposal"] == EXACT["first_text"] + EXACT["done"]
    assert stages["dispatch_to_model_text"] is None  # Missing, since the proposal has no text.


def test_split_done_delays_a_reply_without_a_next_word() -> None:
    """Nothing shows that the only sentence has ended before the stream does."""
    stages = medians(candidate(), ONE_WORD)
    assert stages["model_text_to_segment"] == stages["last_text_to_stream_end"] == EXACT["done"]


def _upload(partial: int, quick: int, *parts: str) -> Upload:
    """Fixture 6 with other words. The frozen corpus has no command that SV-013 lists as quick."""
    request = replace(requests(6).requests[0], parts=parts, pauses_ms=(1500,) * (len(parts) - 1))
    return listen(request, Policy(quick_ms=quick), 0, partial)


@pytest.mark.parametrize(("partial", "reached"), [(0, 450), (300_000, 450), (640_000, 640)])
def test_the_partial_edge_bounds_the_quick_hold(partial: int, reached: int) -> None:
    """SV-013 open item: behind a slow partial a shorter hold for commands gains nothing."""
    waits = {}
    for quick in (350, 450):
        upload = _upload(partial, quick, "Csend!")
        waits[quick] = upload.decided_us - upload.vad_end_us
        assert upload.endpoint.kind is Kind.QUICK
        assert upload.partial_us - upload.vad_end_us == partial
        assert upload.by_partial == (partial == 640_000)
    # One VAD window and one packet of rounding.
    assert reached * 1000 - 20_000 <= waits[450] <= reached * 1000 + 52_000
    assert (waits[350] < waits[450]) == (partial < 450_000)


def test_quick_ms_does_not_move_a_corpus_request() -> None:
    """If this fails, the sweep has an effect again and the evidence needs new numbers."""
    fixtures = [r.fixture for r in load_requests().requests]
    decided = []
    for quick in (350, 750):
        chosen = replace(candidate(), policy=Policy(quick_ms=quick))
        seen = run(chosen, *fixtures)
        assert summary(chosen, seen)["quality"]["quick_commands"] == 0
        decided.append([s.upload.decided_us for s in seen])
    assert decided[0] == decided[1]


def test_quick_commands_are_counted() -> None:
    (seen,) = run(candidate(), 6)
    quick = replace(seen, upload=_upload(640_000, 450, "Csend!"))
    quality = summary(candidate(), [seen, quick])["quality"]
    assert quality["quick_commands"] == quality["endpoint_waited_for_partial"] == 1


def test_single_letters_are_short_words() -> None:
    """The words before a split end where SV-013's speech helper ends them."""
    upload = _upload(0, 450, "A a a a a a lámpát", "kérem.")
    assert upload.split and upload.text == "A a a a a a lámpát"


def test_partial_behind_the_final_result_is_missing() -> None:
    late = candidate(partial=5_000_000)
    (seen,) = run(late, TWO_SENTENCES)
    assert seen.outcome == "ok" and seen.partial_us is None


@pytest.mark.parametrize("name", ["reference", "model-low-latency"])
def test_model_switch_reaches_the_gateway_request(name: str) -> None:
    clock = Clock()
    pool = ScriptedPool(clock)
    chosen = candidate(name)
    run(chosen, 16, 21, pool=pool, clock=clock)
    assert [body["model"] for body in pool.bodies] == [chosen.model] * 2
    assert pool.bodies[0]["messages"][-1]["content"] == "Hol van Holdvirág tér?"
    # A home action is on offer, so that "do not switch it on" can go wrong.
    assert "set_light" in [tool["function"]["name"] for tool in pool.bodies[1]["tools"]]


def test_pooling_and_segmentation_switches() -> None:
    reference = medians(candidate(), 16)
    pooled_tts = medians(candidate("pooled-tts"), 16)
    assert reference["synthesis_to_pcm"] - pooled_tts["synthesis_to_pcm"] == EXACT["connect"]
    early = medians(candidate("short-first-segment"), 16)
    assert early["model_text_to_segment"] < reference["model_text_to_segment"]


@pytest.mark.parametrize("name", ["reference", "short-first-segment"])
def test_the_first_segment_comes_from_the_real_segmenter(name: str) -> None:
    """Its Hungarian rules decide, such as no end after an article."""
    chosen = candidate(name)
    for seen in run(chosen, *(r.fixture for r in load_requests().requests)):
        segmenter = Segmenter(first_min=chosen.first_min, first_force=chosen.first_force)
        first = [*segmenter.feed(seen.attempt.request.answer.reply), *segmenter.finish()][0]
        assert seen.first_characters == len(first.text)


def test_a_reply_without_a_word_is_not_spoken() -> None:
    chosen = replace(candidate(), answers={TWO_SENTENCES: Answer("...")})
    (seen,) = run(chosen, TWO_SENTENCES)
    assert seen.outcome == "failed" and seen.characters == 0


def test_split_request_keeps_only_the_spoken_words() -> None:
    chosen = replace(candidate(), policy=Policy(complete_ms=800))
    (seen,) = run(chosen, 14)
    upload = listen(seen.attempt.request, chosen.policy, seen.attempt.phase, EXACT["partial"])
    assert upload.split and upload.text == "A kék lámpát"


def test_gateway_timeout_fails_one_attempt_and_the_run_goes_on() -> None:
    stalled = candidate(first_text=21_000_000)
    seen = run(stalled, 6, TWO_SENTENCES, 16)
    assert [s.outcome for s in seen] == ["ok", "expired", "expired"]
    assert all(s.trace["markers"]["server"]["server_socket_write"] is None for s in seen[1:])


def test_blocked_send_fails_the_attempt() -> None:
    seen = run(candidate(send=251_000), TWO_SENTENCES, 16)
    assert [s.outcome for s in seen] == ["expired", "expired"]


def test_empty_model_answer_fails_the_attempt() -> None:
    chosen = replace(candidate(), answers={TWO_SENTENCES: Answer("")})
    seen = run(chosen, TWO_SENTENCES, 16)
    assert sorted(s.outcome for s in seen) == ["failed", "ok"]
