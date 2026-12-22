"""The stage fails when it should: no firmware, another contract, a crash, an early end."""

import asyncio
import json
import shutil
import socket
from pathlib import Path

import pytest

from tests.integration.interop import firmware
from tests.integration.interop.firmware import LOCK, PROGRAMS, RECEIPT, Build, Mismatch
from tests.integration.interop.relay import Call
from tests.integration.interop.rig import Broken, serving, talk
from tests.integration.v1.robot import BINARY, TEXT
from tests.pr_005.model import Message
from tools.gates.network import NetworkBlocked


def changed_lock(folder: Path, section: str, **values: str) -> Path:
    lock = json.loads(LOCK.read_text())
    lock[section] |= values
    path = folder / "lock.json"
    path.write_text(json.dumps(lock))
    return path


@pytest.mark.parametrize(
    ("section", "values", "reason"),
    [
        ("contract", {"schema": "0" * 64}, "server implements another contract"),
        ("contract", {"vectors": "0" * 64}, "server implements another contract"),
        ("contract", {"revision": "v1.1"}, "another contract revision"),
        ("firmware", {"revision": "0" * 40}, "has no commit"),
        ("firmware", {"revision": "main"}, "full firmware revision"),
    ],
)
def test_wrong_lock(tmp_path: Path, section: str, values: dict[str, str], reason: str) -> None:
    with pytest.raises(Mismatch, match=reason):
        firmware.prepare(changed_lock(tmp_path, section, **values))


def test_missing_checkout(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setenv(firmware.VARIABLE, str(tmp_path))
    with pytest.raises(Mismatch, match="no firmware checkout"):
        firmware.prepare()


def test_firmware_of_another_contract(sim: Build, tmp_path: Path) -> None:
    """A pin to a revision whose own copy of the contract differs."""
    lock = json.loads(LOCK.read_text())
    source, contract = sim.tree / "tests/harness/contract", tmp_path / "tests/harness/contract"
    shutil.copytree(source, contract)
    firmware.check_contract(lock, tmp_path)
    vector = contract / "v1/vectors/fencing.json"
    vector.write_bytes(vector.read_bytes() + b"\n")
    with pytest.raises(Mismatch, match=r"fencing\.json differs"):
        firmware.check_contract(lock, tmp_path)
    vector.unlink()
    with pytest.raises(Mismatch, match="different vector files"):
        firmware.check_contract(lock, tmp_path)
    theirs = json.loads((contract / "lock.json").read_text())
    theirs["schema"]["digest"] = "0" * 64
    (contract / "lock.json").write_text(json.dumps(theirs))
    with pytest.raises(Mismatch, match="firmware implements another contract"):
        firmware.check_contract(lock, tmp_path)


def test_replaced_program(tmp_path: Path) -> None:
    built = tmp_path / "build" / firmware.PRESET
    for name in PROGRAMS:
        (built / name).parent.mkdir(parents=True, exist_ok=True)
        (built / name).write_text(name)
    (tmp_path / RECEIPT).write_text(json.dumps(firmware.digests(built)))
    assert firmware.built_tree(tmp_path, tmp_path) == built
    (built / PROGRAMS[0]).write_text("another")
    with pytest.raises(Mismatch, match="not the ones that were built"):
        firmware.built_tree(tmp_path, tmp_path)


def fake(folder: Path, body: str) -> Path:
    path = folder / "robot"
    path.write_text(f"#!/bin/sh\n{body}\n")
    path.chmod(0o755)
    return path


@pytest.mark.asyncio
async def test_a_robot_that_crashes_or_reports_nothing(tmp_path: Path) -> None:
    async with serving() as server:
        for body, reason in (
            ("kill -SEGV $$", "ended with -11"),
            ("echo 'runtime error'; exit 1", "runtime error"),
            ("exit 0", "no final report"),
            ('echo \'{"type":"report","exit_code":4}\'', "no final report"),
            ("echo 'no json'", "printed: no json"),
        ):
            with pytest.raises(Broken, match=reason):
                await talk(fake(tmp_path, body), server, ["quit"])


@pytest.mark.asyncio
async def test_a_server_that_ends_early(sim: Build) -> None:
    with pytest.raises(Broken, match="while a robot was talking"):
        async with serving() as server:
            asyncio.get_running_loop().call_later(1, server.process.kill)
            await talk(sim.sim, server, ["wait online", "sleep 5000", "quit"])
    with pytest.raises(Broken, match="ended early"):
        async with serving() as server:
            server.process.kill()
            await server.process.wait()
    with pytest.raises(Broken, match="did not start"):
        async with serving("tests.integration.interop.scripted:nothing"):
            pass


ACK: Message = {"type": "hello_ack", "v": 1, "sid": "s", "minor": 0, "up": 20, "down": 20}
ACK |= {"max_payload": 512, "caps": ["half_duplex", "cancel", "playout"]}
ACK |= {"resume_state": "fresh", "utc_ms": 1}
OPEN = {"type": "listen_open", "turn": 1, "stream": 1, "origin": "button", "mode": "auto"}
OPEN |= {"pre_samples": 0}
CLOSE = {"type": "listen_close", "turn": 1, "stream": 1, "reason": "endpoint"}
STOP = {"type": "cancel", "turn": 1, "reason": "button"}
STOPPED = {"type": "cancelled", "turn": 1}


def packet(seq: int, sample: int, stream: int = 1) -> bytes:
    head = b"\1\0\0\0" + b"".join(value.to_bytes(4) for value in (stream, seq, sample))
    return head + bytes([0x48]) + bytes(8)


UPLOAD = (packet(0, 0), packet(1, 320))  # Two packets of the robot.


@pytest.mark.parametrize(
    ("sent", "reason"),
    [
        (["D", packet(0, 0), packet(1, 321)], "gap"),
        (["D", packet(0, 0), packet(0, 0)], "gap"),
        (["D", packet(0, 0, 3)], "without its stream"),
        (["D", STOP, packet(0, 0)], "stale media"),
        (["D", STOP, STOP], "stale cancel"),
        (["D", STOP, OPEN], "stale listen_open"),
        (["S", STOPPED, STOPPED], "cancelled twice|no cancel due"),
        (["S", STOPPED, {"type": "turn_end", "turn": 1, "outcome": "ok", "next": "idle"}], "stale"),
        (["D", OPEN | {"turn": 2}], "reused stream"),
        (["D", OPEN | {"sid": "t"}], "ENV-4"),
        (["D", packet(0, 0), packet(1, 320)], None),
        (["S", UPLOAD, CLOSE | {"packets": 1, "samples": 320}], None),
        (["S", UPLOAD, CLOSE | {"packets": 3, "samples": 960}], "CLO-2"),
        (["S", UPLOAD, CLOSE | {"packets": 1, "samples": 321}], "CLO-2"),
        (["D", b"\1\0\0\1" + packet(0, 0)[4:]], "MED-1"),
    ],
)
def test_the_observer_sees_a_violation(sent: list[object], reason: str | None) -> None:
    call, sender = Call(), str(sent[0])

    def tell(who: str, m: object) -> None:
        if isinstance(m, bytes):
            call.read(who, BINARY, m)
        elif isinstance(m, dict):
            call.read(who, TEXT, json.dumps({"v": 1, "sid": "s"} | m).encode())

    tell("S", ACK)
    tell("D", OPEN)
    if UPLOAD in sent:
        for upload in UPLOAD:
            tell("D", upload)
        sent = [sender, sent[-1]]
    else:
        call.changed = True  # The rules of one direction have to be enough.
    for m in sent[1:-1]:
        tell(sender, m)
    if reason is None:
        tell(sender, sent[-1])
        return
    with pytest.raises(Exception, match=reason):
        tell(sender, sent[-1])


def test_this_stage_stays_on_loopback() -> None:
    with socket.socket() as probe, pytest.raises(NetworkBlocked):
        probe.connect(("192.0.2.1", 9))
