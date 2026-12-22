"""What a message meets at the moment it arrives: a full mailbox, a blocked line, an end that
only one side knows yet. Reviews of the first version found these."""

import asyncio
from collections.abc import Callable
from typing import Any

import pytest

from mikrobi.adapters.v1.turn.wire import _Pull
from mikrobi.dialogue.turn.ports import Close, Role
from mikrobi.media.input.stream import InputStream
from tests.harness.clock import settle
from tests.sv_021.rig import FRAME, MS, Room, Source, connected, packet
from tests.sv_021.test_adapter import answer, close

pytestmark = pytest.mark.asyncio
RETRY = {"type": "error", "code": "retry_capture", "fatal": False}
OVERRUN = {"type": "cancel", "turn": 1, "reason": "backpressure"}
IDLE = {"type": "turn_end", "turn": 1, "outcome": "empty", "next": "idle"}


def block(room: Room) -> None:
    """A control of the session is out, and the line does not take the next frame."""
    room.peer.drained.clear()
    assert room.session.send(room.session.socket_fence, room.text("error", code="busy"))


def flood(room: Room) -> None:
    for _ in range(28):
        assert room.session.post(room.wire.fence, lambda: None)


def cancel(room: Room, reason: str = "shutdown") -> None:
    assert room.session.cancel(room.wire.fence, room.wire.frame("cancel", reason=reason))


# The mailbox is full


@pytest.mark.parametrize("blocked", [55, 90, 300])
async def test_an_overrun_fences_at_once_behind_a_blocked_line(blocked: int) -> None:
    async with connected() as room:
        await room.listen()
        block(room)
        await settle()
        room.fresh()
        start = room.clock.now

        async def overrun() -> None:
            flood(room)
            await room.adapter.receive(packet(1, 0))

        taken = asyncio.create_task(overrun())
        await settle()
        assert taken.done() and not room.session.live(room.wire.fence)
        marks = room.session.trace.markers
        assert marks["server_abort_received"] == marks["server_abort_turn_fenced"] == start + 1
        await room.clock.advance(blocked * MS)
        room.peer.drained.set()
        await settle()
        if blocked < 60:
            assert room.fresh() == [RETRY, OVERRUN] and room.closed is None
        else:  # FEN-8. Nothing of it could be written inside the budget.
            assert room.fresh() == [] and room.closed == ("", 1011)


async def test_only_a_lost_capture_is_worth_a_retry() -> None:
    async with connected() as room:
        await room.listen()
        await close(room)
        room.fresh()
        flood(room)
        await close(room)
        assert room.fresh() == [OVERRUN]


# A playout report counts as of its arrival


async def test_a_drain_before_our_end_is_out_is_a_breach() -> None:
    """MED-9. The line takes media_end in the pass right after the false report."""
    async with connected() as room:
        await answer(room, 1, end=False)
        room.peer.ready.clear()
        room.act.say()
        await settle()
        assert room.act.wire.replies[0].end == 480, "media_end waits for the line"
        room.peer.ready.set()
        await room.playout(1, 480, drained=True)
        assert room.closed == ("invalid_control", 1002) and room.act.finished == []


async def test_a_drain_in_time_is_not_late_because_of_our_mailbox() -> None:
    async with connected() as room:
        await answer(room, 1)
        await room.playout(1, 240)
        await room.clock.advance(999 * MS)

        def busy() -> None:
            room.clock.now += 2 * MS

        assert room.session.post(room.wire.fence, busy)
        await room.playout(1, 480, drained=True)
        await room.clock.advance(5 * MS)
        assert room.act.finished == [480] and "cancel" not in room.kinds()


async def test_a_dialogue_that_fails_on_a_report_costs_its_turn() -> None:
    async with connected() as room:
        await answer(room, 1, end=False)

        def broken(played: int) -> None:
            raise RuntimeError("history")

        room.act.wire.replies[0].progress = broken
        await room.playout(1, 240)
        assert room.fresh()[-1] == {"type": "cancel", "turn": 1, "reason": "timeout"}
        assert room.closed is None


# Our turn_end waits for the line


async def ending(room: Room) -> None:
    await room.listen()
    await close(room)
    block(room)
    room.act.end(room.wire.turn_end("empty", "idle"))  # type: ignore[arg-type]
    await settle()
    room.fresh()
    assert not room.session.live(room.wire.fence)


async def test_a_waiting_end_leaves_the_turn_open_for_the_device() -> None:
    async with connected() as room:
        await ending(room)
        before = room.adapter.discarded
        await close(room)  # CLO-4. An identical repeat.
        await room.send(packet(1, 0))
        await room.tell("speech_end", turn=1, stream=1, sample=0)
        assert room.adapter.discarded == before + 3 and room.closed is None
        assert len(room.act.stopped) == 1 and room.act.heard == []
        room.peer.drained.set()
        await settle()
        assert room.fresh() == [IDLE]
        await room.listen(2, 3)
        assert room.closed is None


@pytest.mark.parametrize(
    ("kind", "fields"),
    [
        ("listen_close", {"stream": 1, "reason": "limit", "packets": 0, "samples": 0}),
        ("cancelled", {}),
        ("timing", {"marks": {}}),
        ("error", {"stream": 3, "code": "busy", "fatal": False}),
    ],
    ids=lambda value: value if isinstance(value, str) else "",
)
async def test_a_breach_counts_until_our_end_is_out(kind: str, fields: dict[str, Any]) -> None:
    async with connected() as room:
        await ending(room)
        await room.tell(kind, turn=1, **fields)
        assert room.closed == ("invalid_control", 1002)


async def test_after_our_end_everything_of_the_turn_is_late() -> None:
    """FEN-5. The same contradiction as above, but the socket has taken turn_end."""
    async with connected() as room:
        await ending(room)
        room.peer.drained.set()
        await settle()
        before = room.adapter.discarded
        fields = {"reason": "limit", "packets": 0, "samples": 0}
        await room.tell("listen_close", turn=1, stream=1, **fields)
        await room.tell("cancelled", turn=1)
        await room.tell("error", turn=1, stream=1, code="busy", fatal=False)
        assert room.adapter.discarded == before + 3 and room.closed is None


async def test_an_input_that_waited_while_the_turn_ended_is_still_judged() -> None:
    async with connected() as room:
        act = await room.listen()
        await close(room)
        block(room)
        await settle()

        def end() -> None:
            act.end(act.wire.frame("turn_end", outcome="empty", next="idle"))

        assert room.session.post(room.wire.fence, end)
        for _ in range(20):  # The turn returns while the contradiction waits behind these.
            assert room.session.post(room.wire.fence, lambda: None)
        fields = {"reason": "limit", "packets": 0, "samples": 0}
        await room.tell("listen_close", turn=1, stream=1, **fields)
        assert room.closed == ("invalid_control", 1002) and len(act.stopped) == 1


async def test_a_cancel_replaces_our_waiting_end() -> None:
    async with connected() as room:
        await ending(room)
        await room.tell("cancel", turn=1, reason="button")
        assert kept(room) == (False, False), "no work is left that could release them"
        room.peer.drained.set()
        await settle()
        assert room.fresh() == [{"type": "cancelled", "turn": 1}]
        await room.listen(2, 3)
        assert room.closed is None


# Streams end with their turn, and all of them with the session


def kept(room: Room) -> tuple[bool, bool]:
    return room.streams._upload is not None, room.streams._playback is not None


async def test_our_cancel_releases_the_upload_before_it_is_out() -> None:
    made: list[InputStream] = []

    def new_input(frame_ms: int, max_payload: int) -> InputStream:
        made.append(InputStream(frame_ms, max_payload))
        return made[-1]

    async with connected(new_input=new_input) as room:
        await room.listen()
        await room.send(packet(1, 0))
        assert made[0]._tail and kept(room) == (True, False)
        block(room)
        await settle()
        cancel(room)
        await settle()
        assert not room.wire.asked, "the cancel waits for the line"
        assert kept(room) == (False, False) and not made[0]._tail and made[0]._vad is None


async def test_a_cancel_before_the_turn_ran_releases_the_upload_too() -> None:
    async with connected() as room:
        fields = {"origin": "button", "mode": "auto", "pre_samples": 0}
        await room.adapter.receive(room.text("listen_open", turn=1, stream=1, **fields))
        cancel(room)
        await settle()
        assert kept(room) == (False, False)


async def test_our_end_releases_the_streams_when_it_is_out() -> None:
    async with connected() as room:
        await answer(room, 1)
        await room.playout(1, 480, drained=True)
        await room.clock.advance(5 * MS)
        block(room)
        room.act.end(room.wire.frame("turn_end", outcome="ok", next="idle"))
        await settle()
        assert kept(room) == (True, True)
        room.peer.drained.set()
        await settle()
        assert kept(room) == (False, False)


WAYS: dict[str, Callable[[Room, asyncio.Task[None]], object]] = {
    "eof": lambda room, _: room.peer.incoming.put_nowait(None),
    "goodbye": lambda room, _: room.peer.incoming.put_nowait(room.text("goodbye", reason="idle")),
    "breach": lambda room, _: room.peer.incoming.put_nowait("{"),
    "ours": lambda room, _: room.session.close(1011),
    "replaced": lambda room, _: room.link.owner._end(1008),
    "reader": lambda _, reader: reader.cancel(),
}


@pytest.mark.parametrize("way", WAYS)
async def test_every_way_out_closes_the_streams(way: str) -> None:
    async with connected() as room:
        await room.listen()
        await room.send(packet(1, 0))
        reader = asyncio.create_task(room.adapter.run())
        await settle()
        WAYS[way](room, reader)
        await settle()
        assert kept(room) == (False, False) and room.streams._closed
        assert not room.session.check()
        await asyncio.gather(reader, return_exceptions=True)


# Media and hints belong to the stream that they name


async def test_only_the_live_upload_dates_the_first_packet() -> None:
    async with connected() as room:
        await room.listen()
        await room.tell("cancel", turn=1, reason="button")
        await room.listen(2, 3)
        await room.send(packet(1, 0))
        assert room.session.trace.markers["server_packet_received"] is None
        assert room.adapter.discarded == 1
        await room.clock.advance(50 * MS)
        await room.send(packet(3, 0))
        assert room.session.trace.markers["server_packet_received"] == 50 * MS + 1


@pytest.mark.parametrize(
    "raw",
    [b"", b"\2" + packet(1, 0)[1:], packet(3, 0), packet(2, 0)],
    ids=["empty", "version", "future", "parity"],
)
async def test_an_illegal_packet_dates_nothing(raw: bytes) -> None:
    async with connected() as room:
        await room.listen()
        await room.send(raw)
        assert room.session.trace.markers["server_packet_received"] is None
        assert room.closed == ("invalid_media", 1002)


async def test_a_hint_is_late_for_its_own_stream() -> None:
    async with connected() as room:
        await answer(room, 1, end=False)
        await room.tell("speech_end", turn=1, stream=1, sample=0)
        assert room.adapter.discarded == 1, "the playback is live, not the upload"
        await room.tell("cancel", turn=1, reason="button")
        await room.listen(2, 3)
        await room.tell("speech_start", turn=2, stream=1, sample=0)
        assert room.adapter.discarded == 2
        await room.tell("speech_start", turn=2, stream=3, sample=0)
        assert room.adapter.discarded == 2 and room.closed is None


# Both sides cancel


@pytest.mark.parametrize("both", [False, True])
@pytest.mark.parametrize("reported", [False, True])
@pytest.mark.parametrize("named", [4, 2, None])
async def test_which_playback_a_cancelled_may_name(
    both: bool, reported: bool, named: int | None
) -> None:
    """FEN-3. Only a device that had cancelled too may have missed the last media_begin."""
    async with connected() as room:
        await room.listen()
        await close(room)
        room.act.play(Role.FILLER)
        room.act.say(FRAME)
        await settle()
        await room.playout(1, 480, drained=True)
        await room.clock.advance(10 * MS)
        room.act.play()
        room.act.say(FRAME, end=False)
        await settle()
        if reported:
            await room.playout(1, 0, stream=4)
        cancel(room)
        await settle()
        if both:
            await room.tell("cancel", turn=1, reason="button")
        report = {} if named is None else {"playback_stream": named, "played": 480 * (named == 2)}
        await room.tell("cancelled", turn=1, **report)
        legal = named == 4 or (named == 2 and both and not reported)
        assert room.closed == (None if legal else ("invalid_control", 1002))


@pytest.mark.parametrize("side", ["server", "device"])
async def test_a_cancelled_turn_has_timing(side: str) -> None:
    async with connected() as room:
        await room.wake()
        if side == "server":
            cancel(room)
            await settle()
        else:
            await room.tell("cancel", turn=1, reason="button")
        await room.tell("timing", turn=1, marks={})
        assert room.closed is None


async def test_a_crossed_upload_can_be_named_later() -> None:
    async with connected() as room:
        await room.wake(greeting=False)
        cancel(room)
        fields = {"origin": "wake", "mode": "auto", "pre_samples": 0}
        await room.tell("listen_open", turn=1, stream=1, **fields)
        await room.tell("cancel", turn=1, stream=1, reason="button")
        assert room.closed is None and room.kinds() == ["cancel", "cancelled"]


# Small rules


async def test_a_filler_is_never_remembered() -> None:
    async with connected() as room:
        await room.listen()
        await close(room)
        act = room.act
        act.do(lambda: act.wire.transcript("Kérdés?"))
        act.play(Role.FILLER)
        await settle()
        act.wire.cue(0, None, "Nézzük.")
        act.say(FRAME)
        await settle()
        await room.playout(1, 480, drained=True)
        text = room.link.owner._turns[1]
        assert text is not None and text.spoken == ""


async def test_an_upload_at_the_limit_of_its_reservation_wins() -> None:
    async with connected() as room:
        await room.wake(greeting=False)
        state = room.adapter._state
        assert state is not None and (reserved := state.reserved) is not None
        await room.listen(1, 1)
        await reserved._limit(room.clock.now)  # The timer was already ready to run.
        assert room.session.live(room.wire.fence)


async def test_a_finished_source_is_no_wait() -> None:
    async with connected() as room:
        source = Source()
        pull = _Pull(room.clock, source)
        source.chunks.put_nowait(None)
        with pytest.raises(StopAsyncIteration):
            await anext(pull)
        assert pull.since is None


async def test_our_close_makes_the_waiting_packet_late() -> None:
    """The turn's own close and a packet cross in the mailbox. The counts stay ours."""
    async with connected() as room:
        act = await room.listen()
        room.fresh()
        assert room.session.post(room.wire.fence, lambda: act.wire.close_upload(Close.ENDPOINT))
        await room.send(packet(1, 0))
        assert act.heard == [] and room.adapter.discarded == 1
        (end,) = room.fresh()
        assert (end["packets"], end["samples"]) == (0, 0)
