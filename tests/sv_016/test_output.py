"""A single synthetic turn using the real session, writer and Opus handles."""

import asyncio
import struct
from collections.abc import AsyncIterator
from copy import copy
from math import sin
from unittest.mock import patch

import pytest
from hypothesis import given
from hypothesis import strategies as st

from mikrobi.identity.admission import Admission
from mikrobi.identity.principals import DemoPrincipal, Scope, SimPrincipal
from mikrobi.media.codec.opus import Decoder, Encoder, Format
from mikrobi.media.output.stream import MAX_CHUNK, QUIET_US, OutputStream, Packet
from mikrobi.sessions.core.ports import Fence
from mikrobi.sessions.core.session import Session
from mikrobi.sessions.core.writer import CUTOFF_US
from tests.harness.clock import Clock, settle
from tests.pr_005.wire import well_formed
from tests.sv_006.test_session import Peer

pytestmark = pytest.mark.asyncio
CODEC_DELAY = 156  # libopus AUDIO at 24 kHz: 6.5 ms, 2.5 ms lookahead and 4 ms delay compensation.


async def source(*parts: bytes) -> AsyncIterator[bytes]:
    for part in parts:
        yield part


class Exchange:
    def __init__(
        self,
        ms: int = 20,
        *,
        cap: int = 512,
        demo: bool = False,
        filler: bool = False,
        clock: Clock | None = None,
        peer: Peer | None = None,
    ) -> None:
        self.peer = peer or Peer()
        self.clock = clock or Clock()
        principal = SimPrincipal(Scope("p", "d", "s", 1), frozenset())
        admission = Admission(DemoPrincipal() if demo else principal)
        self.session = Session(self.peer, self.clock, admission, lambda a: a is admission, ms, cap)
        self.fmt = Format(24000, ms, cap)
        self.filler = filler
        self.result: int | None = None
        self.packets: list[Packet] = []
        self.end: tuple[int, int] | None = None
        self.pulled = 0

    def packet(self, p: Packet) -> bytes:
        self.packets.append(p)
        return struct.pack(">BBHIII", 1, p.padded, 0, 2, p.seq, p.sample) + p.payload

    def finish(self, packets: int, samples: int) -> str:
        self.end = packets, samples
        return "media_end"

    async def frames(self, count: int) -> AsyncIterator[bytes]:
        for _ in range(count):
            self.pulled += 1
            yield bytes(self.fmt.samples * 2)

    async def start(self, chunks: AsyncIterator[bytes]) -> None:
        async def work(turn: Fence) -> str:
            self.token = self.session.stream(turn, 2)
            self.output = OutputStream(
                self.session,
                self.token,
                self.clock,
                self.fmt,
                self.packet,
                self.finish,
                "timeout",
                filler=self.filler,
            )
            self.result = await self.output.play(chunks)
            return "turn_end"

        self.turn = self.session.start(1, work, "failure")
        await settle()

    def report(self, accepted: int, played: int, queued: int = 0, drained: bool = False) -> bool:
        return self.output.playout(self.token, accepted, played, queued, drained)

    async def drain(self) -> None:
        assert self.end is not None
        packets, samples = self.end
        assert self.peer.sent[-1] == "media_end" and self.result is None
        assert self.report(packets, samples, drained=True)
        await self.clock.advance(10_000)
        assert self.peer.sent[-1] == "turn_end"
        assert self.result == samples
        assert self.clock.pending == 0


@pytest.mark.parametrize("ms", [20, 40, 60])
@pytest.mark.parametrize("extra", [0, 1, 237])
async def test_independent_decode(ms: int, extra: int) -> None:
    x = Exchange(ms)
    n = 24 * ms
    pcm = (b"\x00\x20" * 24 + b"\x00\xe0" * 24) * (n // 24) + b"\x00\x20" * extra
    async with x.session.open():
        await x.start(source(pcm[:1], b"", pcm[1:19], pcm[19:]))
        await x.clock.advance(ms * 1000)
        assert x.end == (2 + int(bool(extra)), 2 * n + extra)
        assert len(x.packets) == len(x.peer.sent) - 1 == x.end[0]
        decoder = Decoder(Format(24000, ms))
        reference = Encoder(Format(24000, ms))
        try:
            for i, p in enumerate(x.packets):
                assert (p.seq, p.sample) == (i, i * n)
                assert p.valid_samples == (n if i < 2 else extra)
                assert p.padded is (i == 2)
                assert 1 <= len(p.payload) <= 512 and well_formed(p.payload, ms)
                assert p.payload == reference.encode(
                    pcm[2 * i * n : 2 * (i + 1) * n].ljust(2 * n, b"\0")
                )
                decoded = decoder.decode(p.payload)
                assert len(decoded) == 2 * n and any(decoded[: 2 * p.valid_samples])
        finally:
            reference.close()
            decoder.close()
        assert x.session.trace.markers["server_first_opus"] == 1
        await x.drain()


@given(st.integers(0, 1920), st.integers(1, 2300), st.sampled_from([20, 60]))
async def test_chunk_boundaries(samples: int, step: int, ms: int) -> None:
    x = Exchange(ms)
    data = bytes(range(256)) * 15
    pcm = data[: 2 * samples]
    chunks = [pcm[i : i + step] for i in range(0, len(pcm), step)]
    async with x.session.open():
        await x.start(source(*chunks))
        await x.clock.pump(lambda: x.end is not None, 60_000)
        n = ms * 24
        assert x.end == ((samples + n - 1) // n, samples)
        assert sum(p.valid_samples for p in x.packets) == samples
        reference = Encoder(x.fmt)
        try:
            for p in x.packets:
                start = 2 * p.sample
                assert p.payload == reference.encode(pcm[start : start + 2 * n].ljust(2 * n, b"\0"))
        finally:
            reference.close()
        await x.drain()


@pytest.mark.parametrize("ms", [20, 60])
@pytest.mark.parametrize("tail", [48, 120, 300])
async def test_short_tail_through_device_trim(ms: int, tail: int) -> None:
    """Protocol v1 has no pre-skip, so the device plays the codec delay late and
    trims the same amount from the end. Pin the loss: exactly that, never more.
    """
    n = 24 * ms
    speech = [int(6000 * sin(0.115 * i)) for i in range(2 * n)]
    word = [9000 if i // 12 % 2 else -9000 for i in range(tail)]

    async def played(samples: list[int]) -> tuple[int, ...]:
        x = Exchange(ms)
        async with x.session.open():
            await x.start(source(struct.pack(f"<{len(samples)}h", *samples)))
            await x.clock.advance(ms * 1000)
            assert x.end == (3, 2 * n + tail)
            decoder = Decoder(Format(24000, ms))
            pcm = b"".join(decoder.decode(p.payload) for p in x.packets)
            decoder.close()
            await x.drain()
        return struct.unpack(f"<{x.end[1]}h", pcm[: 2 * x.end[1]])

    heard = await played(speech + word)
    silent = await played(speech + [0] * tail)
    # The encoder sees the word early, but only shifts bits around before it.
    louder = [abs(a - b) > 4000 for a, b in zip(heard, silent, strict=True)]
    assert not any(louder[: 2 * n + CODEC_DELAY - 12])
    assert any(louder) is (tail > CODEC_DELAY)


@pytest.mark.parametrize("size", [MAX_CHUNK, MAX_CHUNK + 2])
async def test_chunk_bound(size: int) -> None:
    x = Exchange()
    async with x.session.open():
        await x.start(source(bytes(size)))
        await x.clock.advance(100_000)
        if size > MAX_CHUNK:
            assert x.peer.sent == ["failure"] and not x.packets
        else:
            assert x.session.live(x.token) and len(x.packets) > 2


async def test_empty_and_reuse() -> None:
    x = Exchange()
    async with x.session.open():
        await x.start(source(b""))
        assert x.end == (0, 0) and not x.packets
        await x.drain()
        assert not x.report(0, 0, drained=True)
        with pytest.raises(RuntimeError):
            await x.output.play(source(bytes(960)))


async def test_truncated_sample_is_terminal() -> None:
    x = Exchange()
    async with x.session.open():
        await x.start(source(b"\x01"))
        assert x.peer.sent == ["failure"] and x.end is None
        with pytest.raises(RuntimeError):
            await x.output.play(source(b"\x00"))


async def test_selected_cap_and_failure() -> None:
    x = Exchange()
    with patch("opuslib_next.api.encoder.encode", return_value=b"\x08" + bytes(512)) as native:
        async with x.session.open():
            await x.start(x.frames(4))
            assert native.call_args.args[-1] == 512
            assert not x.packets and x.peer.sent == ["failure"]
            assert x.pulled == 1
            with pytest.raises(RuntimeError):
                await x.output.play(x.frames(1))


async def test_duplicate_and_foreign_reports_cannot_save_drain() -> None:
    x, y = Exchange(), Exchange(demo=True)
    async with x.session.open(), y.session.open():
        await x.start(source(bytes(2)))
        await y.start(source(bytes(2)))
        await x.clock.advance(100_000)
        assert x.report(1, 1)
        await x.clock.advance(QUIET_US - 1)
        assert x.report(1, 1)
        for token in (y.token, copy(x.token), x.turn):
            assert not x.output.playout(token, 1, 1, 0, True)
        assert x.session.live(x.token)
        await x.clock.advance(1)
        assert x.peer.sent[-1] == "timeout" and x.result is None
        assert not x.report(1, 1, drained=True)
        await y.drain()


async def test_report_at_deadline_before_timer_runs() -> None:
    x = Exchange()
    async with x.session.open():
        await x.start(source(bytes(8)))
        x.clock.now = QUIET_US
        assert not x.report(1, 4, drained=True)
        await settle()
        assert x.peer.sent[-1] == "timeout"


async def test_provider_stuck_with_pending_media() -> None:
    x = Exchange()
    exited = asyncio.Event()

    async def stuck() -> AsyncIterator[bytes]:
        try:
            yield bytes(960 + 17)
            await asyncio.Event().wait()
        finally:
            exited.set()

    async with x.session.open():
        await x.start(stuck())
        await x.clock.advance(QUIET_US - 1)
        assert x.session.live(x.token)
        await x.clock.advance(1)
        assert x.peer.sent[-1] == "timeout" and exited.is_set()
        assert x.end is None


@pytest.mark.parametrize("ms", [20, 60])
@pytest.mark.parametrize("rest", [0, 1, 2, 958])
async def test_provider_pause_does_not_depend_on_alignment(ms: int, rest: int) -> None:
    """The window is for media that we could send or have sent."""
    x = Exchange(ms)
    size = 48 * ms
    resume = asyncio.Event()

    async def paused() -> AsyncIterator[bytes]:
        yield bytes(size + rest)
        await resume.wait()
        yield bytes(size - rest)
        await asyncio.Event().wait()

    async with x.session.open():
        await x.start(paused())
        await x.clock.advance(200_000)
        assert x.report(1, 24 * ms)
        await x.clock.advance(1_600_000)
        assert x.session.live(x.token)
        resume.set()
        await settle()
        assert len(x.packets) == 2
        # From here media is under way again and gets its full window.
        await x.clock.advance(QUIET_US - 1)
        assert x.session.live(x.token)
        await x.clock.advance(1)
        assert x.peer.sent[-1] == "timeout"


async def test_no_pending_during_provider_pause() -> None:
    x = Exchange()
    resume = asyncio.Event()

    async def paused() -> AsyncIterator[bytes]:
        yield bytes(960)
        await resume.wait()
        yield bytes(2)

    async with x.session.open():
        await x.start(paused())
        assert x.report(1, 480)
        await x.clock.advance(1_500_000)
        resume.set()
        await settle()
        assert x.end == (2, 481)
        await x.drain()


@pytest.mark.parametrize("ms", [20, 60])
async def test_blocked_write_and_purge(ms: int) -> None:
    x = Exchange(ms)
    x.peer.ready.clear()
    async with x.session.open():
        await x.start(x.frames(200))
        await x.clock.advance(249_999)
        assert not x.peer.closed and x.peer.busy
        assert 0 < x.session.output_depth <= min(20, 400 // ms)
        assert x.pulled <= 1 + x.session.output_depth
        assert x.session.peer_cancel(x.turn, "ack")
        assert not x.session.output_depth and not x.session.live(x.token)
        await x.clock.advance(100_000)
        assert x.peer.closed == [1011] and not x.peer.sent and not x.peer.busy
        marks = x.session.trace.markers
        assert marks["server_abort_local_work_stopped"] == 250_000
        assert x.clock.pending == 0


async def test_purge_padded_frame_and_crossed_cancel() -> None:
    x = Exchange(filler=True)
    x.peer.drained.clear()
    async with x.session.open():
        await x.start(source(bytes(962)))
        assert len(x.peer.sent) == 1 and x.packets[-1].padded
        assert x.session.cancel(x.token, "stop")
        assert x.session.peer_cancel(x.turn, "ack")
        assert not x.session.peer_cancel(x.turn, "ack")
        await x.clock.advance(CUTOFF_US - 10_000)
        x.peer.drained.set()
        await x.clock.advance(30_000)
        assert x.peer.sent[1:] == ["stop", "ack"]
        assert x.session.acknowledge(x.turn)
        assert not x.report(2, 481, drained=True)
        assert x.session.trace.markers["server_first_opus"] is None
        assert x.session.trace.markers["server_socket_write"] is None
        assert x.result is None


async def test_outbound_pressure_retries_same_packet() -> None:
    x = Exchange()
    async with x.session.open():
        with patch.object(x.session, "send", return_value=False) as refused:
            await x.start(x.frames(2))
            await x.clock.advance(80_000)
            assert x.pulled == 1 and not x.peer.sent and len(x.packets) == 1
        await x.clock.advance(5_000)
        assert x.peer.sent[0] == refused.call_args.args[1]
        assert [p.seq for p in x.packets] == [0, 1]
        await x.drain()


async def test_old_output_does_not_cross_streams() -> None:
    x = Exchange()
    async with x.session.open():
        await x.start(source(bytes(2)))
        assert x.session.peer_cancel(x.turn, "ack")
        await settle()
        assert await x.session.settled()
        old = x.output
        token = x.token

        async def next_turn(turn: Fence) -> str:
            x.token = x.session.stream(turn, 4)
            assert not old.playout(token, 1, 1, 0, True)
            assert not old.playout(x.token, 1, 1, 0, True)
            with pytest.raises(RuntimeError):
                await old.play(x.frames(1))
            return "next"

        x.session.start(2, next_turn, "failure")
        await settle()
        assert x.peer.sent[-1] == "next"


async def test_invalid_depth_and_premature_drain() -> None:
    x = Exchange()
    async with x.session.open():
        await x.start(x.frames(5))
        for accepted, played, queued, drained in (
            (3, 0, 0, False),
            (1, 481, 0, False),
            (1, 1, 20, False),
            (2, 960, 0, True),
        ):
            with pytest.raises(ValueError):
                x.report(accepted, played, queued, drained)
        assert x.report(2, 480, 20)
        with pytest.raises(ValueError):
            x.report(1, 480)
        with pytest.raises(ValueError):
            x.report(2, 479)


async def test_playback_profile() -> None:
    x = Exchange()
    for stream, rate in ((None, 24000), (1, 24000), (2, 16000)):
        with pytest.raises(ValueError):
            OutputStream(
                x.session,
                Fence(object(), 1, stream),
                x.clock,
                Format(rate, 20),
                x.packet,
                x.finish,
                "timeout",
            )


async def test_full_control_fifo_backpressures_before_encode() -> None:
    x = Exchange()
    async with x.session.open():
        x.peer.ready.clear()
        for _ in range(28):
            assert x.session.send(x.session.socket_fence, "control")
        await x.start(x.frames(10))
        await x.clock.advance(90_000)
        assert not x.packets and x.pulled == 1
        assert x.session.peer_cancel(x.turn, "ack")
        x.peer.ready.set()
        await x.clock.advance(100_000)
        assert all(isinstance(item, str) for item in x.peer.sent)
        assert x.peer.sent.count("ack") == 1


async def test_abort_discards_partial_and_closes_encoder() -> None:
    x = Exchange()
    encoder = Encoder(x.fmt)

    async def stalled() -> AsyncIterator[bytes]:
        yield bytes(959)
        await asyncio.Event().wait()

    async with x.session.open():
        with patch("mikrobi.media.output.stream.Encoder", return_value=encoder):
            await x.start(stalled())
        assert x.session.cancel(x.token, "stop")
        await settle()
        assert x.peer.sent == ["stop"] and x.end is None and not x.packets
        assert not x.report(0, 0)
        with pytest.raises(RuntimeError, match="closed"):
            encoder.encode(bytes(960))


async def test_negotiated_cap_reaches_encoder() -> None:
    x = Exchange(cap=900)
    async with x.session.open():
        with patch("opuslib_next.api.encoder.encode", return_value=b"\x08") as native:
            await x.start(x.frames(1))
            assert native.call_args.args[-1] == 900
        await x.drain()


async def test_drain_just_inside_window() -> None:
    x = Exchange()
    async with x.session.open():
        await x.start(source())
        await x.clock.advance(QUIET_US - 1)
        await x.drain()


async def test_clock_starts_on_first_pending_frame() -> None:
    x = Exchange()
    begin = asyncio.Event()

    async def stream() -> AsyncIterator[bytes]:
        await begin.wait()
        yield bytes(960)
        await asyncio.Event().wait()

    async with x.session.open():
        await x.start(stream())
        await x.clock.advance(2_000_000)
        assert x.session.live(x.token)
        begin.set()
        await x.clock.advance(QUIET_US - 1)
        assert x.session.live(x.token)
        await x.clock.advance(1)
        assert len(x.packets) == 1 and x.peer.sent[1:] == ["timeout"]


async def test_second_producer_is_refused_while_live() -> None:
    x = Exchange()
    async with x.session.open():
        await x.start(x.frames(1))
        with pytest.raises(RuntimeError, match="unavailable"):
            await x.output.play(source(b"x"))
        await x.drain()


async def test_blocked_drain_at_lag_limit() -> None:
    class Late(Clock):
        async def delay(self, us: int) -> None:
            await super().delay(us + 20_000)

    x = Exchange(clock=Late())
    x.peer.drained.clear()
    async with x.session.open():
        await x.start(x.frames(80))
        assert x.session.peer_cancel(x.turn, "ack")
        await x.clock.advance(CUTOFF_US + 19_999)
        assert not x.peer.closed
        await x.clock.advance(1)
        assert x.peer.closed == [1011] and x.clock.now <= 100_000
        assert len(x.peer.sent) == 1 and not x.peer.busy
        assert x.session.trace.markers["server_abort_local_work_stopped"] == 1


async def test_saturated_writer_reaches_timeout() -> None:
    x = Exchange()
    async with x.session.open():
        with patch.object(x.session, "send", return_value=False):
            await x.start(x.frames(80))
            await x.clock.advance(QUIET_US - 1)
            assert x.pulled == 1 and not x.peer.sent
            await x.clock.advance(1)
            assert x.peer.sent == ["timeout"]
            assert x.session.trace.counters["timeouts"] == 1


async def test_empty_end_still_requires_drain() -> None:
    x = Exchange()
    async with x.session.open():
        await x.start(source())
        await x.clock.advance(QUIET_US)
        assert x.peer.sent == ["media_end", "timeout"]


async def test_failed_stream_cannot_pull_again() -> None:
    x = Exchange()
    refused = False

    async def work(turn: Fence) -> str:
        nonlocal refused
        stream = x.session.stream(turn, 2)
        output = OutputStream(x.session, stream, x.clock, x.fmt, x.packet, x.finish, "timeout")
        with pytest.raises(ValueError):
            await output.play(source(b"x"))
        assert x.session.live(stream)
        with pytest.raises(RuntimeError):
            await output.play(x.frames(1))
        refused = True
        raise ValueError("provider failed")

    async with x.session.open():
        x.session.start(1, work, "failure")
        await settle()
        assert refused and x.pulled == 0 and x.peer.sent == ["failure"]
