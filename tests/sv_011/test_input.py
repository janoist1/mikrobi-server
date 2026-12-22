"""Sample-accurate uplink checks using synthetic signals and the real codec."""

from array import array
from copy import copy
from dataclasses import dataclass, field

import pytest

from mikrobi.media.codec.opus import Decoder, Encoder, Format
from mikrobi.media.input.stream import Audio, Decision, Gap, InputStream, Silence
from mikrobi.media.input.vad import EnergyVad, ScriptedVad


@dataclass
class Probe:
    windows: list[tuple[float, ...]] = field(default_factory=list)

    def voiced(self, window: tuple[float, ...]) -> bool:
        assert len(window) == 512
        self.windows.append(window)
        return True


def tone(count: int, level: int) -> bytes:
    return array("h", (level if i % 40 < 20 else -level for i in range(count))).tobytes()


def packets(ms: int, levels: list[int]) -> list[bytes]:
    encoder = Encoder(Format(16000, ms))
    try:
        return [encoder.encode(tone(ms * 16, level)) for level in levels]
    finally:
        encoder.close()


@pytest.mark.parametrize("ms", [20, 40, 60])
@pytest.mark.parametrize("tail", [1, 0, 173])
def test_sample_conservation(ms: int, tail: int) -> None:
    probe = Probe()
    stream = InputStream(ms, vad_factory=lambda: probe, gain=4.0)
    reference = Decoder(Format(16000, ms))
    size = ms * 16
    expected = b""
    decisions: list[Decision] = []
    for i, packet in enumerate(packets(ms, [12000, 0, 450, 32000] * 4 + [2000])):
        valid = tail if i == 16 and tail else None
        pcm = reference.decode(packet)[: 2 * (valid or size)]
        result = stream.packet(packet, valid_samples=valid)
        assert result.start == len(expected) // 2
        assert result.pcm == pcm
        expected += pcm
        decisions.extend(result.windows)
        assert len(decisions) == len(expected) // 1024
    reference.close()
    decisions.extend(stream.finish())
    n = 16 * size + (tail or size)
    assert decisions == [Decision(i, min(i + 512, n), True) for i in range(0, n, 512)]
    gained = [max(-1.0, min(1.0, sample / 8192)) for sample in array("h", expected)]
    assert [x for window in probe.windows for x in window] == gained + [0.0] * (-n % 512)
    with pytest.raises(RuntimeError):
        stream.finish()


def test_explicit_silence_and_gap() -> None:
    probe = Probe()
    stream = InputStream(20, vad_factory=lambda: probe)
    first = stream.silence(320)
    assert isinstance(first, Silence)
    assert first.start == 0 and first.pcm == bytes(640) and first.windows == ()
    second = stream.silence(4800)
    assert second.start == 320 and second.pcm == bytes(9600)
    assert len(second.windows) == 10
    assert probe.windows == [(0.0,) * 512] * 10
    stream.packet(b"\x08")
    assert stream.gap() == Gap(5440)
    assert len(probe.windows) == 10
    with pytest.raises(RuntimeError):
        stream.packet(b"\x08")
    with pytest.raises(RuntimeError):
        stream.finish()


def test_labeled_onset_and_silence() -> None:
    stream = InputStream(20)
    decisions: list[Decision] = []
    for packet in packets(20, [0] * 8 + [6000] * 8 + [0] * 16):
        decisions.extend(stream.packet(packet).windows)
    assert stream.finish() == ()
    assert [d.voiced for d in decisions[:5]] == [False] * 5
    assert all(d.voiced for d in decisions[5:10])
    assert not any(d.voiced for d in decisions[-5:])


def test_energy_tracks_background() -> None:
    detector = EnergyVad()
    for _ in range(40):
        assert not detector.voiced((0.008,) * 512)
    assert not detector.voiced((0.016,) * 512)
    assert EnergyVad().voiced((0.016,) * 512)
    assert detector.voiced((0.2,) * 512)
    assert not detector.voiced((0.0,) * 512)


def test_interleaved_streams() -> None:
    a = packets(40, [0, 14000, 200, 3200, 0, 0])
    b = packets(40, [450, 0, 110, 0, 7100, 0])

    def run(data: list[bytes]) -> tuple[list[Audio], tuple[Decision, ...]]:
        stream = InputStream(40)
        return [stream.packet(packet) for packet in data], stream.finish()

    expected_a, expected_b = run(a), run(b)
    first, second = InputStream(40), InputStream(40)
    actual_a, actual_b = [], []
    for left, right in zip(a, b, strict=True):
        actual_a.append(first.packet(left))
        actual_b.append(second.packet(right))
    assert (actual_a, first.finish()) == expected_a
    assert (actual_b, second.finish()) == expected_b


def test_default_noise_floor_stays_with_its_stream() -> None:
    # This onset clears the initial floor but not the adapted background.
    onset = packets(40, [520])[0]
    reference = InputStream(40)
    expected = reference.packet(onset).windows
    reference.close()
    assert expected == (Decision(0, 512, True),)

    first, second = InputStream(40), InputStream(40)
    try:
        *background, continuation = packets(40, [240] * 40 + [520])
        for packet in background:
            assert not any(d.voiced for d in first.packet(packet).windows)
        assert second.packet(onset).windows == expected
        assert not first.packet(continuation).windows[0].voiced
    finally:
        first.close()
        second.close()


def test_script_and_failure_retirement() -> None:
    def scripted() -> ScriptedVad:
        return ScriptedVad((True, False))

    a, b = InputStream(40, vad_factory=scripted), InputStream(40, vad_factory=scripted)
    assert a.silence(640).windows == (Decision(0, 512, True),)
    assert a.silence(640).windows == (Decision(512, 1024, False),)
    with pytest.raises(RuntimeError, match="exhausted"):
        a.silence(640)
    with pytest.raises(RuntimeError, match="closed"):
        a.silence(640)
    assert b.silence(640).windows == (Decision(0, 512, True),)
    assert b.finish() == (Decision(512, 640, False),)


def test_cancel_discards_and_fences() -> None:
    probe = Probe()
    stream = InputStream(20, vad_factory=lambda: probe)
    with pytest.raises(TypeError):
        copy(stream)
    stream.packet(b"\x08")
    stream.close()
    stream.close()
    with pytest.raises(RuntimeError):
        stream.silence(320)
    with pytest.raises(RuntimeError):
        stream.gap()
    with pytest.raises(RuntimeError):
        stream.finish()
    with pytest.raises(RuntimeError):
        stream.packet(b"\x08")
    assert probe.windows == []
    assert InputStream(20).finish() == ()


def test_invalid_packet_cannot_resume() -> None:
    stream = InputStream(20)
    stream.packet(b"\x08")
    with pytest.raises(ValueError):
        stream.packet(b"")
    with pytest.raises(RuntimeError):
        stream.finish()


def test_bad_window_consumes_no_state() -> None:
    for detector in (EnergyVad(), ScriptedVad((True,))):
        with pytest.raises(ValueError):
            detector.voiced((0.2,) * 511)
        assert detector.voiced((0.2,) * 512)


@pytest.mark.parametrize("n", [-1, 0, 319, 320, 641, 5120])
def test_bad_silence(n: int) -> None:
    stream = InputStream(40)
    with pytest.raises(ValueError):
        stream.silence(n)
    with pytest.raises(RuntimeError):
        stream.finish()


@pytest.mark.parametrize("n", [-1, 0, 320, 321])
def test_bad_trim(n: int) -> None:
    stream = InputStream(20)
    with pytest.raises(ValueError):
        stream.packet(b"\x08", valid_samples=n)
    with pytest.raises(RuntimeError):
        stream.finish()


@pytest.mark.parametrize("silence", [False, True])
def test_trim_is_final(silence: bool) -> None:
    stream = InputStream(20)
    stream.packet(b"\x08", valid_samples=319)
    with pytest.raises(RuntimeError):
        if silence:
            stream.silence(320)
        else:
            stream.packet(b"\x08")
    stream.close()


@pytest.mark.parametrize("gain", [float("inf"), float("nan"), 0.0, -0.5])
def test_bad_gain(gain: float) -> None:
    with pytest.raises(ValueError):
        InputStream(20, gain=gain)
