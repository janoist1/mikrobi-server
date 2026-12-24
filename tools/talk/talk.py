"""The owner's try-out: a conversation with the sim robot in a window. Start it with talk.sh.

    tools/talk/talk.sh                live: real providers, microphone, after a typed yes
    tools/talk/talk.sh --rehearse     the same processes and window with doubles, no microphone
    tools/talk/talk.sh --check        only looks whether everything is there

It builds the pinned SDL and the robot of the pinned firmware revision into build/talk, starts
`python -m addon.v1` and the robot, and ends both. live.py owns the settings and the limits.

- The provider settings go from the environment of this process to that of the server, and
  nowhere else: no file, no command line, no output, not to the robot and not to a build.
- Both processes are leaders of their own group, so Ctrl-C reaches only this one, and what is
  left of a group is killed. The server has its private files below a directory of this process,
  so they are deleted even if the server was killed.
- Both end when their stdin closes, so also if this process is killed. The robot has no such rule
  of its own, and it would go on with an open microphone. A shell beside it has it instead.
"""

import asyncio
import json
import os
import shutil
import signal
import subprocess
import sys
import tarfile
from asyncio.subprocess import DEVNULL, PIPE, Process
from collections.abc import Callable, Iterator, Mapping, Sequence
from contextlib import contextmanager, suppress
from dataclasses import dataclass, field
from hashlib import sha256
from pathlib import Path
from tempfile import TemporaryDirectory
from typing import Any
from urllib.request import urlopen

from tests.integration.interop.firmware import (
    LOCK,
    ROOT,
    VARIABLE,
    Mismatch,
    check_contract,
    environment,
    find_checkout,
    git,
    materialize,
)
from tests.integration.interop.scripted import write_clip
from tools.talk import live
from tools.talk.outcome import LENGTH_S, Session, limits, summary

# The digest is the one of the entry `sdl3` in the provenance ledger of the firmware.
SDL = "SDL3-3.4.22"
SDL_URL = f"https://github.com/libsdl-org/SDL/releases/download/release-3.4.22/{SDL}.tar.gz"
SDL_SHA256 = "60311d7eb782ba4db8dcf29c01c25e04071973a464a31dd96016dcdbe3ec9427"
WORK = ROOT / "build/talk"
JOBS = "4"

SETTINGS = (*live.SPEECH, *live.GATEWAY, live.LOOPBACK_HTTP, live.UNMETERED)
# Only --rehearse passes them on, and only as "dummy", for a run without a screen. Others, such as
# "disk", would save the audio.
SDL_DRIVERS = ("SDL_VIDEO_DRIVER", "SDL_AUDIO_DRIVER")
READY_S = 30
STOP_S = 15  # Longer than the hard exit of the server.
LAST_S = 60  # For the turn that runs when a limit is reached.
# Runs the robot and asks it to end once stdin closes. After five seconds it is killed, because
# one that hangs in a device cannot hear the request, and this process may be gone. The descriptor
# is copied, because a shell gives its background jobs an empty stdin.
TIED = """exec 3<&0
"$@" 3<&- & robot=$!
{
    cat <&3; kill "$robot"
    for _ in 1 2 3 4 5; do kill -0 "$robot" || exit; sleep 1; done
    kill -9 "$robot"
} >/dev/null 2>&1 & exec 3<&-
wait "$robot"
"""

# A question, the automatic follow-up, a cancel and a retry.
REHEARSAL = (
    *("wait online", "greet", "wait playing", "wait listening", "say c3", "wait playing"),
    *("wait listening", "say c31", "wait playing", "sleep 300", "cancel", "wait idle"),
    *("talk c3", "wait playing", "wait listening", "quit"),
)
CLIPS = (3, 31)

KEYS = """Keys in the window of the robot:
  space  start a conversation, end the question, or interrupt the reply
  g  greeting    w  wake    c  cancel    q  quit
Ctrl-C in this terminal stops everything too."""


class Stop(Exception):
    """The reason, for the user."""


@dataclass(frozen=True)
class Plan:
    sim: Path
    providers: str
    devices: tuple[str, ...]
    steps: tuple[str, ...] = ()
    secrets: dict[str, str] = field(default_factory=dict, repr=False)
    drivers: dict[str, str] = field(default_factory=dict)
    length_s: float = LENGTH_S


# What has to be there


def missing(mode: str) -> list[str]:
    """One sentence for each thing that is not there."""
    found = [
        f"This program is missing: {name}."
        for name in ("git", "clang", "clang++", "openssl")
        if shutil.which(name) is None
    ]
    try:
        checkout = find_checkout()
        revision = json.loads(LOCK.read_text())["firmware"]["revision"]
        if not (checkout / ".venv/bin/ninja").exists():
            found.append("The firmware repository has no .venv. Run there: uv sync --locked")
        try:
            git(checkout, "cat-file", "-e", f"{revision}^{{commit}}")
        except Mismatch:
            found.append(
                f"The firmware repository lacks commit {revision[:12]}. Run there: git fetch"
            )
    except Mismatch:
        found.append(
            "The firmware is missing. Clone mikrobi-firmware beside the server repository, "
            f"or set {VARIABLE} to its place."
        )
    if mode != "--rehearse":
        found += unset()
    return found


def unset() -> list[str]:
    """The same for the provider settings."""
    try:
        live.settings(os.environ)
    except live.SettingsError as error:
        found = [f"Missing environment variables: {error.missing}"] if error.missing else []
        if error.unusable:
            found.append(f"One of these has a value that cannot be used: {error.unusable}")
        return found
    return []


# The build


def run(step: str, *command: str, log: Path) -> None:
    with log.open("ab") as output:
        done = subprocess.run(
            command,
            env=environment() | {"CC": "clang", "CXX": "clang++"},
            stdin=subprocess.DEVNULL,
            stdout=output,
            stderr=subprocess.STDOUT,
        )
    if done.returncode:
        raise Stop(f"This step failed: {step}. See {log.relative_to(ROOT)}")


def fetch(url: str, digest: str, work: Path) -> Path:
    """The unpacked source. Nothing is unpacked before the digest fits."""
    archive = work / "source.tar.gz"
    try:
        with urlopen(url, timeout=60) as source, archive.open("wb") as target:
            shutil.copyfileobj(source, target)
    except OSError as error:
        raise Stop(f"SDL could not be downloaded ({type(error).__name__}). Try again.") from None
    if sha256(archive.read_bytes()).hexdigest() != digest:
        raise Stop("The checksum of the downloaded SDL is wrong, so it is not used.")
    with tarfile.open(archive) as packed:
        packed.extractall(work, filter="data")
    (unpacked,) = (path for path in work.iterdir() if path.is_dir())
    return unpacked


def build_sdl(cmake: Path, ninja: Path, url: str = SDL_URL, digest: str = SDL_SHA256) -> Path:
    """Once. The directory gets its name only when it is complete."""
    prefix = WORK / f"sdl-{digest[:16]}"
    if prefix.is_dir():
        return prefix
    print("Downloading and building SDL. Only the first time, a few minutes ...", flush=True)
    log = WORK / "build.log"
    with TemporaryDirectory(prefix="sdl-", dir=WORK) as name:
        work, made = Path(name), Path(name) / "made"
        source = fetch(url, digest, work)
        run(
            "configure SDL",
            *(str(cmake), "-S", str(source), "-B", str(work / "objects"), "-G", "Ninja"),
            *(f"-DCMAKE_MAKE_PROGRAM={ninja}", "-DCMAKE_BUILD_TYPE=Release"),
            *("-DSDL_SHARED=ON", "-DSDL_STATIC=OFF", "-DSDL_TEST_LIBRARY=OFF"),
            f"-DCMAKE_INSTALL_PREFIX={made}",
            log=log,
        )
        objects = str(work / "objects")
        run("build SDL", str(cmake), "--build", objects, "--parallel", JOBS, log=log)
        run("install SDL", str(cmake), "--install", objects, log=log)
        made.rename(prefix)
    return prefix


def build() -> Path:
    """The interactive robot of the pinned revision."""
    WORK.mkdir(parents=True, exist_ok=True)
    log = WORK / "build.log"
    log.unlink(missing_ok=True)
    lock = json.loads(LOCK.read_text())
    revision = lock["firmware"]["revision"]
    checkout, tree = find_checkout(), WORK / "firmware" / revision
    try:
        materialize(checkout, revision, tree)
        check_contract(lock, tree)
    except Mismatch as error:
        raise Stop(f"The firmware does not fit this server ({error}).") from None
    tools = checkout / ".venv/bin"
    sdl = build_sdl(tools / "cmake", tools / "ninja")
    print("Building the robot ...", flush=True)
    objects = str(tree / "build/talk")
    run(
        "configure the robot",
        *(str(tools / "cmake"), "-S", str(tree / "host"), "-B", objects, "-G", "Ninja"),
        *(f"-DCMAKE_MAKE_PROGRAM={tools / 'ninja'}", "-DCMAKE_BUILD_TYPE=Release"),
        *("-DMIKROBI_HOST_SDL=ON", f"-DSDL3_DIR={sdl / 'lib/cmake/SDL3'}"),
        log=log,
    )
    target = ("--parallel", JOBS, "--target", "mikrobi_sim_sdl")
    run("build the robot", str(tools / "cmake"), "--build", objects, *target, log=log)
    return Path(objects) / "app/mikrobi_sim_sdl"


# The session


async def start(command: Sequence[str], env: Mapping[str, str]) -> Process:
    return await asyncio.create_subprocess_exec(
        *command,
        cwd=ROOT,
        env=env,
        stdin=PIPE,
        stdout=PIPE,
        stderr=DEVNULL,
        start_new_session=True,
    )


async def finish(process: Process) -> None:
    """Pre: its stdin is closed. Post: nothing of its group is left."""
    with suppress(TimeoutError):
        async with asyncio.timeout(STOP_S):
            await process.wait()
    with suppress(ProcessLookupError, PermissionError):  # macOS refuses for an ended group.
        os.killpg(process.pid, signal.SIGKILL)
    await process.wait()


def robot_command(plan: Plan, facts: Mapping[str, Any], folder: Path) -> list[str]:
    credential = Path(facts["credentials"]) / str(facts["robots"]).split()[0]
    command = [str(plan.sim), "--server", str(facts["authority"]), "--ca", str(facts["ca"])]
    command += ["--credential-file", str(credential), "--events", *plan.devices]
    command += ["--time-limit-ms", str(int(plan.length_s + LAST_S + STOP_S) * 1_000)]
    if plan.steps:
        scenario = folder / "scenario.txt"
        scenario.write_text("\n".join(plan.steps) + "\n")
        command += ["--scenario", str(scenario)]
        for clip in CLIPS:
            command += ["--clip", f"c{clip}={write_clip(folder / f'{clip}.wav', clip)}"]
    return command


async def listen(process: Process, hear: Callable[[dict[str, Any]], None]) -> None:
    assert process.stdout is not None
    async for raw in process.stdout:
        with suppress(ValueError):
            hear(json.loads(raw))


@contextmanager
def stopping(stop: asyncio.Event) -> Iterator[Callable[[], None]]:
    """Signals set `stop`. The check that this gives sees one at once, not a loop pass later."""
    loop, asked = asyncio.get_running_loop(), False

    def ask(number: int, frame: object) -> None:
        nonlocal asked
        asked = True
        loop.call_soon_threadsafe(stop.set)

    def check() -> None:
        if asked:
            raise Stop("You stopped it. The robot did not start and the microphone stayed closed.")

    # Ctrl-Z too: the robot is in another group, so its microphone would stay open.
    signals = (signal.SIGINT, signal.SIGTERM, signal.SIGHUP, signal.SIGTSTP)
    before = {number: signal.signal(number, ask) for number in signals}
    try:
        yield check
    finally:
        for number, handler in before.items():
            signal.signal(number, handler)


async def facts_of(server: Process, stop: asyncio.Event) -> dict[str, Any]:
    """What the server says once it is ready, or nothing after a stop. No start raises."""
    assert server.stdout is not None
    said: list[str] = []
    stopped = asyncio.create_task(stop.wait())
    line = asyncio.create_task(server.stdout.readline())
    try:
        async with asyncio.timeout(READY_S):
            while True:
                await asyncio.wait({line, stopped}, return_when="FIRST_COMPLETED")
                if stop.is_set():
                    return {}
                if not (raw := line.result()):
                    break
                with suppress(ValueError):
                    facts: dict[str, Any] = json.loads(raw)
                    if facts.get("event") == "ready":
                        return facts
                    said += [str(facts[key]) for key in ("event", "error") if key in facts]
                line = asyncio.create_task(server.stdout.readline())
    except TimeoutError:
        said.append("timeout")
    finally:
        stopped.cancel()
        line.cancel()
    raise Stop(f"The server did not start ({', '.join(said) or 'it gave no reason'}).")


async def watch(plan: Plan, session: Session, stop: asyncio.Event, *both: Process) -> str:
    """Wait for the first reason to end, and say it."""
    server, robot = both
    waits = {
        "server": asyncio.create_task(server.wait()),
        "robot": asyncio.create_task(robot.wait()),
        "stop": asyncio.create_task(stop.wait()),
        "over": asyncio.create_task(session.over.wait()),
    }
    ends = [waits[name] for name in ("server", "robot", "stop")]
    try:
        await asyncio.wait(waits.values(), timeout=plan.length_s, return_when="FIRST_COMPLETED")
        if not any(task.done() for task in ends):
            print("The limit is reached. This turn may still end, no new one starts.", flush=True)
            idle = asyncio.create_task(session.idle.wait())
            waits["idle"] = idle
            await asyncio.wait([*ends, idle], timeout=LAST_S, return_when="FIRST_COMPLETED")
        if waits["server"].done():
            raise Stop("The server stopped unexpectedly, so the conversation is over.")
        if waits["robot"].done() and robot.returncode:
            raise Stop(
                f"The robot stopped with an error ({robot.returncode}). Code 3 means that the "
                "window, the speaker or the microphone cannot be opened."
            )
        if stop.is_set():
            return "You stopped it."
        return "You quit." if waits["robot"].done() else "The limit was reached."
    finally:
        for task in waits.values():
            task.cancel()


async def converse(plan: Plan) -> Session:
    """Pre: a live plan was announced. Post: no process and no private file is left.

    Raises Stop only before the robot runs. After that a failure is in the session, because what
    was said and paid until then still counts.
    """
    session, stop = Session(), asyncio.Event()
    session.idle.set()
    private = TemporaryDirectory(prefix="mikrobi-talk-", ignore_cleanup_errors=True)
    with stopping(stop) as check, private as name:
        folder = Path(name)
        command = [sys.executable, "-m", "addon.v1", "--providers", plan.providers]
        env = environment() | plan.secrets | {"TMPDIR": name}
        server = await start([*command, "--households", "1"], env)
        assert server.stdin is not None
        readers: list[asyncio.Task[None]] = []
        try:
            facts = await facts_of(server, stop)
            check()
            readers.append(asyncio.create_task(listen(server, session.hear_server)))
            tied = ["/bin/sh", "-c", TIED, "robot", *robot_command(plan, facts, folder)]
            check()  # Nothing waits between this and the start, and the start opens the microphone.
            robot = await start(tied, environment() | plan.drivers)
            assert robot.stdin is not None
            readers.append(asyncio.create_task(listen(robot, session.hear_robot)))
            try:
                session.ended = await watch(plan, session, stop, server, robot)
            except Stop as reason:
                session.failure = str(reason)
            finally:
                robot.stdin.close()
                await finish(robot)
        finally:
            server.stdin.close()
            await finish(server)
            if readers:
                await asyncio.wait(readers, timeout=STOP_S)
    return session


# What the user reads


def announce(unmetered: bool) -> None:
    print(
        "LIVE TRIAL. These providers get data:\n"
        "  Azure Speech, recognition     the sound of the microphone while the robot listens\n"
        "  Your gateway and model        the recognized text and the conversation so far\n"
        "  Azure Speech, synthesis       the text of the reply\n"
        "This program stores no audio and no text, and the robot switches nothing in the house.\n\n"
        f"{limits(unmetered)}\n"
    )


def main(args: list[str]) -> int:
    mode = args[0] if args else ""
    if len(args) > 1 or mode not in ("", "--rehearse", "--check"):
        print("Usage: tools/talk/talk.sh [--rehearse | --check]")
        return 2
    try:
        if problems := missing(mode):
            print("\n".join(problems))
            return 1
        if mode == "--check":
            print("Everything is there. The first start still downloads and builds SDL.")
            return 0
        sim = build()
        if mode == "--rehearse":
            dummies = {name: "dummy" for name in SDL_DRIVERS if os.environ.get(name) == "dummy"}
            plan = Plan(sim, "doubles", ("--window", "--speaker"), REHEARSAL, drivers=dummies)
            print(
                "Rehearsal with doubles, without a microphone. You hear beeps in place of speech.",
                flush=True,
            )
        else:
            announce(live.settings(os.environ).unmetered)
            secrets = {name: os.environ[name] for name in SETTINGS if name in os.environ}
            devices = ("--window", "--speaker", "--microphone")
            plan = Plan(sim, "tools.talk.live:live", devices, secrets=secrets)
            print(f"\n{KEYS}\n", flush=True)
        session = asyncio.run(converse(plan))
        print(summary(session, mode == ""))
        if session.failure:
            print(f"\n{session.failure}")
        return 1 if session.failure else 0
    except Stop as reason:
        print(reason)
        return 1
    except KeyboardInterrupt:
        print("\nYou stopped it.")
        return 130


if __name__ == "__main__":
    sys.exit(main(sys.argv[1:]))
