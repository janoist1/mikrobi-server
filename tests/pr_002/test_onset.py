import json
import math
import random
import struct
import wave
from io import BytesIO

import pytest

from tools.compare.__main__ import main
from tools.compare.onset import OVERRUN_US, onset

SPEECH = "recorder_speech_end"
ANSWER = "recorder_first_audible_answer"
TAIL = "recorder_speaker_tail"


def recording(
    rate: int,
    noise: int = 0,
    end_ms: int = 560,
    channels: int = 1,
    width: int = 2,
    delay: int = 100,
    gap: int = 0,
    dc: int = 0,
    extra_us: int = 0,
    decay_ms: int = 0,
) -> BytesIO:
    rng = random.Random(101)
    reference_end = 203 + gap + extra_us / 1000
    audio = BytesIO()
    with wave.open(audio, "wb") as file:
        file.setparams((channels, width, rate, 0, "NONE", "NONE"))
        for index in range(rate * end_ms // 1000):
            ms = index * 1000 / rate
            reply_ms = ms - reference_end - delay
            amplitude = 0
            if (
                63 <= ms < 133
                or 133 + gap <= ms < reference_end
                or 0 <= reply_ms < 85
                or 130 <= reply_ms < 190
            ):
                amplitude = 9000
            if reference_end <= ms < reference_end + decay_ms:
                amplitude = int(9000 * math.exp(-2 * (ms - reference_end) / decay_ms))
            if 190 <= reply_ms < 214:
                amplitude = 3000
            value = int(amplitude * math.sin(2 * math.pi * 500 * ms / 1000))
            value += dc + rng.randint(-noise, noise)
            if int(ms) == 254:
                value += 12000
            file.writeframesraw(struct.pack("<h", value)[:width] * channels)
    audio.seek(0)
    return audio


@pytest.mark.parametrize("rate", [16000, 24000, 48000])
@pytest.mark.parametrize("noise", [0, 650])
def test_delay_and_final_tail(rate: int, noise: int) -> None:
    marks = onset(recording(rate, noise), reference_us=140000)
    start, answer, tail = marks[SPEECH], marks[ANSWER], marks[TAIL]
    assert start is not None and answer is not None and tail is not None
    assert abs(answer - start - 100000) + OVERRUN_US <= 10000
    assert abs(start - 203001) <= 5000
    assert abs(answer - 303001) <= 5000
    assert abs(tail - 517001) <= 5000


def test_censored_audio() -> None:
    assert set(onset(recording(16000, 500, 60), reference_us=140000).values()) == {None}
    speech = onset(recording(16000, 500, 288), reference_us=140000)
    assert speech[SPEECH] is not None and speech[ANSWER] is speech[TAIL] is None
    cut = onset(recording(16000, 500, 360), reference_us=140000)
    assert cut[ANSWER] is not None and cut[TAIL] is None


@pytest.mark.parametrize("rate,channels,width", [(16000, 2, 2), (16000, 1, 1), (8000, 1, 2)])
def test_wrong_format(rate: int, channels: int, width: int) -> None:
    with pytest.raises(ValueError, match="unsupported format"):
        onset(recording(rate, channels=channels, width=width), reference_us=140000)


def test_onset_cli(monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]) -> None:
    monkeypatch.setattr("sys.stdin", type("Input", (), {"buffer": recording(24000)})())
    assert main(["onset", "-", "--reference-us", "140000"]) == 0
    result = json.loads(capsys.readouterr().out)
    assert result.keys() == {SPEECH, ANSWER, TAIL}
    assert all(type(v) is int for v in result.values())


def test_nonuniform_delay() -> None:
    marks = onset(recording(24000, noise=650, end_ms=800, delay=237), reference_us=140000)
    speech, answer = marks[SPEECH], marks[ANSWER]
    assert speech is not None and answer is not None
    assert abs(answer - speech - 237000) <= 10000


@pytest.mark.parametrize("gap", [50, 116, 170, 400, 500, 900])
def test_internal_pause_is_not_answer(gap: int) -> None:
    audio = recording(16000, noise=100, gap=gap, delay=1500, end_ms=2100 + gap)
    marks = onset(audio, reference_us=(140 + gap) * 1000)
    speech, answer = marks[SPEECH], marks[ANSWER]
    assert speech is not None and answer is not None
    assert abs(answer - speech - 1500000) <= 10000


def test_straddling_reference_is_unknown() -> None:
    assert set(onset(recording(16000), reference_us=90000).values()) == {None}


def test_noise_above_fixed_floor() -> None:
    marks = onset(recording(16000, noise=1700), reference_us=140000)
    answer = marks[ANSWER]
    assert answer is not None and abs(answer - 303001) <= 5000


def test_dc_offset() -> None:
    marks = onset(recording(16000, dc=3000), reference_us=140000)
    answer = marks[ANSWER]
    assert answer is not None and abs(answer - 303001) <= 5000


def test_bridge_short_gap() -> None:
    marks = onset(recording(16000, delay=25), reference_us=140000)
    assert set(marks.values()) == {None}


def test_separate_longer_gap() -> None:
    marks = onset(recording(16000, delay=65), reference_us=140000)
    answer = marks[ANSWER]
    assert answer is not None and abs(answer - 268001) <= 5000


def test_cli_requires_reference(
    capsys: pytest.CaptureFixture[str], monkeypatch: pytest.MonkeyPatch
) -> None:
    for args in ([], ["--reference-us", "0"]):
        monkeypatch.setattr("sys.stdin", type("Input", (), {"buffer": recording(24000)})())
        assert main(["onset", "-", *args]) == 2
        assert capsys.readouterr().out == ""


@pytest.mark.parametrize("rate", [16000, 24000, 48000])
@pytest.mark.parametrize("extra_us,decay_ms", [(500, 0), (0, 5)])
def test_reference_overrun(rate: int, extra_us: int, decay_ms: int) -> None:
    audio = recording(rate, extra_us=extra_us, decay_ms=decay_ms)
    marks = onset(audio, reference_us=140000 + extra_us)
    speech, answer = marks[SPEECH], marks[ANSWER]
    assert speech is not None and answer is not None
    # Charge the entire tolerance against the original 10 ms calibration budget.
    assert OVERRUN_US == 5000
    assert abs(answer - speech - 100000) + OVERRUN_US <= 10000
    assert speech > 203000
    if decay_ms:
        assert speech > 205000


def test_overrun_beyond_one_window_is_unknown() -> None:
    assert onset(recording(16000), reference_us=135000)[ANSWER] is not None
    assert set(onset(recording(16000), reference_us=134999).values()) == {None}
