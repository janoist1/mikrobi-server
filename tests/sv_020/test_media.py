"""Executable ownership, ordering and binary layout contracts."""

import struct
from pathlib import Path
from unittest.mock import patch

import pytest
from hypothesis import given
from hypothesis import strategies as st

from mikrobi.adapters.v1.media.streams import Streams
from mikrobi.adapters.v1.media.wire import (
    HEADER_BYTES,
    SCHEMA_DIGEST,
    UINT32,
    Header,
    MediaError,
    MediaGap,
)
from mikrobi.media.codec.opus import Decoder, Encoder, Format
from mikrobi.media.input.stream import InputStream
from tools.schema.check import check


def packet(
    seq: int = 0, sample: int = 0, stream: int = 1, tail: bool = False, payload: bytes = b"H"
) -> bytes:
    return struct.pack(">BBHIII", 1, tail, 0, stream, seq, sample) + payload


def test_binary_binding() -> None:
    pin = check(Path("contracts"))
    assert pin.digest == SCHEMA_DIGEST
    layout = pin.binary
    assert layout["header_bytes"] == HEADER_BYTES == 16
    assert layout["byte_order"] == "big"
    assert layout["final_mask"] == 1
    assert layout["payload_min"] == layout["channels"] == 1
    assert layout["pcm_sample_bytes"] == layout["stream_step"] == 2
    assert layout["cap_min"] == 512 and layout["cap_max"] == 1275
    for way, d in layout["directions"].items():
        up = way == "up"
        assert d["sender"] == ("D" if up else "S")
        assert d["first_stream"] == (1 if up else 2)
        assert d["parity"] == int(up)
        for ms, n in d["samples"].items():
            session = Streams(int(ms), int(ms))
            fmt = session.up if up else session.down
            assert (fmt.rate, fmt.samples) == (d["rate_hz"], n)
    # Independent FW-018 schema_test.cpp known answer.
    h = Header(0x01020304, UINT32 - 1, 0x80000001, True)
    raw = h.encode(b"H", Format(24000, 20))
    assert raw[:16] == bytes.fromhex("0101000001020304fffffffe80000001")
    for field in layout["fields"]:
        start = field["offset"]
        value = int.from_bytes(raw[start : start + field["width"]], layout["byte_order"])
        assert field["minimum"] <= value <= field["maximum"]
        assert (
            value
            == {
                "kind": 1,
                "flags": 1,
                "reserved": 0,
                "stream": h.stream,
                "seq": h.seq,
                "sample": h.sample,
            }[field["field"]]
        )


@given(
    st.integers(1, UINT32),
    st.integers(0, UINT32 - 1),
    st.integers(0, UINT32 - 480),
    st.booleans(),
    st.binary(max_size=100),
)
def test_round_trip(stream: int, seq: int, sample: int, tail: bool, data: bytes) -> None:
    fmt = Format(16000 if stream % 2 else 24000, 20)
    h = Header(stream, seq, sample, tail)
    raw = h.encode(b"H" + data, fmt)
    assert raw == packet(seq, sample, stream, tail, b"H" + data)
    assert Header.parse(raw, fmt) == h


@given(st.binary(max_size=15), st.integers(512, 1275), st.integers(1, 100))
def test_length_precedence(short: bytes, cap: int, excess: int) -> None:
    fmt = Format(16000, 20, cap)
    with pytest.raises(MediaError, match="invalid_media"):
        Header.parse(short, fmt)
    with pytest.raises(MediaError, match="too_large"):
        Header.parse(bytes(16 + cap + excess), fmt)


@pytest.mark.parametrize(
    "h",
    [
        Header(0, 0, 0),
        Header(2, 0, 0),
        Header(UINT32 + 2, 0, 0),
        Header(1, UINT32, 0),
        Header(1, -1, 0),
        Header(1, 0, -1),
        Header(1, 0, UINT32 - 319),
    ],
)
def test_sender_never_wraps(h: Header) -> None:
    with pytest.raises(ValueError):
        h.encode(b"H", Format(16000, 20))


# Synthetic packet bodies from FW-018's Opus framing cases.
@pytest.mark.parametrize(
    ("ms", "body", "valid"),
    [
        (20, b"\x42\x01xy", True),
        (20, b"\x42\x01x", True),
        (20, b"\x42\xfc\0" + b"x" * 252, True),
        (20, b"\x42\xfc\0" + b"x" * 251, False),
        (60, b"\xdb\x43\xff\0" + b"x" * 254, True),
        (20, b"\x42\x02x", False),
        (20, b"\x42\xfc", False),
        (20, b"\x63\x82\x01xy", True),
        (60, b"\xdb\x43\x01xyzp", True),
        (60, b"\xdb\x43\xff", False),
        (60, b"\xdb\x43\x02p", False),
        (60, b"\xdb\x83\x04x", False),
        (20, b"\x83\x08", True),
        (20, b"\x78", True),
        (20, b"\x7c", False),
        (60, b"\xdb\x07", False),
        (60, b"\xdb", False),
        (20, b"H" * 1276, False),
    ],
    ids=[f"opus-{i}" for i in range(18)],
)
def test_firmware_opus(ms: int, body: bytes, valid: bool) -> None:
    session = Streams(ms, ms, 1275)
    session.open_playback(1, 2)
    raw = packet(stream=2, payload=body)
    if valid:
        frame = session.commit(raw)
        assert frame and frame.header.encode(body, session.down) == raw
    else:
        with pytest.raises(MediaError):
            session.commit(raw)
        with pytest.raises(ValueError):
            Header(2, 0, 0).encode(body, session.down)
    session.close()


def test_med_order_and_terminal_failure() -> None:
    session = Streams(20, 60)
    session.open_upload(1, 1)
    with patch.object(Decoder, "decode") as decode:
        with pytest.raises(MediaError, match="invalid_media"):
            session.receive(packet(seq=3, payload=b"L"))
        decode.assert_not_called()
    with pytest.raises(RuntimeError):
        session.open_upload(2, 3)
    assert not session.busy
    session.close()


@pytest.mark.parametrize("ms", [20, 40, 60])
def test_prefix_history_and_tail(ms: int) -> None:
    session = Streams(ms, 20)
    n = session.up.samples
    encoder = Encoder(session.up)
    bodies = [encoder.encode(bytes([i, 0]) * n) for i in (27, 56, 84)]
    encoder.close()
    reference = Decoder(session.up)
    expected = [reference.decode(body) for body in bodies]
    reference.close()
    for turn, stream in ((1, 1), (2, 3)):
        session.open_upload(turn, stream, n + 1)
        for i in range(2):
            raw = packet(i, n * i, stream, payload=bodies[i])
            frame = session.receive(raw)
            assert frame and frame.audio and frame.audio.start == i * n
            assert frame.audio.pcm == expected[i]
            assert session.receive(raw) is None
        tail = packet(2, 2 * n, stream, True, bodies[-1])
        held = session.receive(tail)
        assert held and held.audio is None
        assert session.receive(tail) is None
        end = session.listen_close(turn, stream, "limit", 3, 2 * n + 13)
        assert end and end.audio and end.audio.pcm == expected[-1][:26]
        assert end.audio.start == 2 * n and end.trimmed == n - 13
        assert end.windows[-1].end == 2 * n + 13
        assert session.listen_close(turn, stream, "limit", 3, 2 * n + 13) is None
        assert session.receive(tail) is None
    assert session.discarded == 10


def test_receiver_drops_tail_and_preserves_crossing() -> None:
    session = Streams(20, 60)
    session.open_upload(1, 1)
    with patch.object(InputStream, "packet") as decode:
        assert session.receive(packet(tail=True))
        end = session.stop_upload(1, 1, "timeout")
        assert end and (end.packets, end.samples, end.audio) == (0, 0, None)
        assert session.listen_close(1, 1, "stop", 1, 1) is None
        decode.assert_not_called()
    with pytest.raises(MediaError):
        session.listen_close(1, 1, "stop", 1, 2)


def test_late_fence_and_socket_isolation() -> None:
    left, right = Streams(20, 20), Streams(20, 20)
    for session in (left, right):
        session.open_upload(1, 1)
        assert session.receive(packet())
    left.fence(1)
    left.fence(1)
    left.open_upload(2, 3)
    left.fence(1)
    assert left.receive(packet(payload=b"")) is None
    assert left.receive(packet(stream=3))
    assert right.receive(packet(1, 320))
    assert (left.discarded, right.discarded) == (1, 0)
    left.close()
    right.close()


def test_crossed_open_and_stream_exhaustion() -> None:
    session = Streams(20, 20)
    session.fence(1)
    session.retire_crossed_upload(1, 1)
    assert session.receive(packet()) is None
    with pytest.raises(MediaError):
        session.retire_crossed_upload(1, 3)
    session = Streams(20, 20)
    session._up.stream = UINT32 - 2
    session.open_upload(1, UINT32)
    assert session.receive(packet(stream=UINT32))
    session.fence(1)
    with pytest.raises(MediaError):
        session.open_upload(2, 1)


def test_silence_bounds_and_wrap() -> None:
    session = Streams(20, 20, silence=True)
    session.open_upload(1, 1)
    for i in range(64):
        span = session.silence(1, 1, i * 640, 640)
        assert span and span.pcm == bytes(1280)
    assert session.receive(packet(0, 40960))
    session._up.samples = UINT32 - 320
    assert session.silence(1, 1, UINT32 - 320, 320)
    with pytest.raises(MediaGap):
        session.silence(1, 1, UINT32, 320)
    assert not session.busy
    assert session.silence(1, 1, 0, 320) is None


def test_downlink_commit_boundary() -> None:
    session = Streams(20, 60)
    session.open_playback(1, 2)
    raw = session.prepare(1, 2, b"X", final=True)
    assert raw == packet(stream=2, tail=True, payload=b"X")
    assert session.prepare(1, 2, b"X", final=True) == raw
    assert session.commit(raw)
    assert session.commit(raw) is None
    assert session.media_end(1, 2, 1, 1)
    assert session.busy
    assert session.playout(1, 2, 1, 1, 0, 0, True)
    session.open_playback(1, 4)
    assert session.media_end(1, 2, 1, 1) is None
    assert not session.playout(1, 2, 1, 1, 0, 0, True)
    assert session.prepare(1, 2, b"X") is None
    assert not session.valid_report(1, 2, 1, crossed=False)
    assert session.valid_report(1, 2, 1, crossed=True)
    session.fence(1)
    assert session.prepare(1, 4, b"X") is None
    assert session.commit(packet(stream=4, payload=b"X")) is None


@given(
    st.lists(
        st.sampled_from(["packet", "repeat", "silence", "gap", "fence", "tail"]),
        min_size=1,
        max_size=30,
    )
)
def test_ordered_events(events: list[str]) -> None:
    session = Streams(20, 20, silence=True)
    turn = stream = 1
    session.open_upload(turn, stream)
    packets = samples = 0
    last = None
    for action in events:
        raw = packet(packets, samples, stream, action == "tail")
        if action == "packet":
            frame = session.receive(raw)
            assert frame and frame.audio and frame.audio.start == samples
            packets += 1
            samples += 320
            last = raw
        elif action == "repeat" and last:
            assert session.receive(last) is None
        elif action == "silence":
            assert session.silence(turn, stream, samples, 320)
            samples += 320
        elif action != "repeat":
            if action == "gap":
                with pytest.raises(MediaGap):
                    session.receive(packet(packets + 1, samples, stream))
            elif action == "tail":
                assert session.receive(raw)
                end = session.listen_close(turn, stream, "stop", packets + 1, samples + 319)
                assert end and end.samples == samples + 319
            else:
                session.fence(turn)
            assert session.receive(raw) is None
            turn += 1
            stream += 2
            session.open_upload(turn, stream)
            packets = samples = 0
            last = None
    session.close()
