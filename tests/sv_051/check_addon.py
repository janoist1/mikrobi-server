"""The add-on as a real process, out of the unpacked folder: start, talk, stop, restart.

It runs in the interoperability stage, because only its pytest may start a process. The process
sees the modules of the folder and no others of this repository, as in the image. If this runs as
root, the process gives root up as in the add-on, so all that it needs is in `place`.
"""

import asyncio
import json
import os
import signal
import sqlite3
import ssl
import subprocess
import sys
import tarfile
from collections.abc import Iterator
from concurrent.futures import ThreadPoolExecutor
from io import BytesIO
from pathlib import Path
from tempfile import TemporaryDirectory

import pytest
from aiohttp import ClientSession

from addon.supervisor import bundle
from addon.supervisor.status import USER
from addon.v1.providers import ANSWER, QUESTION
from tests.integration.interop.firmware import ROOT, environment
from tests.integration.v1.robot import Robot
from tests.pr_030.private import BEARER, free_port, put, until, write
from tests.sv_051.test_prepare import OPTIONS

PARENT = "0123456789abcdef0123456789abcdef"
LAUNCHER = """
import sys
from pathlib import Path
from addon.supervisor.__main__ import Place, main
data, config, port = sys.argv[1:]
here = "127.0.0.1"
sys.exit(main(Place(Path(data), Path(config), here, int(port), here, loopback=True)))
"""


@pytest.fixture
def place() -> Iterator[Path]:
    """Any user may pass through it. The folders of pytest belong to root alone under root."""
    with TemporaryDirectory(dir="/tmp") as made:
        Path(made).chmod(0o711)
        yield Path(made)


@pytest.fixture
def folder(place: Path) -> Path:
    output, target = BytesIO(), place / "bundle"
    bundle.write(ROOT, output, speech=False)
    output.seek(0)
    with tarfile.open(fileobj=output) as archive:
        archive.extractall(target, filter="data")
    return target


@pytest.fixture
def identity(tmp_path: Path) -> tuple[Path, Path]:
    command = "openssl req -x509 -newkey rsa:2048 -nodes -days 1 -subj /CN=robot -keyout server.key"
    command += " -out server.crt -addext subjectAltName=DNS:localhost,IP:127.0.0.1"
    subprocess.run(command.split(), cwd=tmp_path, capture_output=True, check=True)
    return tmp_path / "server.crt", tmp_path / "server.key"


async def visit(port: int, status: int, ca: Path) -> None:
    async with ClientSession() as client:
        for path in ("livez", "readyz"):
            async with client.get(f"http://127.0.0.1:{status}/{path}") as reply:
                assert reply.status == 200
        for user, allowed in ((PARENT, 200), ("somebody-else", 403)):
            headers = {USER: user}
            async with client.get(f"http://127.0.0.1:{status}/conversations", headers=headers) as r:
                assert r.status == allowed
    robot = Robot(f"localhost:{port}", BEARER, ssl.create_default_context(cafile=ca))
    robot.device.offer |= {"board": "t25s"}
    async with asyncio.timeout(20):
        assert await robot.dial() == 101
        robot.hello()
        await until(lambda: robot.device.state == "open")
        robot.listen("manual")
        for _ in range(30):
            assert robot.speak(voiced=True)
            await asyncio.sleep(0.02)
        robot.stop()
        await until(lambda: robot.flow[-1] == "turn_end", robot)
    robot.cut()


def exchanges(database: Path) -> int:
    with sqlite3.connect(database) as found:
        tables = [name for (name,) in found.execute("select name from sqlite_master")]
        assert tables
    return database.read_bytes().count(QUESTION.encode())


def test_start_talk_stop_and_restart(
    folder: Path, identity: tuple[Path, Path], place: Path
) -> None:
    port, status = free_port(), free_port()
    config = write(place / "config", identity, port=port)
    (data := place / "data").mkdir()
    put(data / "options.json", json.dumps(OPTIONS | {"page_users": PARENT}).encode())
    command = [sys.executable, "-s", "-c", LAUNCHER, str(data), str(config), str(status)]
    said = []
    for _ in range(2):
        with subprocess.Popen(
            command,
            cwd=folder,
            env=environment(),
            stdin=subprocess.DEVNULL,
            stdout=subprocess.PIPE,
            text=True,
        ) as server:
            try:
                assert server.stdout is not None
                first = server.stdout.readline()
                assert first == '{"event": "ready"}\n'
                with ThreadPoolExecutor(1) as pool:
                    pool.submit(asyncio.run, visit(port, status, identity[0])).result()
                server.send_signal(signal.SIGTERM)
                rest, _ = server.communicate(timeout=15)
            finally:
                server.kill()  # Leaving the outer block waits for its end and closes the pipe.
        assert server.returncode == 0, rest
        events = [json.loads(line)["event"] for line in rest.splitlines()]
        assert events[0] == "robot_connected" and events[-1] == "stopped"
        assert not any(text in rest for text in (QUESTION, ANSWER, BEARER))
        said.append(exchanges(data / "mikrobi/memory-doubles/mikrobi.sqlite3"))
    assert 1 <= said[0] < said[1], "the restart forgot what was said"


def test_a_wrong_folder_is_told(folder: Path, tmp_path: Path) -> None:
    (data := tmp_path / "data").mkdir()
    put(data / "options.json", json.dumps(OPTIONS).encode())
    (config := tmp_path / "config").mkdir()
    done = subprocess.run(
        [sys.executable, "-s", "-c", LAUNCHER, str(data), str(config), "0"],
        cwd=folder,
        env=environment() | {"PYTHONIOENCODING": "utf-8"},
        capture_output=True,
        text=True,
        timeout=30,
    )
    assert done.returncode == 2 and done.stderr == ""
    assert done.stdout.startswith(
        "Not started. Missing in the add-on's configuration folder: server.toml"
    )
    assert os.listdir(data) == ["options.json"]
