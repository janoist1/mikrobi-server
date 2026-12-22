"""What one socket can do to the server: silence, floods, a full pipe and broken frames."""

import asyncio
from socket import SO_RCVBUF, SO_SNDBUF, SOL_SOCKET

import pytest

from addon.v1.frames import Frames, Op
from addon.v1.link import IDLE_US, INBOX, PONG_US
from mikrobi.adapters.v1.control import ControlError
from mikrobi.sessions.core.writer import WRITE_US
from tests.integration.v1.rig import MS, Tls, lab
from tests.integration.v1.robot import BINARY, PING, TEXT, frame
from tests.integration.v1.test_turns import check_reply, thoughtful

pytestmark = pytest.mark.asyncio
TLS_READ = 512 * 1024
"""asyncio's TLS layer hands over at most this much at once: what it held back plus one read."""


async def test_an_idle_robot_is_kept_and_a_dead_one_is_not(
    loopback_tls: Tls, monkeypatch: pytest.MonkeyPatch
) -> None:
    async with lab(loopback_tls, monkeypatch) as room:
        robot = room.robot()
        await room.connect(robot)
        await room.run(IDLE_US - 1)
        assert robot.pings == 0
        await room.run(1)
        assert robot.pings == 1
        await room.run(5 * IDLE_US)
        assert robot.pings == 6 and robot.closed is None
        robot.answers_pings = False
        await room.run(IDLE_US + PONG_US - 1)
        assert robot.pings == 7 and robot.closed is None
        await room.run(1)
        assert robot.closed == 1011 and not room.listener.connections


async def test_the_server_answers_a_ping_beside_a_turn(
    loopback_tls: Tls, monkeypatch: pytest.MonkeyPatch
) -> None:
    async with lab(loopback_tls, monkeypatch) as room:
        robot = room.robot()
        await room.connect(robot)
        robot.listen("manual")
        await room.say(robot)
        robot.socket.write(frame(PING, b"here"))
        robot.stop()
        await room.finish(robot)
        assert robot.pongs == [b"here"]
        check_reply(robot)


async def test_a_robot_that_does_not_read_loses_only_its_own_session(
    loopback_tls: Tls, monkeypatch: pytest.MonkeyPatch
) -> None:
    """The pipe is filled with answers to pings. Then a reply finds no room."""
    async with lab(loopback_tls, monkeypatch, providers=thoughtful) as room:
        deaf, other = room.robot(0), room.robot(1)
        await room.connect(deaf)
        await room.connect(other)
        deaf.listen("manual")
        other.listen("manual")
        await room.say(deaf)
        await room.say(other)
        connection = room.served(deaf)
        link, session = room.link(deaf), connection.session
        assert session is not None
        deaf.socket.pause()
        # Fixed buffers. Linux would let both grow while the test runs.
        deaf.socket.transport.get_extra_info("socket").setsockopt(SOL_SOCKET, SO_RCVBUF, 65_536)
        link.meter.get_extra_info("socket").setsockopt(SOL_SOCKET, SO_SNDBUF, 65_536)
        for _ in range(500):
            for _ in range(50):  # Longer than a delayed TCP acknowledgement.
                if not link._stuck:
                    break
                await asyncio.sleep(0.005)
            else:
                break
            deaf.socket.write(frame(PING, bytes(125)) * 50)
            await room.rest()
        assert link._stuck, "the pipe never filled"
        # Nothing may hide in the TLS layer, or the peer would look like a reading one.
        assert link.meter._ssl_protocol._transport.get_write_buffer_size() < 4_096
        written = link.meter.written
        deaf.socket.write(frame(PING, bytes(125)) * 50)
        await room.rest()
        assert link.meter.written == written, "a pong queued behind a blocked peer"
        deaf.stop()
        other.stop()
        await room.rest()
        assert session.check()
        await room.run(WRITE_US)
        assert not session.check() and connection not in room.listener.connections
        assert session.trace.counters["queue_high_water"] <= 28
        await room.finish(other)
        check_reply(other)


async def test_a_flood_waits_in_the_robots_own_window(
    loopback_tls: Tls, monkeypatch: pytest.MonkeyPatch
) -> None:
    """W0: the queue in front of the session has a bound, and nothing is lost behind it."""
    count = 20_000
    async with lab(loopback_tls, monkeypatch) as room:
        robot = room.robot()
        await room.connect(robot)
        link = room.link(robot)
        text = f'{{"type":"health","v":1,"sid":"{robot.sid}","uptime_ms":1,"counters":{{}}}}'
        robot.socket.write(frame(TEXT, text.encode()) * count)
        await room.until(lambda: link.taken == robot.socket.sent and not link.waiting)
        assert link.taken > 2 * TLS_READ, "too short to need a second read"
        assert link.peak == INBOX
        assert link.peak_bytes <= TLS_READ + 8_192
        assert robot.closed is None
        await room.ask(robot, "manual")
        await room.finish(robot)
        check_reply(robot)


async def test_an_upload_in_one_burst_costs_its_turn_only(
    loopback_tls: Tls, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Five seconds of speech at once, which no robot can record."""
    async with lab(loopback_tls, monkeypatch, healthy=False) as room:
        robot = room.robot()
        await room.connect(robot)
        connection = room.served(robot)
        assert connection.session is not None
        robot.listen("manual")
        for _ in range(250):
            assert robot.speak(voiced=True)
        await room.run(1_000 * MS)
        assert connection.link.peak <= INBOX
        assert connection.session.mailbox_depth <= 28
        if robot.device.streams["up"] is not None:
            robot.stop()
        await room.run(20_000 * MS)
        assert robot.closed is None and room.listener.failures == 0
        robot.log.clear()
        await room.ask(robot, "manual")
        await room.finish(robot)
        check_reply(robot)


# The masks are random, so the cases need fixed names: the gate compares them between processes.
BROKEN: list[tuple[int, str, bytes]] = [
    (1002, "invalid_control", frame(TEXT, b"{}", masked=False)),
    (1002, "invalid_control", b"\xc1" + frame(TEXT, b"{}")[1:]),
    (1002, "invalid_control", frame(3, b"")),
    (1002, "invalid_control", frame(PING, b"", final=False)),
    (1002, "invalid_control", frame(PING, bytes(126))),
    (1002, "invalid_control", frame(0, b"{}")),
    (1002, "invalid_control", frame(TEXT, b"{", final=False) + frame(TEXT, b"}")),
    (1002, "invalid_control", b"\x81\xfe\x00\x02" + bytes(6)),
    (1009, "too_large", frame(TEXT, bytes(8_193))),
    (1009, "too_large", frame(BINARY, bytes(5_000), final=False) + frame(0, bytes(3_193))),
    (1009, "too_large", b"\x82\xff" + (1 << 62).to_bytes(8)),
]


@pytest.mark.parametrize(("close", "code", "broken"), BROKEN, ids=range(len(BROKEN)))
async def test_the_framing_itself_refuses(close: int, code: str, broken: bytes) -> None:
    """Not the parser of controls behind it, which would answer most of these alike."""
    whole, slow = Frames(), Frames()
    whole.feed(broken)
    with pytest.raises(ControlError) as error:
        while whole.next() is not None:
            pass
    assert (error.value.code, error.value.close) == (code, close)
    with pytest.raises(ControlError):
        for at in range(len(broken)):
            slow.feed(broken[at : at + 1])
            while slow.next() is not None:
                pass


async def test_the_longest_message_passes() -> None:
    frames = Frames()
    frames.feed(frame(TEXT, bytes(8_000), final=False) + frame(0, bytes(192)) + frame(PING, b""))
    assert frames.next() == (Op.TEXT, bytes(8_192))
    assert frames.next() == (Op.PING, b"") and frames.next() is None and frames.buffered == 0


@pytest.mark.parametrize(("close", "code", "broken"), BROKEN, ids=range(len(BROKEN)))
async def test_broken_framing_ends_the_session(
    close: int, code: str, broken: bytes, loopback_tls: Tls, monkeypatch: pytest.MonkeyPatch
) -> None:
    async with lab(loopback_tls, monkeypatch) as room:
        robot = room.robot()
        await room.connect(robot)
        # One byte at a time, so that every partial header is seen.
        for at in range(0, min(len(broken), 20)):
            robot.socket.write(broken[at : at + 1])
        robot.socket.write(broken[20:])
        robot.write('{"type":"goodbye"}')
        await room.until(robot.socket.lost.is_set)
        assert (robot.last("error")["code"], robot.closed) == (code, close)


async def test_undecodable_text_is_no_media(
    loopback_tls: Tls, monkeypatch: pytest.MonkeyPatch
) -> None:
    async with lab(loopback_tls, monkeypatch) as room:
        robot = room.robot()
        await room.connect(robot)
        robot.socket.write(frame(TEXT, b'{"type":"\xff"}'))
        await room.until(robot.socket.lost.is_set)
        assert (robot.last("error")["code"], robot.closed) == ("invalid_control", 1007)


async def test_fragments_make_one_message_and_a_close_is_answered(
    loopback_tls: Tls, monkeypatch: pytest.MonkeyPatch
) -> None:
    async with lab(loopback_tls, monkeypatch) as room:
        robot = room.robot()
        assert await robot.dial() == 101
        write, robot.socket.write = robot.socket.write, lambda data: held.append(data)  # type: ignore[method-assign]
        held: list[bytes] = []
        robot.hello()
        robot.socket.write = write  # type: ignore[method-assign]
        key, body = held[0][4:8], held[0][8:]
        text = bytes(b ^ key[i % 4] for i, b in enumerate(body))
        half = len(text) // 2
        write(frame(TEXT, text[:half], final=False) + frame(PING, b"between"))
        write(frame(0, text[half:]))
        await room.until(lambda: robot.device.state == "open")
        assert robot.pongs == [b"between"]
        write(frame(8, (1000).to_bytes(2)))
        await room.until(robot.socket.lost.is_set)
        assert robot.closed == 1000 and robot.flow == ["hello_ack"]
        assert not room.listener.connections
