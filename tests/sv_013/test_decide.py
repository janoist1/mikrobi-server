"""Contracts of the endpoint decision in media time."""

from statistics import median

import pytest
from hypothesis import given
from hypothesis import strategies as st

from mikrobi.media.codec.opus import Encoder, Format
from mikrobi.media.endpoint import decide
from mikrobi.media.endpoint.decide import Endpoint, Endpointer, Heard, Policy, Reason
from mikrobi.media.endpoint.hungarian import Kind, classify
from mikrobi.media.input.stream import Decision, InputStream
from mikrobi.media.input.vad import ScriptedVad
from tests.sv_013.legacy import LEGACY, LEGACY_QUICK, legacy_classify
from tests.sv_013.speech import MS, PAIRS, WINDOW, Case, corpus, play
from tools.metrics.contract import nearest_rank

PHASES = range(0, WINDOW, 64)


class Feed:
    """Drive one Endpointer in whole windows."""

    def __init__(self, policy: Policy | None = None, *, manual: bool = False) -> None:
        self.endpointer = Endpointer(policy or Policy(), manual=manual)
        self.position = 0

    def windows(self, count: int, voiced: bool = False) -> Endpoint | None:
        for _ in range(count):
            start, self.position = self.position, self.position + WINDOW
            if result := self.endpointer.vad(start, self.position, voiced):
                return result
        return None

    def say(self, text: str, *, final: bool = False) -> Endpoint | None:
        return self.endpointer.heard(Heard(text, self.position, final))


def spoken(text: str, policy: Policy | None = None) -> Feed:
    feed = Feed(policy)
    assert feed.windows(20, voiced=True) is None
    assert feed.say(text) is None
    return feed


@pytest.mark.parametrize(
    ("text", "kind", "hold_ms"),
    [
        ("Csend", Kind.QUICK, 450),
        ("Kapcsold fel a lámpát", Kind.COMPLETE, 960),
        ("Kapcsold fel a", Kind.INCOMPLETE, 1800),
        ("Helló Robika", Kind.VOCATIVE, 2000),
        ("", Kind.EMPTY, 1200),
    ],
)
def test_hold_per_kind(text: str, kind: Kind, hold_ms: int) -> None:
    feed = spoken(text)
    needed = -(-hold_ms * MS // WINDOW)
    assert feed.windows(needed - 1) is None
    end = (20 + needed) * WINDOW
    assert feed.windows(1) == Endpoint(Reason.SILENCE, kind, end, 20 * WINDOW)


@pytest.mark.parametrize("missed_ms", [0, 29])
@pytest.mark.parametrize("lag_ms", [0, 640, 1100])
def test_no_split_on_the_fixtures(lag_ms: int, missed_ms: int) -> None:
    # Half of a 60 ms "a" missed by the VAD hides in the window of the word before it.
    cases = [c for c in corpus() + PAIRS if not (missed_ms and c.parts[0] == "Csend a")]
    for case in cases:
        for phase in PHASES:
            outcome = play(case, phase=phase, lag_ms=lag_ms, missed_ms=missed_ms)
            assert not outcome.split, (case, phase)
            assert outcome.endpoint.reason is Reason.SILENCE


WORDS = st.sampled_from("kapcsold fel a zöld lámpát Bodza Annát kérem mikor meg nem ki".split())
PARTS = st.lists(st.lists(WORDS, min_size=1, max_size=4).map(" ".join), min_size=2, max_size=4)


@given(PARTS, st.data())
def test_no_split_up_to_900_ms(parts: list[str], data: st.DataObject) -> None:
    pause = st.integers(1, 900)
    pauses = data.draw(st.lists(pause, min_size=len(parts) - 1, max_size=len(parts) - 1))
    outcome = play(
        Case("hesitation", tuple(parts), tuple(pauses)),
        phase=data.draw(st.integers(0, WINDOW - 1)),
        lag_ms=data.draw(st.integers(0, 2500)),
        missed_ms=data.draw(st.integers(0, 29)),
    )
    assert not outcome.split
    assert outcome.wait_ms <= Policy().stale_ms + 2 * 32


def test_no_extra_split_against_the_legacy_rules(monkeypatch: pytest.MonkeyPatch) -> None:
    cases = corpus() + PAIRS
    ours = {case for case in cases if any(play(case, phase=p).split for p in PHASES)}
    monkeypatch.setattr(decide, "classify", legacy_classify)
    legacy = {case for case in cases if any(play(case, LEGACY, phase=p).split for p in PHASES)}
    assert not ours
    # Three approved corpus turns are lost to the 800 ms hold.
    assert (len(legacy & set(corpus())), len(legacy & set(PAIRS))) == (3, 7)


@pytest.mark.parametrize("phrase", sorted(LEGACY_QUICK - {"stop", "csend", "viszlát", "jó éjt"}))
def test_dropped_quick_phrases_can_go_on(phrase: str) -> None:
    for pause in range(400, 901, 100):
        case = Case("hesitation", (phrase, "kérlek szépen"), (pause,))
        for lag_ms in (0, 300, 640):
            assert not any(play(case, phase=p, lag_ms=lag_ms).split for p in PHASES)


def waits(cases: list[Case], policy: Policy | None = None, lag_ms: int = 640) -> list[int]:
    outcomes = [play(case, policy, phase=p, lag_ms=lag_ms) for case in cases for p in PHASES]
    assert not any(outcome.split for outcome in outcomes)
    return [round(outcome.wait_ms) for outcome in outcomes]


def test_reported_endpoint_waits() -> None:
    """Median and nearest-rank p95 from true speech end, quoted in the evidence."""
    cases = corpus() + PAIRS
    quick = [case for case in cases if classify(" ".join(case.parts)) is Kind.QUICK]
    report = {
        name: (len(values), median(values), nearest_rank(values, 95, 100))
        for name, values in {
            "corpus": waits(corpus()),
            "all": waits(cases),
            "quick": waits(quick),
            "quick, no recognizer lag": waits(quick, lag_ms=0),
        }.items()
    }
    assert report == {
        "corpus": (256, 976, 1017),
        "all": (416, 976, 1320),
        "quick": (24, 654, 668),
        "quick, no recognizer lag": (24, 494, 508),
    }


@pytest.mark.parametrize("quick_ms", range(350, 751, 100))
def test_command_threshold_sweep(quick_ms: int) -> None:
    """Only listed commands move. No setting splits a hesitation."""
    policy = Policy(quick_ms=quick_ms)
    for case in corpus() + PAIRS:
        swept, default = play(case, policy, lag_ms=0), play(case, lag_ms=0)
        assert not swept.split
        if default.endpoint.kind is Kind.QUICK:
            assert quick_ms <= swept.wait_ms < quick_ms + 64
        else:
            assert swept == default


def test_manual_mode_waits_for_the_device() -> None:
    feed = Feed(manual=True)
    assert feed.windows(20, voiced=True) is None
    assert feed.say("Csend.", final=True) is None
    assert feed.windows(300) is None
    assert feed.endpointer.stop() == Endpoint(Reason.STOP, Kind.QUICK, 320 * WINDOW, 20 * WINDOW)


def test_stop_wins_at_once_in_automatic_mode() -> None:
    assert Endpointer().stop() == Endpoint(Reason.STOP, Kind.EMPTY, 0, None)
    feed = spoken("kapcsold fel a")
    assert feed.endpointer.stop() == Endpoint(
        Reason.STOP, Kind.INCOMPLETE, 20 * WINDOW, 20 * WINDOW
    )


@pytest.mark.parametrize("manual", [False, True])
def test_capture_limit_at_30_s(manual: bool) -> None:
    feed = Feed(manual=manual)
    assert feed.windows(937, voiced=True) is None
    # 480,000 samples fall inside window 938.
    assert feed.windows(1, voiced=True) == Endpoint(
        Reason.LIMIT, Kind.EMPTY, 938 * WINDOW, 938 * WINDOW
    )


def test_an_open_window_without_speech_only_times_out() -> None:
    assert Feed().windows(2000) == Endpoint(Reason.LIMIT, Kind.EMPTY, 938 * WINDOW, None)


def test_gap_is_never_silence() -> None:
    feed = spoken("Csend")
    assert feed.windows(14) is None  # One window short of the quick hold.
    lost = feed.position + 10 * WINDOW
    assert feed.endpointer.vad(lost, lost + WINDOW, False) == Endpoint(
        Reason.GAP, Kind.QUICK, feed.position, 20 * WINDOW
    )
    explicit = spoken("Csend")
    result = explicit.endpointer.gap()
    assert result is not None and result.reason is Reason.GAP


def test_input_stream_windows_fit() -> None:
    """SV-011 output drives the endpoint, negotiated silence and the short last window included."""
    stream = InputStream(20, vad_factory=lambda: ScriptedVad((True,) * 5 + (False,) * 14))
    endpointer = Endpointer()
    for samples in (3200, 4800, 960):
        for window in stream.silence(samples).windows:
            assert endpointer.vad(window.start, window.end, window.voiced) is None
        endpointer.heard(Heard("Csend", 5 * WINDOW))
    tail = stream.finish()
    assert [(w.start, w.end) for w in tail] == [(17 * WINDOW, 8960)]
    assert endpointer.stop(tail) == Endpoint(Reason.STOP, Kind.QUICK, 8960, 5 * WINDOW)


@pytest.mark.parametrize("manual", [False, True])
def test_the_device_close_at_30_s_stays_a_stop(manual: bool) -> None:
    """480,000 samples end in half a window, which only finish() releases after the close."""
    stream = InputStream(20, vad_factory=lambda: ScriptedVad((True,) * 938))
    endpointer = Endpointer(manual=manual)
    for _ in range(100):
        for window in stream.silence(4800).windows:
            assert endpointer.vad(window.start, window.end, window.voiced) is None
    result = endpointer.stop(stream.finish())
    assert result == Endpoint(Reason.STOP, Kind.EMPTY, 480_000, 480_000)


def test_a_padded_final_frame_does_not_decide_after_the_close() -> None:
    """The close releases a held frame whose first whole window completes the quick hold."""
    encoder = Encoder(Format(16000, 60))
    padded = encoder.encode(bytes(1920))
    encoder.close()
    stream = InputStream(60, vad_factory=lambda: ScriptedVad((True,) * 10 + (False,) * 17))
    endpointer = Endpointer()
    for samples in (4800, 4800, 2880):
        for window in stream.silence(samples).windows:
            assert endpointer.vad(window.start, window.end, window.voiced) is None
    assert endpointer.heard(Heard("Csend", 10 * WINDOW)) is None
    released = (*stream.packet(padded, valid_samples=900).windows, *stream.finish())
    assert released[0].end - 10 * WINDOW >= 450 * MS
    assert endpointer.stop(released) == Endpoint(Reason.STOP, Kind.QUICK, 13_380, 10 * WINDOW)


def test_the_closing_windows_still_move_the_speech_end_and_show_a_gap() -> None:
    feed = spoken("Csend")
    at = feed.position
    assert feed.endpointer.stop([Decision(at, at + 100, True)]) == Endpoint(
        Reason.STOP, Kind.QUICK, at + 100, at + 100
    )
    assert feed.endpointer.stop([Decision(0, 1, True)]) is None
    lost = spoken("Csend").endpointer.stop([Decision(at + 1, at + 100, True)])
    assert lost == Endpoint(Reason.GAP, Kind.QUICK, at, at)


@pytest.mark.parametrize("voiced", [1, 2])
def test_a_click_is_not_speech(voiced: int) -> None:
    feed = Feed()
    feed.windows(5)
    for _ in range(3):
        assert feed.windows(voiced, voiced=True) is None
        assert feed.windows(60) is None  # 1,920 ms, well past the hold for EMPTY.
    feed.windows(3, voiced=True)
    said = feed.position
    result = feed.windows(38)
    assert result == Endpoint(Reason.SILENCE, Kind.EMPTY, said + 38 * WINDOW, said)


def test_words_open_the_speech_without_the_vad() -> None:
    feed = Feed()
    feed.windows(5)
    assert feed.say("Csend") is None
    feed.windows(1, voiced=True)
    assert feed.windows(14) is None
    assert feed.windows(1) == Endpoint(Reason.SILENCE, Kind.QUICK, 21 * WINDOW, 6 * WINDOW)


def test_words_confirm_a_flickering_voice() -> None:
    """The VAD never hears three windows in a row. The late first word is not the speech end."""
    feed = Feed()
    for i in range(70):
        assert feed.windows(1, voiced=i % 3 < 2) is None
        if i == 30:
            assert feed.endpointer.heard(Heard("Csend", 10 * WINDOW)) is None
    result = feed.windows(40)
    assert result is not None and result.speech_end == 70 * WINDOW


def test_an_earlier_word_end_does_not_uncover_the_speech() -> None:
    feed = spoken("Csend a")
    assert feed.endpointer.heard(Heard("Csend", 10 * WINDOW)) is None
    result = feed.windows(15)
    assert result is not None and result.kind is Kind.QUICK


def test_settling_starts_no_earlier_than_the_silence() -> None:
    feed = Feed(Policy(settle_ms=1500))
    feed.windows(20, voiced=True)
    feed.endpointer.heard(Heard("lámpa", 10 * WINDOW))
    feed.windows(40, voiced=True)
    assert feed.windows(46) is None
    assert feed.windows(1) is not None  # 1,504 ms of silence, 2,784 ms after the last change.


@pytest.mark.parametrize("window", [(-512, 0), (0, 512), (WINDOW, WINDOW), (2 * WINDOW, WINDOW)])
def test_repeated_or_empty_window_is_an_error(window: tuple[int, int]) -> None:
    feed = Feed()
    feed.windows(1)
    with pytest.raises(ValueError, match="out of order"):
        feed.endpointer.vad(*window, False)
    assert feed.windows(1) is None


def test_the_first_decision_is_final() -> None:
    feed = spoken("Csend")
    assert feed.windows(15) is not None
    lost = feed.position + WINDOW
    assert feed.say("Csend legyen végre", final=True) is None
    assert feed.endpointer.vad(lost, lost + WINDOW, True) is None
    assert feed.endpointer.vad(0, 0, True) is None
    assert feed.endpointer.stop() is None
    assert feed.endpointer.gap() is None


def test_a_late_partial_decides_at_once_or_keeps_the_turn_open() -> None:
    feed = Feed()
    feed.windows(20, voiced=True)
    assert feed.windows(20) is None
    said = 20 * WINDOW
    assert feed.endpointer.heard(Heard("Csend", said)) == Endpoint(
        Reason.SILENCE, Kind.QUICK, 40 * WINDOW, said
    )
    longer = Feed()
    longer.windows(20, voiced=True)
    longer.windows(35)
    assert longer.endpointer.heard(Heard("Kapcsold fel a", said)) is None
    assert longer.windows(21) is None
    assert longer.windows(1) is not None


def test_text_behind_the_speech_never_earns_the_quick_hold() -> None:
    feed = Feed()
    feed.windows(20, voiced=True)
    feed.say("Csend")
    feed.windows(10, voiced=True)  # 320 ms that the recognizer has not covered.
    assert feed.windows(29) is None
    result = feed.windows(1)
    assert result is not None and result.sample - 30 * WINDOW == 960 * MS


@pytest.mark.parametrize("letter_ms", [33, 60, 120])
def test_a_short_unheard_word_ends_the_quick_hold(letter_ms: int) -> None:
    """The partial covers all but a last article."""
    for phase in range(0, WINDOW, 16):
        feed = Feed()
        end = 20 * WINDOW + phase + letter_ms * MS  # "Csend" ends at phase, "a" at end.
        feed.windows(-(-end // WINDOW), voiced=True)
        assert feed.endpointer.heard(Heard("Csend", 20 * WINDOW + phase)) is None
        assert feed.windows(29) is None, phase


def test_text_behind_the_speech_waits_until_the_recognizer_settles() -> None:
    feed = Feed()
    feed.windows(30, voiced=True)
    assert feed.windows(25) is None
    assert feed.endpointer.heard(Heard("Kapcsold fel", 15 * WINDOW)) is None
    assert feed.windows(22) is None
    result = feed.windows(1)  # 736 ms after the last change.
    assert result is not None and result.sample == 78 * WINDOW


def test_a_restless_recognizer_cannot_hold_the_turn_forever() -> None:
    feed = Feed()
    feed.windows(30, voiced=True)
    result = None
    for i in range(200):
        result = feed.windows(1) or feed.endpointer.heard(Heard(f"lámpa {i}", 10 * WINDOW))
        if result:
            break
    assert result is not None
    assert result.sample - 30 * WINDOW == 79 * WINDOW  # The first window at or after 2,500 ms.


def test_words_the_vad_missed_move_the_speech_end() -> None:
    feed = spoken("Rajzolj egy hajót")
    feed.windows(20)
    assert feed.endpointer.heard(Heard("Rajzolj egy hajót a sárkányról", 35 * WINDOW)) is None
    assert feed.windows(24) is None
    result = feed.windows(1)  # The voiced windows alone would end the turn at window 50.
    assert result is not None and result.speech_end == 35 * WINDOW


def test_repeated_text_adds_no_speech() -> None:
    feed = spoken("Kapcsold fel a lámpát")
    feed.windows(28)
    assert feed.say("Kapcsold fel a lámpát.", final=True) is None
    assert feed.say("", final=True) is None
    result = feed.windows(2)
    assert result is not None and result.speech_end == 20 * WINDOW


def test_retracted_words_only_restart_the_settle_time() -> None:
    feed = spoken("lámpa")
    feed.windows(10)
    assert feed.say("") is None
    assert feed.windows(27) is None  # EMPTY holds 1,200 ms from the unchanged speech end.
    assert feed.windows(1) == Endpoint(Reason.SILENCE, Kind.EMPTY, 58 * WINDOW, 20 * WINDOW)


def test_segments_join_and_partials_replace() -> None:
    feed = spoken("Meséld")
    assert feed.say("Meséld el.", final=True) is None
    feed.windows(20, voiced=True)
    feed.say("mikor in")
    feed.say("mikor")
    assert feed.windows(56) is None
    result = feed.windows(1)
    assert result is not None and result.kind is Kind.INCOMPLETE


def test_a_joined_command_is_not_quick() -> None:
    feed = spoken("Azt kérem.")
    feed.say("Azt kérem.", final=True)
    feed.windows(10, voiced=True)
    feed.say("csend")
    assert feed.windows(29) is None
    result = feed.windows(1)
    assert result is not None and result.kind is Kind.COMPLETE


@pytest.mark.parametrize(("pause", "needed"), [(20, 30), (30, 35), (50, 41)])
def test_a_hesitant_speaker_gets_more_time(pause: int, needed: int) -> None:
    """Longest pause plus 150 ms, from 960 up to 1,300 ms."""
    feed = spoken("Rajzolj egy")
    assert feed.windows(pause) is None
    feed.windows(10, voiced=True)
    feed.say("Rajzolj egy hajót")
    assert feed.windows(needed - 1) is None
    assert feed.windows(1) is not None


def test_recognition_ahead_of_the_timeline_is_bounded() -> None:
    feed = Feed()
    feed.windows(20, voiced=True)
    assert feed.endpointer.heard(Heard("Kapcsold fel", 10**9)) is None
    assert feed.windows(29) is None
    assert feed.windows(1) is not None
    late = Feed()
    late.windows(20, voiced=True)
    late.endpointer.heard(Heard("Csend", 10**9))
    late.windows(10, voiced=True)  # The clamped text does not cover this.
    assert late.windows(15) is None
    with pytest.raises(ValueError, match="recognition position"):
        late.endpointer.heard(Heard("x", -1))


def test_uploads_share_nothing() -> None:
    alone = [spoken("Csend").windows(100), spoken("Rajzolj egy").windows(100)]
    a, b = spoken("Csend"), spoken("Rajzolj egy")
    found: list[Endpoint | None] = [None, None]
    for _ in range(60):
        found = [old or feed.windows(1) for old, feed in zip(found, (a, b), strict=True)]
    assert found == alone


def test_text_stays_out_of_diagnostics() -> None:
    assert "sárkány" not in repr(Heard("sárkány", 1))
    assert "sárkány" not in repr(spoken("sárkány").windows(100))


@pytest.mark.parametrize(
    "change",
    [
        {"quick_ms": 0},
        {"quick_ms": True},
        {"settle_ms": -1},
        {"tolerance_ms": 1.5},
        {"quick_tolerance_ms": 151},
        {"quick_tolerance_ms": -1},
        {"quick_tolerance_ms": 32.0},
        {"quick_ms": 961},
        {"incomplete_ms": 900},
        {"adaptive_max_ms": 900},
        {"stale_ms": 1999},
        {"capture_ms": 2500},
    ],
)
def test_bad_policy(change: dict[str, int]) -> None:
    with pytest.raises(ValueError, match="invalid endpoint policy"):
        Policy(**change)  # type: ignore[arg-type]
