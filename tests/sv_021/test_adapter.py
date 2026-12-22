"""Limits, crossings and failures of one connection. The test plays the device and the turn."""

import asyncio
import json
from typing import Any

import pytest

from mikrobi.adapters.v1.turn.adapter import RESERVE_US
from mikrobi.adapters.v1.turn.wire import PAUSE_US
from mikrobi.dialogue.turn.ports import Close, Role
from mikrobi.media.input.stream import InputStream
from mikrobi.media.input.vad import ScriptedVad
from mikrobi.sessions.core.ports import Fence
from tests.harness.clock import settle
from tests.sv_021.rig import FRAME, MS, Room, connected, packet

pytestmark = pytest.mark.asyncio
SPOKEN = ["reply_begin", "media_begin"]


async def close(room: Room, turn: int = 1, stream: int = 1) -> None:
    counts = {"packets": 0, "samples": 0}
    await room.tell("listen_close", turn=turn, stream=stream, reason="stop", **counts)


async def answer(room: Room, frames: int = 1, *, end: bool = True) -> None:
    await room.listen()
    await close(room)
    await room.speak(frames, end=end)


# Order


async def test_one_frame_reply() -> None:
    async with connected() as room:
        await room.wake()
        act = room.act
        act.do(lambda: act.wire.reply_begin(Role.GREETING))
        act.play(Role.GREETING)
        await settle()
        assert room.kinds() == SPOKEN
        act.say(FRAME)
        await settle()
        assert room.kinds() == ["media", "media_end"]
        assert act.finished == [] and not room.adapter.speaking
        await room.playout(1, 240)
        assert room.adapter.speaking and act.finished == []
        await room.playout(1, 480, drained=True)
        assert act.finished == [480] and act.played == [240, 480]
        act.end(act.wire.frame("turn_end", outcome="ok", next="listen"))
        await room.clock.advance(5 * MS)
        assert room.fresh() == [{"type": "turn_end", "turn": 1, "outcome": "ok", "next": "listen"}]


async def test_the_reply_waits_for_the_line_as_well_as_the_loudspeaker() -> None:
    """The device can report the end while our side still drains the same message."""
    async with connected() as room:
        await room.wake()
        await room.speak(1, end=False, role=Role.GREETING)
        room.peer.drained.clear()
        room.act.say()
        await settle()
        await room.playout(1, 480, drained=True)
        assert room.act.finished == []
        await room.clock.advance(100 * MS)
        assert room.act.finished == [] and room.closed is None
        room.peer.drained.set()
        await room.clock.advance(5 * MS)
        assert room.act.finished == [480]
        # The next stream of the turn can open.
        room.act.play()
        room.act.say(FRAME)
        await settle()
        begins = [m for m in room.fresh() if isinstance(m, dict) and m["type"] == "media_begin"]
        assert [m["stream"] for m in begins] == [2, 4]


async def test_no_audio_before_the_begin_is_out() -> None:
    async with connected() as room:
        await room.wake()
        room.peer.ready.clear()
        await room.speak(3, end=False)
        assert room.fresh() == [] and room.act.source.chunks.qsize() == 3
        room.peer.ready.set()
        await settle()
        assert room.kinds()[:3] == [*SPOKEN, "media"]


async def test_our_close_stops_the_upload_in_the_same_step() -> None:
    async with connected() as room:
        act = await room.listen()
        room.fresh()
        act.on_hear = lambda: act.wire.close_upload(Close.ENDPOINT)
        # Both packets are in the reader's buffer before the turn hears the first one.
        room.peer.incoming.put_nowait(packet(1, 0))
        room.peer.incoming.put_nowait(packet(1, 1))
        reader = asyncio.create_task(room.adapter.run())
        await settle()
        assert len(act.heard) == 1 and room.adapter.discarded == 1
        assert room.fresh() == [
            {
                "type": "listen_close",
                **{"turn": 1, "stream": 1, "reason": "endpoint", "packets": 1, "samples": 320},
            }
        ]
        room.session.close()
        await reader


async def test_the_device_close_hands_over_every_window() -> None:
    async with connected() as room:
        act = await room.listen()
        for seq in range(3):
            await room.send(packet(1, seq))
        counts = {"packets": 3, "samples": 960}
        await room.tell("listen_close", turn=1, stream=1, reason="stop", **counts)
        ((audio, windows),) = act.stopped
        assert audio is None and [(w.start, w.end) for w in windows] == [(512, 960)]


# Queues


async def test_a_full_line_holds_the_provider_back() -> None:
    async with connected() as room:
        await answer(room, 1, end=False)
        room.peer.drained.clear()
        room.act.say(*[FRAME] * 100, end=False)
        for _ in range(20):
            await room.clock.advance(10 * MS)
            assert room.session.output_depth <= 20
        assert room.act.source.chunks.qsize() > 70, "audio piles up at the provider, not here"
        assert room.closed is None
        await room.clock.advance(50 * MS)  # 250 ms for one write (FEN-8).
        assert room.closed == ("", 1011) and not room.session.check()


async def test_cancel_of_a_blocked_packet_closes_at_once() -> None:
    """FEN-8. A packet in the hands of a blocked transport cannot be withdrawn from it."""
    async with connected() as room:
        await answer(room, 1, end=False)
        room.peer.ready.clear()
        room.act.say(FRAME, end=False)
        await room.clock.advance(40 * MS)
        assert room.peer.busy
        start = room.clock.now
        await room.tell("cancel", turn=1, reason="button")
        assert room.closed == ("", 1011)
        assert room.session._task is None and room.clock.now == start


async def test_an_overrun_upload_is_explained_and_cancelled() -> None:
    async with connected() as room:
        act = await room.listen()
        room.fresh()
        fence = room.wire.fence
        for _ in range(28):
            assert room.session.post(fence, lambda: None)
        await room.adapter.receive(packet(1, 0))
        await settle()
        assert room.fresh() == [
            {"type": "error", "code": "retry_capture", "fatal": False},
            {"type": "cancel", "turn": 1, "reason": "backpressure"},
        ]
        assert act.heard == [] and room.closed is None
        await room.tell("cancelled", turn=1)
        assert await room.listen(2, 3) is not act


# Waits


async def test_a_silent_provider_is_cancelled_at_the_limit() -> None:
    async with connected() as room:
        await answer(room, 1, end=False)
        await room.playout(1, 480)
        await room.clock.advance(10 * 1000 * MS)
        room.act.say(FRAME, end=False)  # The limit counts from the start of this next wait.
        await settle()
        await room.playout(2, 960)
        room.fresh()
        await room.clock.advance(PAUSE_US - 1)
        assert room.fresh() == []
        await room.clock.advance(1)
        assert room.fresh() == [{"type": "cancel", "turn": 1, "reason": "timeout"}]
        assert room.session.trace.counters["timeouts"] == 1


async def test_a_reservation_without_upload_ends_at_the_limit() -> None:
    async with connected() as room:
        await room.wake(greeting=False)
        await room.clock.advance(RESERVE_US - 1)
        assert room.fresh() == []
        await room.clock.advance(1)
        assert room.fresh() == [{"type": "cancel", "turn": 1, "reason": "timeout"}]
        await room.tell("cancelled", turn=1)
        await room.wake(2, greeting=False)
        await room.listen(2, 1)
        await room.clock.advance(2 * RESERVE_US)
        assert room.fresh() == [], "an upload that came in time has no reservation limit"


async def test_the_limits_are_the_documented_ones() -> None:
    assert (PAUSE_US, RESERVE_US) == (35_000_000, 10_000_000)


# Cancellation


async def test_simultaneous_cancels_are_both_answered() -> None:
    async with connected() as room:
        await answer(room, 3, end=False)
        await room.playout(1, 480)
        room.fresh()
        wire = room.wire
        assert room.session.cancel(wire.fence, wire.frame("cancel", reason="timeout"))
        await room.tell("cancel", turn=1, reason="button")
        assert room.fresh() == [
            {"type": "cancel", "turn": 1, "reason": "timeout"},
            {"type": "cancelled", "turn": 1},
        ]
        await room.tell("wake_event", turn=2, source="button", greeting=True)
        # The device must settle our cancel before it opens anything.
        assert room.closed == ("invalid_control", 1002)


async def test_the_last_position_comes_with_the_answer_to_our_cancel() -> None:
    async with connected() as room:
        await room.listen()
        await close(room)
        act = room.act
        act.do(lambda: act.wire.transcript("Kérdés?"))
        act.play()

        def cue(sample: int, text: str) -> None:
            act.do(lambda: act.wire.cue(sample, None, text))

        await settle()
        act.wire.cue(0, "🤔", "Első.")
        act.say(FRAME, end=False)
        await settle()
        act.wire.cue(480, None, "Második.")
        act.say(FRAME, FRAME, end=False)
        await settle()
        cues = [m for m in room.fresh() if isinstance(m, dict) and m["type"] == "cue"]
        assert [(m["sample"], m["emotion"]) for m in cues] == [(0, "thinking"), (480, "neutral")]
        assert room.link.owner._turns[1].spoken == ""  # type: ignore[union-attr]
        assert room.session.cancel(act.wire.fence, act.wire.frame("cancel", reason="shutdown"))
        await settle()
        await room.tell("cancelled", turn=1, playback_stream=2, played=960)
        assert act.played == [960]
        text = room.link.owner._turns[1]
        assert text and (text.heard, text.spoken) == ("Kérdés?", "Első.")
        await room.tell("cancelled", turn=1, playback_stream=2, played=1440)
        assert act.played == [960] and room.adapter.discarded == 1
        await room.listen(2, 3)
        assert room.closed is None


async def test_a_segment_counts_from_its_last_sample() -> None:
    async with connected(caps=("half_duplex", "cancel", "playout")) as room:
        await room.listen()
        await close(room)
        act = room.act
        act.do(lambda: act.wire.transcript("Kérdés?"))
        act.play()
        await settle()
        act.wire.cue(0, None, "Első.")
        act.say(FRAME, end=False)
        await settle()
        act.wire.cue(480, None, "Második.")
        act.say(FRAME)
        await settle()
        assert "cue" not in room.kinds(), "the device has no expressions"

        def spoken() -> str:
            text = room.link.owner._turns[1]
            assert text is not None
            return text.spoken

        for accepted, played, heard in (
            *[(1, 479, ""), (1, 480, "Első."), (2, 959, "Első.")],
            *[(2, 960, "Első. Második.")],
        ):
            await room.playout(accepted, played)
            assert spoken() == heard, played


async def test_late_controls_of_a_fenced_turn_change_nothing() -> None:
    async with connected() as room:
        await answer(room, 2, end=False)
        await room.tell("cancel", turn=1, reason="button")
        room.fresh()
        await room.playout(2, 480)
        await room.tell("speech_end", turn=1, stream=1, sample=0)
        await close(room)
        await room.send(packet(1, 0))
        await room.tell("error", turn=1, code="busy", fatal=False)
        await room.tell("cancel", turn=1, reason="button")
        assert room.adapter.discarded == 6
        assert room.fresh() == [] and room.act.played == [] and room.closed is None


async def test_a_fence_between_two_steps_makes_the_input_late() -> None:
    """The turn ends while a packet waits in its mailbox."""
    async with connected() as room:
        act = await room.listen()
        wire = act.wire

        def end() -> None:
            assert room.session.cancel(wire.fence, wire.frame("cancel", reason="timeout"))

        assert room.session.post(wire.fence, end)
        await room.send(packet(1, 0))
        assert act.heard == [] and room.adapter.discarded == 1 and room.closed is None


async def test_a_begin_that_a_cancel_withdraws_gives_its_id_back() -> None:
    async with connected() as room:
        await room.wake()
        room.peer.drained.clear()
        assert room.session.send(room.session.socket_fence, room.text("error", code="busy"))
        await room.speak(1, role=Role.GREETING)
        room.fresh()
        wire = room.wire
        assert room.session.cancel(wire.fence, wire.frame("cancel", reason="timeout"))
        room.peer.drained.set()
        await settle()
        assert room.kinds() == ["cancel"] and wire.replies == [] and wire.used == set()
        await room.tell("cancelled", turn=1)
        await room.wake(2)
        await room.speak(1, end=False, role=Role.GREETING)
        begin = room.fresh()[1]
        assert (begin["type"], begin["stream"]) == ("media_begin", 2)


async def test_a_cancel_while_our_line_drains_ends_the_playback() -> None:
    async with connected() as room:
        await room.wake()
        await room.speak(1, end=False, role=Role.GREETING)
        room.peer.drained.clear()
        room.act.say()
        await settle()
        await room.playout(1, 480, drained=True)
        await room.tell("cancel", turn=1, reason="button")
        await room.clock.advance(20 * MS)
        assert room.act.finished == [] and room.session._task is None
        room.peer.drained.set()
        await settle()
        assert room.kinds()[-1] == "cancelled" and room.closed is None


# Failures


async def test_a_gap_cancels_the_turn_only() -> None:
    async with connected() as room:
        act = await room.listen()
        await room.send(packet(1, 0))
        await room.send(packet(1, 2))
        assert room.fresh()[-1] == {"type": "cancel", "turn": 1, "reason": "media_gap"}
        assert len(act.heard) == 1 and room.closed is None
        assert room.session.trace.counters["sample_gaps"] == 1


async def test_our_own_media_fault_ends_the_socket(monkeypatch: pytest.MonkeyPatch) -> None:
    async with connected() as room:
        await room.listen()

        def broken(_: Any, raw: bytes) -> None:
            raise RuntimeError("decoder")

        monkeypatch.setattr(type(room.streams), "receive", broken)
        await room.send(packet(1, 0))
        assert room.closed == ("", 1011) and room.link.errors == []


async def test_a_turn_that_cannot_hear_fails_alone() -> None:
    async with connected() as room:
        act = await room.listen()

        def deaf() -> None:
            raise RuntimeError("recognizer")

        act.on_hear = deaf
        await room.send(packet(1, 0))
        assert room.fresh()[-1] == {"type": "cancel", "turn": 1, "reason": "timeout"}
        assert room.closed is None


async def test_a_fatal_error_is_told_before_the_close() -> None:
    async with connected() as room:
        await room.adapter.receive("{")
        assert room.closed == ("invalid_control", 1002)
        error = json.loads(room.link.errors[0])
        assert error == {
            **{"type": "error", "v": 1, "sid": room.sid},
            **{"code": "invalid_control", "fatal": True},
        }
        await room.adapter.receive("{")
        assert len(room.link.errors) == 1


@pytest.mark.parametrize("kind", ["goodbye", "error"])
async def test_the_device_ends_the_session(kind: str) -> None:
    fields: dict[str, object] = (
        {"reason": "sleep"} if kind == "goodbye" else {"code": "overload", "fatal": True}
    )
    async with connected() as room:
        await room.listen()
        await room.tell(kind, **fields)
        assert room.closed == ("", 1000) and room.fresh() == []
        # RES-3. A refused acknowledgement does not prove that the device has it.
        assert room.link.owner._confirmed


async def test_a_refused_acknowledgement_confirms_nothing() -> None:
    async with connected() as room:
        message = {"type": "error", "v": 1, "code": "unsupported_profile", "fatal": True}
        await room.adapter.receive(json.dumps(message))
        assert room.closed == ("", 1000) and not room.link.owner._confirmed


async def test_the_reader_ends_with_the_socket() -> None:
    async with connected() as room:
        reader = asyncio.create_task(room.adapter.run())
        await settle()
        room.peer.incoming.put_nowait(None)
        await settle()
        assert reader.done() and reader.exception() is None and not room.session.check()


# Other controls


async def test_a_notice_is_skipped_until_its_task() -> None:
    async with connected() as room:
        await room.tell(
            "notify", turn=1, kind="departure", ref="d1", args={"stop": "x", "route": "a"}
        )
        assert room.fresh() == [
            {"type": "turn_end", "turn": 1, "outcome": "failed", "next": "idle"}
        ]
        await room.listen(2, 1)
        assert room.closed is None


async def test_telemetry() -> None:
    async with connected() as room:
        await room.tell("health", uptime_ms=5, counters={})
        await room.wake()
        room.act.end(room.wire.frame("turn_end", outcome="ok", next="idle"))
        await settle()
        await room.tell("timing", turn=1, marks={"device_abort_received": 1})
        assert room.closed is None
        await room.tell("health", uptime_ms=6, counters={"unlisted": 1})
        assert room.closed == ("invalid_control", 1002)


async def test_the_first_packet_and_its_pcm_are_dated() -> None:
    """metrics-v1.0. A silence is no packet, and the anchor is where the first PCM starts."""
    async with connected() as room:
        await room.listen()
        marks = room.session.trace.markers
        await room.tell("silence", turn=1, stream=1, sample=0, samples=320)
        assert marks["server_packet_received"] is marks["server_first_usable_pcm"] is None
        await room.clock.advance(20 * MS)
        # The packet waits in the mailbox behind an effect that takes 3 ms.
        fence = room.wire.fence

        def busy() -> None:
            room.clock.now += 3 * MS

        assert room.session.post(fence, busy)
        await room.send(packet(1, 0, sample=320))
        marks = room.session.trace.markers
        assert marks["server_packet_received"] == 20 * MS + 1
        assert marks["server_first_usable_pcm"] == 23 * MS + 1
        await room.clock.advance(20 * MS)
        await room.send(packet(1, 1, sample=640))
        for name in ("server_packet_received", "server_first_usable_pcm"):
            assert room.session.trace.markers[name] == marks[name], "the first one stays"
        assert room.session.trace._anchor == 320


async def test_a_single_final_packet_has_usable_pcm_too() -> None:
    async with connected() as room:
        act = await room.listen()
        raw = bytearray(packet(1, 0))
        raw[1] = 1  # Padded. Its length is known only from the close.
        await room.send(bytes(raw))
        assert room.session.trace.markers["server_packet_received"] is not None
        assert room.session.trace.markers["server_first_usable_pcm"] is None
        await room.tell("listen_close", turn=1, stream=1, reason="stop", packets=1, samples=100)
        assert room.session.trace.markers["server_first_usable_pcm"] is not None
        audio = act.stopped[0][0]
        assert audio is not None and len(audio.pcm) == 200


async def test_a_late_packet_dates_nothing() -> None:
    async with connected() as room:
        await room.listen()
        room.wire.close_upload(Close.TIMEOUT)
        await room.send(packet(1, 0))
        assert room.adapter.discarded == 1
        assert room.session.trace.markers["server_packet_received"] is None


async def test_a_greeting_has_no_capture_stages() -> None:
    async with connected() as room:
        await room.wake()
        marks = room.session.trace.markers
        assert "server_packet_received" not in marks and "server_asr_final" not in marks
        assert "server_first_opus" in marks and "server_output_drained" in marks
        room.act.end(room.wire.frame("turn_end", outcome="ok", next="idle"))
        await settle()
        await room.wake(2, greeting=False)
        assert "server_packet_received" in room.session.trace.markers


async def test_each_upload_gets_its_own_detector() -> None:
    made: list[tuple[int, int]] = []

    def new_input(frame_ms: int, max_payload: int) -> InputStream:
        made.append((frame_ms, max_payload))
        return InputStream(frame_ms, max_payload, vad_factory=lambda: ScriptedVad((True,)))

    async with connected(new_input=new_input) as room:
        act = await room.listen()
        await room.send(packet(1, 0))
        await room.send(packet(1, 1))
        assert made == [(20, 512)]
        assert [w.voiced for audio in act.heard for w in audio.windows] == [True]


async def test_a_hint_needs_a_stream_that_exists() -> None:
    async with connected() as room:
        await room.listen()
        await room.tell("speech_start", turn=1, stream=1, sample=0)
        assert room.adapter.discarded == 0
        await close(room)
        await room.tell("speech_end", turn=1, stream=1, sample=0)
        assert room.adapter.discarded == 1 and room.closed is None
        await room.tell("speech_start", turn=1, stream=3, sample=0)
        assert room.closed == ("invalid_control", 1002)


async def test_a_diagnostic_error_names_a_used_stream() -> None:
    async with connected() as room:
        await room.tell("error", code="busy", fatal=False)
        await answer(room, 1, end=False)
        await room.tell("error", turn=1, stream=2, code="busy", fatal=False)
        assert room.closed is None
        await room.tell("error", turn=1, stream=4, code="busy", fatal=False)
        assert room.closed == ("invalid_control", 1002)


OPENERS: dict[str, dict[str, Any]] = {
    "wake_event": {"source": "button", "greeting": True},
    "listen_open": {"stream": 1, "origin": "button", "mode": "auto", "pre_samples": 0},
    "notify": {"kind": "departure", "ref": "d1", "args": {"stop": "x", "route": "a"}},
}


@pytest.mark.parametrize("kind", OPENERS)
async def test_a_session_that_ends_while_an_opener_waits_starts_nothing(kind: str) -> None:
    async with connected() as room:
        await room.wake()
        release = asyncio.Event()

        async def slow(fence: Fence) -> None:
            try:
                await asyncio.Event().wait()
            finally:
                await release.wait()

        assert room.session.spawn(room.wire.fence, slow)
        await settle()
        await room.tell("cancel", turn=1, reason="button")
        opener = asyncio.create_task(room.tell(kind, turn=2, **OPENERS[kind]))
        await settle()
        assert not opener.done(), "the old turn still unwinds"
        room.session.close()
        release.set()
        await opener
        assert len(room.stage.acts) == 1 and room.wire.number == 1
