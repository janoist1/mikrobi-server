"""Run the real server and the real robot as two processes and read what they report.

    async with serving() as server:
        run = await talk(sim, server, ("greet", "wait idle", "quit"))
        run.check(turns_completed=1)

`talk` takes a Relay (relay.py) in place of the server. PR-023 uses these two functions with its
own provider set and scenario. Whatever is not an orderly end of a process raises Broken: a
crash, a server that ends early, a missing report, a session that failed inside the server.
"""

import asyncio
import json
import sys
from asyncio.subprocess import DEVNULL, PIPE, STDOUT, Process
from collections.abc import AsyncIterator, Sequence
from contextlib import asynccontextmanager
from dataclasses import dataclass, field
from pathlib import Path
from tempfile import TemporaryDirectory
from typing import Any, Protocol

from tests.integration.interop.firmware import LOCK, ROOT, environment
from tests.integration.interop.scripted import write_clip

DOUBLES = "tests.integration.interop.scripted:doubles"
READY_S = 30
STOP_S = 10
TALK_S = 40
ENDED, DENIED, TIMED_OUT = 0, 4, 5  # Exit codes of the robot that come with a report.
SANITIZERS = {"ASAN_OPTIONS": "abort_on_error=0", "UBSAN_OPTIONS": "print_stacktrace=1"}


class Broken(Exception):
    """A process did not do its part, so the run proves nothing."""


class Door(Protocol):
    """Where a robot connects."""

    @property
    def authority(self) -> str: ...
    @property
    def server(self) -> "Server": ...


@dataclass
class Server:
    facts: dict[str, Any]
    process: Process
    events: list[dict[str, Any]] = field(default_factory=list)

    @property
    def server(self) -> "Server":
        return self

    @property
    def authority(self) -> str:
        return str(self.facts["authority"])

    @property
    def port(self) -> int:
        return int(self.facts["port"])

    @property
    def root(self) -> Path:
        """Its private directory with the certificate, the key and the robots' secrets."""
        return Path(self.facts["credentials"])

    @property
    def robots(self) -> list[str]:
        return str(self.facts["robots"]).split()


@dataclass(frozen=True)
class Run:
    code: int
    report: dict[str, Any]
    events: list[dict[str, Any]]

    @property
    def names(self) -> list[str]:
        return [event["name"] for event in self.events]

    def at(self, name: str) -> int:
        """Microseconds on the robot's clock."""
        return next(int(event["at_us"]) for event in self.events if event["name"] == name)

    def check(self, **expected: int) -> None:
        """The run ended, nothing was broken or without effect, and these counts are exact."""
        wanted = {"exit_code": 0, "turns_broken": 0, "steps_ignored": 0} | expected
        found = {name: self.report[name] for name in wanted}
        wrong = {name: value for name, value in found.items() if value != wanted[name]}
        assert not wrong, (wrong, self.names)


def _line(raw: bytes, who: str) -> dict[str, Any]:
    try:
        value = json.loads(raw)
    except ValueError:
        # What a sanitizer or an interpreter says is the reason, and nothing here is private.
        raise Broken(f"the {who} printed: {raw.decode(errors='replace').strip()}") from None
    if not isinstance(value, dict):
        raise Broken(f"the {who} printed no object")
    return value


async def _events(server: Server) -> None:
    assert server.process.stdout is not None
    async for raw in server.process.stdout:
        server.events.append(_line(raw, "server"))


async def _stop(process: Process) -> None:
    if process.returncode is None:
        process.kill()
        await process.wait()


@asynccontextmanager
async def serving(providers: str = DOUBLES, households: int = 4) -> AsyncIterator[Server]:
    """`python -m addon.v1` with its own ready line. It has to end in order, without a failure."""
    process = await asyncio.create_subprocess_exec(
        *(sys.executable, "-m", "addon.v1", "--providers", providers),
        *("--households", str(households)),
        cwd=ROOT,
        env=environment(),
        stdin=PIPE,
        stdout=PIPE,
        stderr=STDOUT,
    )
    assert process.stdin is not None and process.stdout is not None
    try:
        async with asyncio.timeout(READY_S):
            facts = _line(await process.stdout.readline() or b"nothing", "server")
        if facts.get("event") != "ready":
            raise Broken(f"the server did not start: {facts}")
        pinned = json.loads(LOCK.read_text())["contract"]
        named = {"revision": "contract", "schema": "schema", "vectors": "vectors"}
        if {name: facts[key] for name, key in named.items()} != pinned:
            raise Broken("the running server names another contract")
        server = Server(facts, process)
        reader = asyncio.create_task(_events(server))
        try:
            yield server
            if process.returncode is not None:
                raise Broken(f"the server ended early with {process.returncode}")
            process.stdin.close()
            async with asyncio.timeout(STOP_S):
                await reader
                code = await process.wait()
            if code or server.events != [{"event": "stopped", "failures": 0}]:
                raise Broken(f"the server ended with {code}: {server.events}")
        finally:
            reader.cancel()
    finally:
        await _stop(process)


def _command(
    sim: Path, door: Door, robot: int, secret: Path | None, clips: Sequence[int], root: Path
) -> list[str]:
    server = door.server
    command = [str(sim), "--server", door.authority, "--ca", str(server.facts["ca"])]
    command += ["--credential-file", str(secret or server.root / server.robots[robot])]
    command += ["--scenario", str(root / "scenario.txt"), "--seed", str(robot + 1), "--events"]
    for clip in clips:
        command += ["--clip", f"c{clip}={write_clip(root / f'{clip}.wav', clip)}"]
    return command


async def talk(
    sim: Path,
    door: Door,
    steps: Sequence[str],
    *flags: str,
    robot: int = 0,
    secret: Path | None = None,
    clips: Sequence[int] = (3, 31),
) -> Run:
    """One robot from its start to its report. The clip of corpus fixture 3 is `c3`."""
    with TemporaryDirectory(prefix="interop-") as name:
        root = Path(name)
        (root / "scenario.txt").write_text("\n".join(steps) + "\n")
        command = _command(sim, door, robot, secret, clips, root)
        command += ["--time-limit-ms", str((TALK_S - 10) * 1000), *flags]
        process = await asyncio.create_subprocess_exec(
            *command,
            env=environment() | SANITIZERS,
            stdin=DEVNULL,
            stdout=PIPE,
            stderr=STDOUT,
        )
        output = asyncio.create_task(process.communicate())
        ended = asyncio.create_task(door.server.process.wait())
        try:
            await asyncio.wait({output, ended}, timeout=TALK_S, return_when="FIRST_COMPLETED")
            if ended.done():
                raise Broken("the server ended while a robot was talking")
            if not output.done():
                raise Broken("the robot did not end")
            lines, _ = await output
        finally:
            await _stop(process)
            for task in (output, ended):
                task.cancel()
            await asyncio.wait({output, ended})
    code = process.returncode
    if code not in (ENDED, DENIED, TIMED_OUT):
        text = lines.decode(errors="replace")
        raise Broken(f"the robot ended with {code}:\n{text[-3000:]}")
    said = [_line(raw, "robot") for raw in lines.splitlines()]
    reports = [line for line in said if line["type"] == "report"]
    if len(reports) != 1 or said[-1] is not reports[0] or reports[0]["exit_code"] != code:
        raise Broken("the robot gave no final report")
    return Run(code, reports[0], [line for line in said if line["type"] == "event"])
