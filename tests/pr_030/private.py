"""A private folder with invented values. Nothing in it belongs to a real robot or network."""

import asyncio
import socket
from collections.abc import Callable
from pathlib import Path

from tests.integration.v1.robot import Robot

TICK_S = 0.02
BEARER = "invented-token-of-no-robot"
ENTRIES: dict[str, object] = {
    "host": "localhost",
    "address": "127.0.0.1",
    "port": 18_443,
    "time_source": "time.invalid",
    "anchor": "ca.crt",
    "bearer": BEARER,
}


def write(folder: Path, files: tuple[Path, Path], **changes: object) -> Path:
    """`files` are a certificate that is its own authority, and its key. None drops an entry."""
    certificate, key = files
    folder.mkdir(mode=0o700)
    settle(folder, **changes)
    for name, source in (("ca.crt", certificate), ("server.crt", certificate), ("server.key", key)):
        put(folder / name, source.read_bytes())
    return folder


def settle(folder: Path, **changes: object) -> None:
    entries = {name: value for name, value in (ENTRIES | changes).items() if value is not None}
    lines = [
        f"{name} = {value}" if isinstance(value, int) else f'{name} = "{value}"'
        for name, value in entries.items()
    ]
    put(folder / "server.toml", "\n".join(lines).encode())


def put(path: Path, data: bytes) -> None:
    path.write_bytes(data)
    path.chmod(0o600)


def free_port() -> int:
    with socket.create_server(("127.0.0.1", 0)) as probe:
        return int(probe.getsockname()[1])


async def until(done: Callable[[], bool], robot: Robot | None = None) -> None:
    """Real time passes, and the robot plays what it got."""
    tick = 0
    while not done():
        await asyncio.sleep(TICK_S)
        tick += 1
        if robot is not None:
            robot.render(report=tick % 10 == 0)
