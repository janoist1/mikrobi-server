"""What the vectors and the walk leave open: real audio, bytes, failures and wrap."""

import struct
from collections.abc import Iterator
from itertools import pairwise
from pathlib import Path
from unittest.mock import patch

import pytest
from hypothesis import given
from hypothesis import strategies as st

from mikrobi.adapters.v1.media import tracks
from mikrobi.adapters.v1.media.streams import Streams
from mikrobi.adapters.v1.media.wire import HEADER_BYTES, UINT32, Header, MediaError, MediaGap
from mikrobi.media.codec.opus import Decoder, Encoder, Format
from mikrobi.media.input.stream import InputStream
from mikrobi.media.input.vad import EnergyVad, ScriptedVad
from tools.schema.check import check

# The approved schema-v1.0. A new pin needs a review of this binding.
SCHEMA = "5da8255984d1b8958cba6cad7c2756659f00225efa37668fb795c3a41858f7f0"


def packet(
    seq: int = 0, sample: int = 0, stream: int = 1, final: bool = False, payload: bytes = b"H"
) -> bytes:
    return struct.pack(">BBHIII", 1, final, 0, stream, seq, sample) + payload


# Bytes and schema


def test_binding_matches_the_pinned_schema() -> None:
    pin = check(Path("contracts"))
    layout = pin.binary
    assert pin.digest == SCHEMA
    # The known answer that FW-018 checks for its own writer.
    header = Header(0x01020304, UINT32 - 1, 0x80000001, True)
    raw = header.encode(b"H", Format(24000, 20))
    assert raw == bytes.fromhex("0101000001020304fffffffe80000001") + b"H"
    shown = {"kind": 1, "flags": layout["final_mask"], "reserved": 0}
    shown |= {"stream": header.stream, "seq": header.seq, "sample": header.sample}
    for field in layout["fields"]:
        part = raw[field["offset"] : field["offset"] + field["width"]]
        assert int.from_bytes(part, layout["byte_order"]) == shown.pop(field["field"])
    assert not shown and len(raw) == layout["header_bytes"] + layout["payload_min"]
    assert HEADER_BYTES == layout["header_bytes"]
    for cap, outside in ((layout["cap_min"], -1), (layout["cap_max"], 1)):
        assert Header.parse(raw[:16] + bytes(cap), cap) == header
        with pytest.raises(ValueError):
            Streams(20, 20, cap + outside)


@pytest.mark.parametrize("ms", [20, 40, 60])
def test_directions_match_the_pinned_schema(ms: int) -> None:
    directions = check(Path("contracts")).binary["directions"]
    streams = Streams(ms, ms)
    for way, fmt in (("up", streams.up), ("down", streams.down)):
        assert (fmt.rate, fmt.samples) == (
            directions[way]["rate_hz"],
            directions[way]["samples"][str(ms)],
        )
    first = directions["up"]["first_stream"], directions["down"]["first_stream"]
    assert streams.open_upload(first[0])
    streams.fence()
    assert streams.next_playback == first[1] and streams.open_playback(first[1])


@given(
    st.integers(1, UINT32),
    st.integers(0, UINT32 - 1),
    st.integers(0, UINT32 - 480),
    st.booleans(),
    st.binary(max_size=100),
)
def test_round_trip(stream: int, seq: int, sample: int, final: bool, data: bytes) -> None:
    fmt = Format(16000 if stream % 2 else 24000, 20)
    header = Header(stream, seq, sample, final)
    raw = header.encode(b"H" + data, fmt)
    assert raw == packet(seq, sample, stream, final, b"H" + data)
    assert Header.parse(raw, fmt.max_payload) == header


@pytest.mark.parametrize(
    "header",
    [
        Header(0, 0, 0),
        Header(1, 0, 0),
        Header(UINT32 + 1, 0, 0),
        Header(2, UINT32, 0),
        Header(2, -1, 0),
        Header(2, 0, -1),
        Header(2, 0, UINT32 - 479),
    ],
)
def test_sender_refuses_what_would_wrap(header: Header) -> None:
    fmt = Format(24000, 20)
    assert Header(2, UINT32 - 1, UINT32 - 480).encode(b"H", fmt)
    with pytest.raises(ValueError):
        header.encode(b"H", fmt)


# The Opus framing cases of FW-018 tests/FW-018/contract_test.cpp, byte for byte.
FIRMWARE_OPUS = [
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
]


@pytest.mark.parametrize(("ms", "body", "valid"), FIRMWARE_OPUS)
def test_firmware_opus_in_both_directions(ms: int, body: bytes, valid: bool) -> None:
    up, down = Streams(ms, ms, 1275), Streams(ms, ms, 1275)
    up.open_upload(1)
    down.open_playback(2)
    calls = (
        lambda: up.receive(packet(payload=body)),
        lambda: down.commit(packet(stream=2, payload=body)),
        lambda: Header(2, 0, 0).encode(body, down.down),
    )
    with patch.object(Decoder, "decode", return_value=bytes(2 * up.up.samples)) as decode:
        for call in calls:
            if valid:
                assert call()
            else:
                with pytest.raises(
                    ValueError, match=r"^(invalid_media|too_large|invalid Opus|expected)"
                ):
                    call()
        assert decode.call_count == int(valid), "MED-2: inspected after decoding"


def test_firmware_stream_sequence() -> None:
    """FW-018 `stream fences preserve parity and reset duplicate history`, seen from S."""
    streams = Streams(20, 60)
    streams.open_upload(1)
    first = packet()
    assert streams.receive(first)
    assert streams.receive(first) is None
    with pytest.raises(MediaGap):
        streams.receive(packet(payload=b"Hx"))
    assert streams.receive(first) is None
    assert streams.receive(packet(payload=b"")) is None
    streams.open_upload(3)
    assert streams.receive(first) is None
    assert streams.receive(packet(stream=3)) and streams.receive(packet(1, 320, 3, True))
    end = streams.stop_upload(3, "timeout")
    assert end and (end.packets, end.samples) == (1, 320)
    assert streams.listen_close(3, "limit", 2, 321) is None
    with pytest.raises(MediaError, match="invalid_control"):
        streams.listen_close(3, "limit", 2, 322)


# Audio


@pytest.fixture
def tones() -> Iterator[list[bytes]]:
    encoder = Encoder(Format(16000, 20))
    yield [encoder.encode(struct.pack("<h", level) * 320) for level in (5000, -9000, 12000)]
    encoder.close()


def test_every_sample_is_released_once(tones: list[bytes]) -> None:
    """Pre-roll, a repeat and a padded end. The second upload starts a new history."""
    reference = Decoder(Format(16000, 20))
    pcm = b"".join(reference.decode(body) for body in tones)
    reference.close()
    streams = Streams(20, 20)
    for stream in (1, 3):
        streams.open_upload(stream, pre_samples=321)
        heard = []
        for seq, body in enumerate(tones):
            raw = packet(seq, 320 * seq, stream, seq == 2, body)
            frame = streams.receive(raw)
            assert frame and (frame.audio is None) == (seq == 2)
            if frame.audio:
                heard.append(frame.audio)
            assert streams.receive(raw) is None
        end = streams.listen_close(stream, "stop", 3, 653)
        assert end and end.audio and end.trimmed == 307
        heard.append(end.audio)
        assert b"".join(audio.pcm for audio in heard) == pcm[: 2 * 653]
        assert [audio.start for audio in heard] == [0, 320, 640]
        windows = [w for audio in heard for w in audio.windows] + list(end.windows)
        assert all(a.end == b.start for a, b in pairwise(windows))
        assert (windows[0].start, windows[-1].end) == (0, 653)
        streams.fence()


def test_server_close_drops_the_held_frame(tones: list[bytes]) -> None:
    streams = Streams(20, 20)
    streams.open_upload(1)
    streams.receive(packet(payload=tones[0]))
    streams.receive(packet(1, 320, final=True, payload=tones[1]))
    with patch.object(Decoder, "decode") as decode:
        end = streams.stop_upload(1, "endpoint")
        assert streams.listen_close(1, "stop", 2, 321) is None
        decode.assert_not_called()
    assert end and (end.packets, end.samples, end.audio) == (1, 320, None)
    assert end.windows[-1].end == 320


def reachable(packets: int, frames: int, pre: int, silence: bool) -> set[tuple[int, int]]:
    """Every close (packets, samples) that D can send after this accepted prefix."""
    found, todo = set(), {(packets, frames * 320)}
    while todo:
        count, position = todo.pop()
        if (count, position) in found or count > 5 or position > 5 * 320:
            continue
        found.add((count, position))
        todo.add((count + 1, position + 320))
        if silence and position >= pre:
            todo.add((count, position + 320))
    tails = {(count + 1, position + n) for count, position in found for n in (1, 319)}
    return {close for close in found | tails if close[1] >= pre}


@pytest.mark.parametrize("silence", [False, True])
@pytest.mark.parametrize("pre", [0, 320, 500, 960])
@pytest.mark.parametrize("held", [False, True])
def test_crossed_close_must_extend_what_was_accepted(silence: bool, pre: int, held: bool) -> None:
    """CLO-3 against a plain enumeration of what D could still have sent."""
    legal = reachable(2, 2, pre, silence)
    if held:
        legal = {(3, 640 + n) for n in (1, 319) if 640 + n >= pre}
    for packets in range(5):
        for samples in sorted(320 * n + short for n in range(5) for short in (0, 1, 319)):
            streams = Streams(20, 20, silence=silence)
            streams.open_upload(1, pre)
            for seq in range(2 + held):
                assert streams.receive(packet(seq, 320 * seq, final=seq == 2))
            assert streams.stop_upload(1, "timeout")
            try:
                assert streams.listen_close(1, "stop", packets, samples) is None
                accepted = True
            except MediaError:
                accepted = False
            assert accepted == ((packets, samples) in legal), (packets, samples)


def test_each_upload_gets_its_own_detector() -> None:
    made = []

    def new_input(frame_ms: int, max_payload: int) -> InputStream:
        made.append((frame_ms, max_payload))
        script = ScriptedVad((len(made) == 1,))
        return InputStream(frame_ms, max_payload, vad_factory=lambda: script)

    streams = Streams(40, 20, 600, new_input=new_input)
    for stream, voiced in ((1, True), (3, False)):
        streams.open_upload(stream)
        frame = streams.receive(packet(stream=stream, payload=b"P"))
        assert frame and frame.audio
        assert [w.voiced for w in frame.audio.windows] == [voiced]
        streams.fence()
    assert made == [(40, 600)] * 2


# Late, foreign and failed


def test_retired_payload_is_never_inspected() -> None:
    streams = Streams(20, 20)
    streams.open_upload(1)
    streams.receive(packet())
    streams.stop_upload(1, "timeout")
    with patch.object(tracks, "inspect_packet") as inspect:
        assert streams.receive(packet(1, 320, payload=b"L")) is None
        streams.fence()
        assert streams.receive(packet(payload=b"")) is None
        inspect.assert_not_called()
    assert streams.discarded == 2


def test_late_local_decisions_have_no_effect() -> None:
    streams = Streams(20, 20)
    streams.open_upload(1, manual=True)
    assert streams.stop_upload(1, "endpoint") is None
    assert streams.receive(packet())
    assert streams.listen_close(1, "stop", 1, 320)
    assert streams.stop_upload(1, "timeout") is None
    streams.fence()
    streams.open_upload(3)
    assert streams.stop_upload(1, "timeout") is None
    assert streams.receive(packet(stream=3))


def test_a_fenced_playback_takes_no_late_commit() -> None:
    streams = Streams(20, 20)
    playback = streams.open_playback(2)
    assert playback and streams.commit(packet(stream=2))
    assert streams.playout(2, 1, 200, 11, 0, False) is playback
    streams.fence()
    assert streams.commit(packet(1, 480, 2)) is None
    assert streams.end_playback(2, 1, 480) is None
    assert streams.playout(2, 1, 480, 0, 0, False) is None
    # The turn keeps the object for D's `cancelled` report.
    assert [playback.may_stop_at(n) for n in (199, 200, 480, 481)] == [False, True, True, False]


def test_a_padded_reply_drains_at_its_valid_end() -> None:
    streams = Streams(20, 20)
    first = streams.open_playback(2)
    assert first and not first.reported
    streams.commit(packet(stream=2))
    streams.commit(packet(1, 480, 2, True))
    end = streams.end_playback(2, 2, 485)
    assert end and end.trimmed == 475
    assert streams.end_playback(2, 2, 485) is None
    assert streams.playout(2, 1, 480, 0, 0, False) is first and first.reported
    assert streams.busy
    assert streams.playout(2, 2, 485, 0, 0, True) is first and first.drained
    assert streams.playout(2, 2, 485, 0, 0, True) is None
    # A late message for the drained filler does not reach the answer.
    answer = streams.open_playback(4)
    assert answer and streams.commit(packet(stream=2)) is None
    assert streams.playout(2, 2, 485, 0, 0, True) is None
    assert (answer.packets, answer.reported) == (0, False)


@pytest.mark.parametrize(
    ("accepted", "played", "queued"), [(2, 484, 0), (1, 480, 0), (2, 486, 0), (2, 485, 1)]
)
def test_drained_needs_the_whole_stream(accepted: int, played: int, queued: int) -> None:
    streams = Streams(20, 20)
    streams.open_playback(2)
    streams.commit(packet(stream=2))
    streams.commit(packet(1, 480, 2, True))
    streams.end_playback(2, 2, 485)
    with pytest.raises(MediaError, match="invalid_control"):
        streams.playout(2, accepted, played, queued, 0, True)


def test_one_live_stream_until_playout_drains() -> None:
    for held in (True, False):
        streams = Streams(20, 20)
        if held:
            streams.open_upload(1)
        else:
            streams.open_playback(2)
            streams.end_playback(2, 0, 0)
            assert streams.busy
        with pytest.raises(MediaError, match="invalid_control"):
            streams.open_upload(3 if held else 1)
        assert not streams.busy


@pytest.mark.parametrize(
    ("raw", "code", "number"),
    [
        (packet(payload=b"L"), "invalid_media", 1002),
        (packet(stream=3), "invalid_media", 1002),
        (packet(payload=bytes(513)), "too_large", 1009),
        (bytes(529), "too_large", 1009),
        (b"\1" + bytes(14), "invalid_media", 1002),
    ],
)
def test_a_fatal_error_ends_only_its_own_session(raw: bytes, code: str, number: int) -> None:
    streams, other = Streams(20, 20), Streams(20, 20)
    for each in (streams, other):
        each.open_upload(1)
    with pytest.raises(MediaError) as caught:
        streams.receive(raw)
    assert (caught.value.code, caught.value.close, str(caught.value)) == (code, number, code)
    assert streams.receive(packet()) is None
    assert streams.open_upload(3) is None
    assert streams.open_playback(2) is None
    assert streams.stop_upload(1, "timeout") is None
    assert not streams.busy
    assert other.receive(packet())


def test_controls_outside_the_turn_or_profile_are_fatal() -> None:
    unnegotiated = Streams(20, 20)
    unnegotiated.open_upload(1)
    with pytest.raises(MediaError, match="invalid_control"):
        unnegotiated.silence(1, 0, 320)
    # CLO-4. A greeting has no upload, so D cannot close the previous one in it.
    greeting = Streams(20, 20)
    greeting.open_upload(1)
    greeting.fence()
    greeting.open_playback(2)
    with pytest.raises(MediaError, match="invalid_control"):
        greeting.listen_close(1, "stop", 0, 0)
    second = Streams(20, 20, silence=True)
    second.open_upload(1)
    second.fence()
    second.open_upload(3)
    with pytest.raises(MediaError, match="invalid_control"):
        second.listen_close(1, "stop", 0, 0)
    held = Streams(20, 20, silence=True)
    held.open_upload(1)
    held.receive(packet(final=True))
    with pytest.raises(MediaError, match="invalid_control"):
        held.silence(1, 0, 320)
    zero = Streams(20, 20)
    zero.open_playback(2)
    with pytest.raises(MediaError, match="invalid_media"):
        zero.commit(packet(stream=0))


@pytest.mark.parametrize("last", [False, True])
@pytest.mark.parametrize("part", [Decoder, EnergyVad])
def test_a_local_fault_is_not_blamed_on_the_peer(part: type, last: bool) -> None:
    """MED-3 passed. The device must not be told that its media was invalid."""
    streams = Streams(40, 20)
    streams.open_upload(1)
    name = "decode" if part is Decoder else "voiced"
    with (
        patch.object(part, name, side_effect=ValueError("local fault")),
        pytest.raises(ValueError, match="^local fault$") as caught,
    ):
        streams.receive(packet(final=last, payload=b"P"))
        streams.listen_close(1, "stop", 1, 600)
    assert not isinstance(caught.value, MediaError)
    assert not streams.busy and streams.receive(packet(payload=b"P")) is None


@pytest.mark.parametrize("opening", ["nothing", "playback"])
@pytest.mark.parametrize("stream", [1, 2, 3])
def test_a_turn_without_an_upload_has_none_to_close(opening: str, stream: int) -> None:
    """CLO-4, IDS-3. The verdict must not depend on S having begun to speak."""
    streams = Streams(20, 20)
    streams.open_upload(1)
    streams.listen_close(1, "stop", 0, 0)
    streams.fence()
    if opening == "playback":
        streams.open_playback(2)
    with pytest.raises(MediaError, match="^invalid_control$"):
        streams.listen_close(stream, "stop", 0, 0)
    assert streams.open_upload(3) is None


@pytest.mark.parametrize("stream", [0, 1, 3, 4])
def test_unknown_streams_are_fatal_in_every_control(stream: int) -> None:
    for call in ("end", "playout", "silence"):
        streams = Streams(20, 20, silence=True)
        streams.open_playback(2)
        with pytest.raises(MediaError, match="^invalid_control$"):
            if call == "end":
                streams.end_playback(stream, 0, 0)
            elif call == "playout":
                streams.playout(stream, 0, 0, 0, 0, False)
            else:
                streams.silence(stream, 0, 320)


def test_no_audio_outlives_its_stream() -> None:
    streams = Streams(20, 20)
    for ended in (False, True):
        playback = streams.open_playback(streams.next_playback)
        assert playback and streams.commit(packet(stream=playback.stream))
        if ended:
            streams.end_playback(playback.stream, 1, 480)
        else:
            streams.fence()
        assert playback._last == b"" and playback.may_stop_at(480)
    streams.fence()
    for finish in ("stop", "close", "fence"):
        stream = streams._up_id + 2
        upload = streams.open_upload(stream)
        assert upload and streams.receive(packet(stream=stream))
        if finish == "stop":
            streams.stop_upload(stream, "timeout")
        elif finish == "close":
            streams.listen_close(stream, "stop", 1, 320)
        else:
            streams.fence()
        assert upload._last == b""
        streams.fence()


def test_native_state_is_freed_on_every_path() -> None:
    def broken(self: InputStream, payload: bytes, **_: object) -> None:
        raise RuntimeError("detector failed")

    for path in ("fence", "close", "gap", "fault"):
        streams = Streams(20, 20)
        upload = streams.open_upload(1)  # Held, so that collection cannot free it instead.
        assert upload
        with patch.object(Decoder, "close") as release:
            if path == "gap":
                with pytest.raises(MediaGap):
                    streams.receive(packet(1, 320))
            elif path == "fault":
                with (
                    patch.object(InputStream, "packet", broken),
                    pytest.raises(RuntimeError, match="detector failed"),
                ):
                    streams.receive(packet())
            else:
                getattr(streams, path)()
            release.assert_called()
        assert streams.receive(packet()) is None


@pytest.mark.parametrize(
    ("packets", "samples"), [(UINT32, 0), (UINT32 - 1, UINT32 - 319), (0, UINT32 - 319)]
)
def test_the_last_position_is_a_gap(packets: int, samples: int) -> None:
    for declared in (False, True):
        streams = Streams(20, 20, silence=True)
        upload = streams.open_upload(1)
        assert upload
        upload.packets, upload.samples = packets, samples
        if declared and samples:
            with pytest.raises(MediaGap):
                streams.silence(1, samples, 320)
        else:
            with pytest.raises(MediaGap):
                streams.receive(packet(packets, samples))


def test_clocks_and_ids_never_wrap() -> None:
    streams = Streams(20, 20, silence=True)
    upload = streams.open_upload(1)
    assert upload
    upload.samples = UINT32 - 320
    assert streams.silence(1, UINT32 - 320, 320)
    with pytest.raises(MediaGap):
        streams.silence(1, UINT32, 320)
    streams._up_id, streams._down_id = UINT32 - 2, UINT32 - 3
    assert streams.open_upload(UINT32)
    streams.fence()
    assert streams.open_playback(UINT32 - 1)
    streams.fence()
    with pytest.raises(MediaError):
        streams.open_playback(streams.next_playback)


def test_diagnostics_carry_no_payload() -> None:
    streams = Streams(20, 20)
    streams.open_upload(1)
    frame = streams.receive(packet(payload=b"Hsecret"))
    assert frame
    for shown in (frame, frame.header, frame.audio, streams):
        assert "secret" not in repr(shown) and "\\x" not in repr(shown)
