import json
import math
import random
import struct
import wave
from io import BytesIO

import pytest

from tools.compare.__main__ import main
from tools.compare.onset import onset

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
) -> BytesIO:
    rng = random.Random(101)
    audio = BytesIO()
    with wave.open(audio, "wb") as file:
        file.setparams((channels, width, rate, 0, "NONE", "NONE"))
        for index in range(rate * end_ms // 1000):
            ms = index * 1000 / rate
            reply_ms = ms - 203 - delay
            amplitude = 0
            if 63 <= ms < 203 or 0 <= reply_ms < 85 or 130 <= reply_ms < 190:
                amplitude = 9000
            if 190 <= reply_ms < 214:
                amplitude = 3000
            value = int(amplitude * math.sin(2 * math.pi * 500 * ms / 1000))
            value += rng.randint(-noise, noise)
            if int(ms) == 254:
                value += 12000
            file.writeframesraw(struct.pack("<h", value)[:width] * channels)
    audio.seek(0)
    return audio


@pytest.mark.parametrize("rate", [16000, 24000, 48000])
@pytest.mark.parametrize("noise", [0, 650])
def test_delay_and_final_tail(rate: int, noise: int) -> None:
    marks = onset(recording(rate, noise))
    start, answer, tail = marks[SPEECH], marks[ANSWER], marks[TAIL]
    assert start is not None and answer is not None and tail is not None
    assert abs(answer - start - 100000) <= 10000
    assert abs(start - 203001) <= 5000
    assert abs(answer - 303001) <= 5000
    assert abs(tail - 517001) <= 5000


def test_censored_audio() -> None:
    assert set(onset(recording(16000, 500, 60)).values()) == {None}
    speech = onset(recording(16000, 500, 288))
    assert speech[SPEECH] is not None and speech[ANSWER] is speech[TAIL] is None
    cut = onset(recording(16000, 500, 360))
    assert cut[ANSWER] is not None and cut[TAIL] is None


@pytest.mark.parametrize("rate,channels,width", [(16000, 2, 2), (16000, 1, 1), (8000, 1, 2)])
def test_wrong_format(rate: int, channels: int, width: int) -> None:
    with pytest.raises(ValueError, match="unsupported format"):
        onset(recording(rate, channels=channels, width=width))


def test_onset_cli(monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]) -> None:
    monkeypatch.setattr("sys.stdin", type("Input", (), {"buffer": recording(24000)})())
    assert main(["onset", "-"]) == 0
    result = json.loads(capsys.readouterr().out)
    assert result.keys() == {SPEECH, ANSWER, TAIL}
    assert all(type(v) is int for v in result.values())


def test_nonuniform_delay() -> None:
    marks = onset(recording(24000, noise=650, end_ms=800, delay=237))
    speech, answer = marks[SPEECH], marks[ANSWER]
    assert speech is not None and answer is not None
    assert abs(answer - speech - 237000) <= 10000
