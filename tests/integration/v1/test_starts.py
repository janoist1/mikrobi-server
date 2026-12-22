"""Twenty private starts, and the end of each."""

import asyncio
import json
import os
import signal
import socket
import ssl
import threading
from collections.abc import Callable, Iterator
from contextlib import suppress
from functools import partial
from pathlib import Path
from typing import Any

import pytest
from aiohttp import ClientSession, WSMsgType

from addon.v1 import __main__ as entry
from addon.v1.house import House
from addon.v1.listener import listening
from addon.v1.providers import SETS
from mikrobi.runtime.diagnostics import report
from mikrobi.runtime.service import EXIT_CLEAN, EXIT_CONFIG, EXIT_FAILED
from tests.integration.v1.rig import Tls, lab

type Events = Callable[[], list[dict[str, Any]]]


@pytest.mark.asyncio
@pytest.mark.parametrize("start", range(20))
async def test_twenty_starts(
    start: int, loopback_tls: Tls, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Each one binds, greets, says goodbye and leaves nothing. lab() checks the rest."""
    async with lab(loopback_tls, monkeypatch) as room:
        robot = room.robot(start % 2)
        await room.connect(robot)
        robot.wake()
        await room.finish(robot)
        port = room.listener.port
    # The orderly end came as goodbye and 1000, while the robot was idle.
    assert robot.flow[-1] == "goodbye" and robot.closed == 1000
    with pytest.raises(ConnectionRefusedError):
        socket.create_connection(("127.0.0.1", port))


@pytest.mark.asyncio
async def test_a_foreign_client_in_real_time(loopback_tls: Tls) -> None:
    """aiohttp's own WebSocket client and the process clock, so nothing here is our double."""
    house = House(1)
    async with (
        listening(house, loopback_tls[1], SETS["doubles"]) as listener,
        ClientSession() as http,
        http.ws_connect(
            f"https://{listener.authority}/mikrobi/v1/",
            ssl=loopback_tls[0],
            protocols=["mikrobi.v1"],
            headers={"Authorization": f"Bearer {house.robots[0].secret}"},
            compress=0,
        ) as socket,
    ):
        hello = {"type": "hello", "v": 1, "board": "sim", "minor": 0, "build": "b"}
        hello |= {"max_payload": 512, "up": [20], "down": [20]}
        await socket.send_json(hello | {"caps": ["half_duplex", "cancel", "playout"]})
        ack = await socket.receive_json(timeout=10)
        assert (socket.protocol, ack["type"]) == ("mikrobi.v1", "hello_ack")
        wake = {"type": "wake_event", "v": 1, "sid": ack["sid"], "turn": 1}
        await socket.send_json(wake | {"source": "button", "greeting": True})
        begun = [(await socket.receive_json(timeout=10))["type"] for _ in range(2)]
        assert begun == ["reply_begin", "media_begin"]
        assert len(await socket.receive_bytes(timeout=10)) > 16
        await listener.stop()
        while (last := await socket.receive(timeout=10)).type is not WSMsgType.CLOSE:
            pass
        assert last.data == 1000
    assert listener.failures == 0


def test_every_house_has_its_own_secrets(tmp_path: Path) -> None:
    one, two = House(2, 2), House(2, 2)
    one.write(tmp_path)
    secrets = {robot.secret for house in (one, two) for robot in house.robots}
    assert len(secrets) == 8
    for robot in one.robots:
        file = tmp_path / robot.name
        assert file.read_text() == robot.secret and file.stat().st_mode & 0o777 == 0o600
        assert robot.secret not in repr(robot)
    with pytest.raises(FileExistsError):
        one.write(tmp_path)
    for wrong in ((0, 1), (1, 0), (5, 4)):
        with pytest.raises(ValueError):
            House(*wrong)


@pytest.fixture
def started(
    loopback_tls: Tls, monkeypatch: pytest.MonkeyPatch
) -> Iterator[tuple[list[Path], int, list[float]]]:
    """main() without its two outside calls: openssl, which no test may start, and the hard exit."""
    roots: list[Path] = []
    armed: list[float] = []

    def certified(root: Path) -> None:
        assert root.stat().st_mode & 0o777 == 0o700 and not list(root.iterdir())
        roots.append(root)

    def context(root: Path) -> ssl.SSLContext:
        return loopback_tls[1]

    reading, writing = os.pipe()
    monkeypatch.setattr(entry, "certify", certified)
    monkeypatch.setattr(entry, "server_tls", context)
    monkeypatch.setattr(entry, "arm_hard_exit", armed.append)
    monkeypatch.setattr(entry, "STDIN", reading)
    # Without a factory, run() drops the loop that pytest-asyncio keeps for the other tests.
    monkeypatch.setattr(entry, "run", partial(asyncio.run, loop_factory=asyncio.new_event_loop))
    yield roots, writing, armed
    with suppress(OSError):
        os.close(writing)
    for thread in threading.enumerate():
        if thread.name == entry.WATCH:  # It must not outlive the replaced hard exit.
            thread.join(5)
            assert not thread.is_alive()
    os.close(reading)


@pytest.mark.parametrize(
    ("end", "providers"),
    [("SIGTERM", "doubles"), ("SIGINT", "doubles"), ("stdin", "addon.v1.providers:doubles")],
)
def test_the_process_from_ready_to_its_end(
    end: str,
    providers: str,
    started: tuple[list[Path], int, list[float]],
    loopback_tls: Tls,
    events: Events,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    roots, stdin, armed = started
    real, statuses, clients = report, list[bytes](), list[threading.Thread]()

    def visit(port: int) -> None:
        """A whole request, from another thread as from another process. Then the end."""
        with (
            socket.create_connection(("127.0.0.1", port), 10) as plain,
            loopback_tls[0].wrap_socket(plain, server_hostname="127.0.0.1") as client,
        ):
            client.sendall(b"GET / HTTP/1.1\r\nHost: x\r\n\r\n")
            statuses.append(client.recv(12))
            while client.recv(4096):
                pass
        if end == "stdin":
            os.close(stdin)
        else:
            os.kill(os.getpid(), getattr(signal, end))

    def reported(event: str, **fields: str | int) -> None:
        real(event, **fields)
        if event == "ready":
            root = Path(str(fields["credentials"]))
            assert {file.name for file in root.iterdir()} == {"h1d1", "h1d2"}
            clients.append(threading.Thread(target=visit, args=[fields["port"]]))
            clients[0].start()

    monkeypatch.setattr(entry, "report", reported)
    assert entry.main(["--devices=2", "--households=1", "--providers", providers]) == EXIT_CLEAN
    clients[0].join(5)
    assert statuses == [b"HTTP/1.1 404"]
    seen = events()
    assert [line["event"] for line in seen] == ["ready", "stopped"]
    ready = seen[0]
    assert ready["authority"] == f"127.0.0.1:{ready['port']}" and ready["port"] > 0
    assert ready["ca"] == f"{roots[0]}/ca.crt" and ready["credentials"] == str(roots[0])
    assert (ready["robots"], ready["providers"]) == ("h1d1 h1d2", providers)
    lock = json.loads(Path("contracts/schema/lock.json").read_text())
    assert ready["contract"] == "v1.0" and ready["schema"] in json.dumps(lock)
    assert not roots[0].exists(), "the private root was kept"
    assert armed == [entry.HARD_EXIT_S]


@pytest.mark.parametrize(
    "args",
    [
        ["--port", "x"],
        ["--port", "-1"],
        ["--providers", "azure"],
        ["--providers", "addon.v1.missing:doubles"],
        ["--providers", "addon.v1.providers:missing"],
        ["--providers", "addon.v1.providers:ANSWER"],
        ["--host", "0.0.0.0"],
        ["secret"],
    ],
)
def test_wrong_options_start_nothing(
    args: list[str], started: tuple[list[Path], int, list[float]], events: Events
) -> None:
    assert entry.main(args) == entry.main(["--households", "17"]) == EXIT_CONFIG
    assert events() == [{"event": "options_rejected"}] * 2
    assert started[0] == []


def test_a_failure_deletes_the_root_and_quotes_nothing(
    started: tuple[list[Path], int, list[float]], events: Events, monkeypatch: pytest.MonkeyPatch
) -> None:
    def broken(root: Path) -> ssl.SSLContext:
        raise OSError(str(root))

    monkeypatch.setattr(entry, "server_tls", broken)
    assert entry.main([]) == EXIT_FAILED
    assert events() == [{"event": "failed", "error": "OSError"}]
    assert not started[0][0].exists()


def test_nobody_else_can_read_the_key(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    def openssl(command: list[str], *, cwd: Path, **_: object) -> None:
        for option in ("-keyout", "-out"):
            file = cwd / command[command.index(option) + 1]
            file.touch()
            file.chmod(0o644)

    monkeypatch.setattr(entry, "run_process", openssl)
    entry.certify(tmp_path)
    assert (tmp_path / "server.key").stat().st_mode & 0o777 == 0o600
    assert (tmp_path / "ca.crt").exists()
