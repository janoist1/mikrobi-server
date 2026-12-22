"""Real mono Opus in both directions. No codec or source media fixtures."""

from array import array
from copy import copy
from unittest.mock import patch

import pytest
from hypothesis import given
from hypothesis import strategies as st

from mikrobi.media.codec.opus import Decoder, Encoder, Format, inspect_packet
from tests.pr_005.wire import well_formed

UP = Format(16000, 20)


@pytest.mark.parametrize("rate", [16000, 24000])
@pytest.mark.parametrize("ms", [20, 40, 60])
def test_real_opus(rate: int, ms: int) -> None:
    fmt = Format(rate, ms, 512)
    encoder, decoder = Encoder(fmt), Decoder(fmt)
    count = rate * ms // 1000
    assert fmt.samples == count
    pcm = array("h", ([8000] * 20 + [-8000] * 20) * (count // 40)).tobytes()
    try:
        packet = encoder.encode(pcm)
        assert 1 <= len(packet) <= 512
        assert well_formed(packet, ms)
        decoded = decoder.decode(packet)
        assert len(decoded) == 2 * count and any(decoded)
    finally:
        encoder.close()
        decoder.close()


def test_stream_history() -> None:
    signal = array("h", ([6000] * 20 + [-6000] * 20) * 8).tobytes()
    a, b = Encoder(UP), Encoder(UP)
    left, right = Decoder(UP), Decoder(UP)
    try:
        first = a.encode(signal)
        assert b.encode(signal) == first
        second = a.encode(signal)
        assert second != first and b.encode(signal) == second
        left.decode(first)
        assert left.decode(second) != right.decode(second)
    finally:
        a.close()
        b.close()
        left.close()
        right.close()


@given(st.binary(max_size=1276), st.sampled_from([20, 40, 60]), st.integers(512, 1275))
def test_packet_layout(packet: bytes, ms: int, cap: int) -> None:
    try:
        inspect_packet(packet, Format(24000, ms, cap))
        accepted = True
    except ValueError:
        accepted = False
    assert accepted == (len(packet) <= cap and well_formed(packet, ms))


def test_toc_multiple_frames_and_cap() -> None:
    inspect_packet(b"\x08", UP)
    inspect_packet(b"\x01", UP)  # two 10 ms frames
    inspect_packet(b"\x0b\x03", Format(16000, 60))
    inspect_packet(b"\x08" + bytes(511), UP)
    inspect_packet(b"\x08" + bytes(1274), Format(24000, 20, 1275))


@pytest.mark.parametrize(
    "packet",
    [
        b"",
        b"\x0c",
        b"\x00",
        b"\x09",
        b"\x08" + bytes(512),
        b"\x01\x00",
        b"\x02\xff",
        b"\x03",
        b"\x03\x42\xff",
        b"\x03\x82\x04",
    ],
)
def test_reject_before_decode(packet: bytes) -> None:
    decoder = Decoder(UP)
    with patch("opuslib_next.api.decoder.decode", return_value=bytes(640)) as native:
        with pytest.raises(ValueError, match="Opus"):
            decoder.decode(packet)
        native.assert_not_called()
    with pytest.raises(RuntimeError):
        decoder.decode(b"\x08")


@pytest.mark.parametrize("size", [0, 638, 639, 641, 642, 1280])
def test_reject_before_encode(size: int) -> None:
    encoder = Encoder(UP)
    with patch("opuslib_next.api.encoder.encode", return_value=b"\x08") as native:
        with pytest.raises(ValueError, match="PCM"):
            encoder.encode(bytes(size))
        native.assert_not_called()
    with pytest.raises(RuntimeError):
        encoder.encode(bytes(640))


@pytest.mark.parametrize("size", [0, 639, 641])
def test_decoded_length(size: int) -> None:
    decoder = Decoder(UP)
    with patch("opuslib_next.api.decoder.decode", return_value=bytes(size)):
        with pytest.raises(ValueError, match="PCM"):
            decoder.decode(b"\x08")
    with pytest.raises(RuntimeError):
        decoder.decode(b"\x08")


def test_encoder_cap_and_output_check() -> None:
    encoder = Encoder(Format(24000, 60, 700))
    with patch("opuslib_next.api.encoder.encode", return_value=b"\x18" + bytes(700)) as native:
        with pytest.raises(ValueError):
            encoder.encode(bytes(2880))
        assert native.call_args.args[2:] == (1440, 700)
    encoder.close()


def test_explicit_close_once() -> None:
    # Fake handles keep a double-destroy regression from corrupting the test process.
    with (
        patch("opuslib_next.api.encoder.create_state"),
        patch("opuslib_next.api.encoder.encoder_ctl"),
        patch("opuslib_next.api.decoder.create_state"),
        patch("opuslib_next.api.encoder.destroy") as enc,
        patch("opuslib_next.api.decoder.destroy") as dec,
    ):
        encoder, decoder = Encoder(UP), Decoder(UP)
    with pytest.raises(TypeError):
        copy(encoder)
    with pytest.raises(TypeError):
        copy(decoder)
    for _ in range(2):
        encoder.close()
        decoder.close()
    enc.assert_called_once()
    dec.assert_called_once()
    with pytest.raises(RuntimeError):
        encoder.encode(bytes(640))
    with pytest.raises(RuntimeError):
        decoder.decode(b"\x08")


def test_native_failure_is_terminal() -> None:
    from opuslib_next import OpusError  # type: ignore[import-untyped]

    decoder = Decoder(UP)
    with patch("opuslib_next.api.decoder.decode", side_effect=OpusError(-4)):
        with pytest.raises(ValueError, match="^invalid Opus data$"):
            decoder.decode(b"\x08")
    with pytest.raises(RuntimeError):
        decoder.decode(b"\x08")
    with (
        patch("opuslib_next.api.encoder.create_state") as create,
        patch("opuslib_next.api.encoder.encoder_ctl", side_effect=OpusError(-1)),
        patch("opuslib_next.api.encoder.destroy") as destroy,
    ):
        with pytest.raises(OpusError):
            Encoder(UP)
        destroy.assert_called_once_with(create.return_value)


@pytest.mark.parametrize(
    "args", [(8000, 20, 512), (16000, 10, 512), (24000, 60, 511), (16000, 40, 1276)]
)
def test_bad_format(args: tuple[int, int, int]) -> None:
    with pytest.raises(ValueError):
        Format(*args)
