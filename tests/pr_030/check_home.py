"""The command of the owner with its real processes, openssl and git. The robot is the Python one.

It runs in the interoperability stage, because only its pytest may start a process.
"""

import asyncio
import json
import signal
import socket
import ssl
import subprocess
import sys
import time
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path

import pytest

from addon.v1.providers import ANSWER, QUESTION
from tests.integration.interop.firmware import ROOT, environment
from tests.integration.v1.robot import Robot
from tests.pr_030.private import BEARER, free_port, put, settle, until, write
from tools.talk.folder import FILES, FolderError, load, require_unpublished

HOST = "robot-server.test"
# The real command, but both processes may use loopback.
LAUNCHER = """
import sys
from tools.talk import folder, home, talk
SERVER = "import sys; from tools.talk import home_server as s; "
SERVER += "sys.exit(s.main(sys.argv[1:], loopback=True))"
load, start = folder.load, talk.start
async def started(command, env):
    assert command[1:3] == ["-m", "tools.talk.home_server"]
    return await start([command[0], "-c", SERVER, *command[3:]], env)
folder.load, talk.start = lambda path: load(path, loopback=True), started
sys.exit(home.main(sys.argv[1:]))
"""


def openssl(folder: Path, command: str) -> None:
    subprocess.run(["openssl", *command.split()], cwd=folder, capture_output=True, check=True)


def issue(folder: Path) -> tuple[Path, Path, Path]:
    """An invented authority, and the certificate and key that it issued for HOST."""
    folder.mkdir()
    new = "-newkey rsa:2048 -nodes -subj /CN="
    openssl(folder, f"req -x509 {new}authority -days 1 -keyout ca.key -out ca.crt")
    openssl(folder, f"req {new}server -keyout server.key -out server.csr")
    (folder / "names").write_text(f"subjectAltName=DNS:{HOST},IP:127.0.0.1\n")
    signed = "-CA ca.crt -CAkey ca.key -CAcreateserial -extfile names -out server.crt"
    openssl(folder, f"x509 -req -in server.csr -days 1 {signed}")
    return folder / "ca.crt", folder / "server.crt", folder / "server.key"


def closed(port: int) -> bool:
    try:
        socket.create_connection(("127.0.0.1", port), 1).close()
    except ConnectionRefusedError:
        return True
    except ConnectionResetError:  # It is just going down.
        return False
    return False


@pytest.fixture
def private(tmp_path: Path) -> Path:
    ca, certificate, key = issue(tmp_path / "issued")
    folder = write(tmp_path / "private", (certificate, key), host=HOST, port=free_port())
    put(folder / "ca.crt", ca.read_bytes())
    return folder


async def visit(port: int, ca: Path) -> None:
    """A whole greeting."""
    robot = Robot(f"{HOST}:{port}", BEARER, ssl.create_default_context(cafile=ca))
    robot.device.offer |= {"board": "t25s"}
    assert await robot.dial() == 101
    robot.hello()
    async with asyncio.timeout(20):
        await until(lambda: robot.device.state == "open")
        robot.wake()
        await until(lambda: robot.flow[-1] == "turn_end", robot)
    robot.cut()


@pytest.mark.parametrize("number", [signal.SIGINT, signal.SIGTERM, signal.SIGTSTP, signal.SIGKILL])
def test_the_command_from_its_start_to_its_end(private: Path, number: int) -> None:
    port = load(private, loopback=True).port
    launcher = subprocess.Popen(
        [sys.executable, "-c", LAUNCHER, str(private), "--providers", "doubles"],
        cwd=ROOT,
        env=environment(),
        stdout=subprocess.PIPE,
        text=True,
        start_new_session=True,
    )
    try:
        assert launcher.stdout is not None
        assert "is ready" in launcher.stdout.readline()
        # In a thread, because `run` drops the current loop of its thread, which is the one of pytest.
        with ThreadPoolExecutor(1) as pool:
            pool.submit(asyncio.run, visit(port, private / "ca.crt")).result()
        assert "has connected" in launcher.stdout.readline()
        launcher.send_signal(number)
        said, _ = launcher.communicate(timeout=30)
    finally:
        launcher.kill()
    until = time.monotonic() + 20
    while not closed(port) and time.monotonic() < until:
        time.sleep(0.1)
    assert closed(port), "the server outlived its launcher"
    (log,) = private.glob("events-*.jsonl")
    text = log.read_text()
    assert log.stat().st_mode & 0o777 == 0o600
    for part in (QUESTION, ANSWER, BEARER, HOST, "127.0.0.1", str(port)):
        assert part not in text, part
    names = [json.loads(line)["event"] for line in text.splitlines()]
    assert names[:3] == ["ready", "robot_connected", "turn_started"]
    if number != signal.SIGKILL:
        assert launcher.returncode == 0 and names[-1] == "stopped"
        assert "You stopped it." in said and "turns: 1, greetings among them: 1" in said
        assert "0 EUR (local doubles)" in said and str(private) not in said


def test_a_folder_in_a_work_tree(private: Path, tmp_path: Path) -> None:
    require_unpublished(private)
    git = ["git", "-C", str(tmp_path), "-c", "core.excludesFile=/dev/null"]
    subprocess.run([*git, "init", "-q"], env=environment(), check=True)
    ignored = tmp_path / ".gitignore"
    for rules in ("", "private/server.toml\nprivate/*.crt\nprivate/*.key\n"):
        ignored.write_text(rules)
        with pytest.raises(FolderError, match="in a git repository"):
            require_unpublished(private)
    ignored.write_text("private/\n")
    require_unpublished(private)
    subprocess.run([*git, "add", "-f", f"private/{FILES[0]}"], env=environment(), check=True)
    with pytest.raises(FolderError, match="in a git repository"):
        require_unpublished(private)


def test_a_certificate_of_another_authority(private: Path, tmp_path: Path) -> None:
    load(private, loopback=True)
    _, certificate, key = issue(tmp_path / "other")
    put(private / "server.crt", certificate.read_bytes())
    put(private / "server.key", key.read_bytes())
    with pytest.raises(FolderError, match="would not accept"):
        load(private, loopback=True)


def test_a_key_that_needs_a_password_fails_without_asking(private: Path) -> None:
    locked = "rsa -in server.key -aes256 -passout pass:invented -out locked.key"
    openssl(private, locked)
    put(private / "server.key", (private / "locked.key").read_bytes())
    with pytest.raises(FolderError, match="cannot be used together"):
        load(private, loopback=True)


def test_a_binary_anchor(private: Path) -> None:
    """The firmware build takes both forms."""
    openssl(private, "x509 -in ca.crt -outform DER -out ca.der")
    put(private / "ca.crt", (private / "ca.der").read_bytes())
    settle(private, host=HOST)
    load(private, loopback=True)
