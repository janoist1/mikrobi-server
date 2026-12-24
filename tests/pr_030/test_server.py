"""Who the trial server admits, and what it says about a turn. Loopback, real time."""

import asyncio
import ssl
from collections.abc import AsyncIterator, Callable
from contextlib import asynccontextmanager, suppress
from functools import partial
from pathlib import Path
from typing import Any

import pytest

from addon.v1.house import House
from addon.v1.listener import listening
from addon.v1.providers import ANSWER, QUESTION, SETS
from mikrobi.identity.principals import Board
from mikrobi.metrics.trace import SPEECH, Trace
from mikrobi.runtime.service import EXIT_CONFIG
from mikrobi.storage.store import FILE
from tests.harness.clock import Clock
from tests.integration.v1.robot import Robot
from tests.pr_030.private import BEARER, TICK_S, free_port, until, write
from tools.talk import home_server
from tools.talk.folder import REHEARSAL, load

type Files = tuple[Path, Path]
type Tls = tuple[ssl.SSLContext, ssl.SSLContext]
type Said = list[dict[str, Any]]
WALL_S = 20


class Room:
    def __init__(self, port: int, tls: ssl.SSLContext, said: Said) -> None:
        self.authority, self.said, self._tls = f"localhost:{port}", said, tls

    def robot(self, *, board: str = "t25s", secret: str = BEARER) -> Robot:
        robot = Robot(self.authority, secret, self._tls)
        robot.device.offer |= {"board": board}
        return robot

    def names(self) -> list[str]:
        return [line["event"] for line in self.said]


@pytest.fixture
def open_room(
    tmp_path: Path, loopback_files: Files, loopback_tls: Tls, monkeypatch: pytest.MonkeyPatch
) -> Callable[[], Any]:
    @asynccontextmanager
    async def opened() -> AsyncIterator[Room]:
        port, said, stop = free_port(), list[dict[str, Any]](), asyncio.Event()

        def report(event: str, **fields: str | int) -> None:
            said.append({"event": event, **fields})

        monkeypatch.setattr(home_server, "report", report)
        private = write(tmp_path / "private", loopback_files, port=port)
        home, data = load(private, loopback=True), private / REHEARSAL
        serving = asyncio.create_task(home_server.serve(home, SETS["doubles"], stop, data))
        room = Room(port, loopback_tls[0], said)
        async with asyncio.timeout(WALL_S):
            await until(lambda: "ready" in room.names() or serving.done())
            try:
                yield room
            finally:
                stop.set()
                await serving
        assert said[-1] == {"event": "stopped", "failures": 0}

    return opened


@pytest.mark.asyncio
async def test_the_t25s_talks_and_its_turns_are_told(
    open_room: Callable[[], Any], tmp_path: Path
) -> None:
    async with open_room() as room:
        robot = room.robot()
        assert await robot.dial() == 101
        robot.hello()
        await until(lambda: "robot_connected" in room.names())
        assert robot.device.state == "open"
        robot.wake()
        await until(lambda: room.names()[-1] == "turn_finished", robot)
        assert robot.last("turn_end")["outcome"] == "ok"
        robot.listen("manual")
        for _ in range(30):
            assert robot.speak(voiced=True)
            await asyncio.sleep(TICK_S)
        robot.stop()
        await until(lambda: room.names().count("turn_finished") == 2, robot)
        robot.wake()
        await until(lambda: room.names()[-1] == "turn_started", robot)
        robot.cut()
        await until(lambda: "robot_gone" in room.names())
    assert room.names() == [
        *("ready", "robot_connected"),
        *("turn_started", "turn_finished") * 3,
        *("robot_gone", "stopped"),
    ]
    stored = (tmp_path / "private" / REHEARSAL / FILE).read_bytes()
    assert QUESTION.encode() in stored and ANSWER.encode() in stored
    assert QUESTION not in str(room.said) and ANSWER not in str(room.said)
    greeting, answer, cut = (line for line in room.said if line["event"] == "turn_finished")
    base = {"event": "turn_finished", "connection": 1, "timeouts": 0, "gaps": 0}
    assert greeting == base | {"turn": 1, "kind": "greeting", "result": "played"}
    waited = {name: answer.pop(name) for name in ("asr_ms", "audio_ms")}
    assert 0 <= waited["asr_ms"] <= waited["audio_ms"] < 5_000
    answer.pop("model_ms", None)
    assert answer == base | {"turn": 2, "kind": "question", "result": "played"}
    assert cut == base | {"turn": 3, "kind": "greeting", "result": "aborted"}


@pytest.mark.asyncio
async def test_a_question_after_the_wake_phrase_is_answered(open_room: Callable[[], Any]) -> None:
    async with open_room() as room:
        robot = room.robot()
        assert await robot.dial() == 101
        robot.hello()
        await until(lambda: robot.device.state == "open")
        robot.act("listen", mode="auto", pre=6_400, work=0, origin="wake")
        for packet in range(200):  # The server ends it long before.
            if not robot.speak(voiced=packet < 50):
                break
            await asyncio.sleep(TICK_S)
        await until(lambda: room.names()[-1] == "turn_finished", robot)
        assert robot.last("turn_end")["outcome"] == "ok"


@pytest.mark.asyncio
async def test_a_turn_that_runs_at_the_stop_is_told_too(open_room: Callable[[], Any]) -> None:
    async with open_room() as room:
        robot = room.robot()
        assert await robot.dial() == 101
        robot.hello()
        await until(lambda: robot.device.state == "open")
        robot.wake()
        await until(lambda: "turn_started" in room.names())
    assert room.names()[-3:] == ["turn_finished", "robot_gone", "stopped"]
    assert room.said[-3]["result"] == "aborted"


@pytest.mark.asyncio
async def test_a_sim_or_a_wrong_token_gets_no_session(open_room: Callable[[], Any]) -> None:
    async with open_room() as room:
        sim = room.robot(board="sim")
        assert await sim.dial() == 101
        sim.hello()
        await sim.socket.lost.wait()
        assert sim.closed is not None and "hello_ack" not in sim.flow
        for secret in ("wrong", BEARER + "x", BEARER[:-1]):
            assert await room.robot(secret=secret).dial() == 401
    assert room.names() == ["ready", "stopped"]


@pytest.mark.asyncio
async def test_a_sim_credential_is_refused_by_the_board_set(loopback_tls: Tls) -> None:
    """Also if somebody enrolled a sim there, and the other way round by default."""
    for board, chosen, status in (
        (Board.SIM, Board.T25S, 403),
        (Board.T25S, None, 403),
        (Board.T25S, Board.T25S, 101),
        (Board.SIM, None, 101),
    ):
        default = partial(listening, house := House(1, 1, board=board, secret=BEARER))
        opened = partial(default, boards=frozenset({chosen})) if chosen else default
        async with opened(loopback_tls[1], SETS["doubles"]) as listener:
            robot = Robot(listener.authority, house.robots[0].secret, loopback_tls[0])
            assert await robot.dial() == status, board
            robot.socket.transport.abort()
            await robot.socket.lost.wait()


@pytest.mark.asyncio
async def test_it_binds_to_the_one_address(
    loopback_tls: Tls, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Asked of the loop, because a test has no second address that is always there."""
    asked: list[object] = []

    async def create_server(factory: object, host: object, port: object, **_: object) -> None:
        asked.append(host)
        raise OSError

    monkeypatch.setattr(asyncio.get_running_loop(), "create_server", create_server)
    for opened in (listening, partial(listening, address="192.0.2.1")):
        with suppress(OSError):
            async with opened(House(1), loopback_tls[1], SETS["doubles"]):
                raise AssertionError
    assert asked == ["127.0.0.1", "192.0.2.1"]


def test_a_given_secret_is_for_one_robot() -> None:
    (robot,) = House(1, 1, board=Board.T25S, secret=BEARER).robots
    assert (robot.secret, robot.board, robot.principal) == (BEARER, "t25s", "h1d1-t25s")
    for wrong in ((2, 1), (1, 2)):
        with pytest.raises(ValueError):
            House(*wrong, secret=BEARER)
    assert {robot.board for robot in House().robots} == {Board.SIM}


def test_a_turn_without_a_sound_or_with_a_fault() -> None:
    clock = Clock()
    trace = Trace(clock, SPEECH)
    trace.mark("server_endpoint_decided")
    clock.now += 250_000
    trace.mark("server_asr_final")
    base = {"kind": "question", "timeouts": 0, "gaps": 0, "asr_ms": 250}
    assert home_server.described(trace) == base | {"result": "silent"}
    trace.increment("timeouts")
    trace.expect(["server_abort_received"])
    trace.mark("server_abort_received")
    assert home_server.described(trace) == base | {"result": "aborted", "timeouts": 1}


def test_wrong_options_start_nothing(
    tmp_path: Path, loopback_files: Files, events: Callable[[], Said]
) -> None:
    private = str(write(tmp_path / "private", loopback_files))
    # The last one is a good folder on loopback, which the command line cannot allow.
    for args in ([], [private], [str(tmp_path / "none"), "doubles"], [private, "doubles"]):
        assert home_server.main(args) == EXIT_CONFIG
    assert home_server.main([private, "azure"], loopback=True) == EXIT_CONFIG
    assert events() == [{"event": "options_rejected"}] * 5
