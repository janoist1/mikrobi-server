"""The owner's try-out: a conversation with the sim robot in a window. Start it with talk.sh.

    tools/talk/talk.sh                live: real providers, microphone, after a typed yes
    tools/talk/talk.sh --proba        the same processes and window with doubles, no microphone
    tools/talk/talk.sh --ellenorzes   only looks whether everything is there

It builds the pinned SDL and the robot of the pinned firmware revision into build/talk, starts
`python -m addon.v1` and the robot, and ends both. live.py owns the settings and the limits.

- The provider settings go from the environment of this process to that of the server, and
  nowhere else: no file, no command line, no output, not to the robot and not to a build.
- Both processes are leaders of their own group, so Ctrl-C reaches only this one, and what is
  left of a group is killed. The server has its private files below a directory of this process,
  so they are deleted even if the server was killed.
- Both end when their stdin closes, so also if this process is killed. The robot has no such rule
  of its own, and it would go on with an open microphone. A shell beside it has it instead.

What the user reads is Hungarian.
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
from collections.abc import Callable, Mapping, Sequence
from contextlib import suppress
from dataclasses import dataclass, field
from hashlib import sha256
from pathlib import Path
from statistics import median
from tempfile import TemporaryDirectory
from typing import Any
from urllib.request import urlopen

from mikrobi.providers.gateway.stream import ATTEMPT_UNITS, MAX_TOKENS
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

# The digest is the one of the entry `sdl3` in the provenance ledger of the firmware.
SDL = "SDL3-3.4.22"
SDL_URL = f"https://github.com/libsdl-org/SDL/releases/download/release-3.4.22/{SDL}.tar.gz"
SDL_SHA256 = "60311d7eb782ba4db8dcf29c01c25e04071973a464a31dd96016dcdbe3ec9427"
WORK = ROOT / "build/talk"
JOBS = "4"

SETTINGS = (*live.SPEECH, *live.GATEWAY, live.LOOPBACK_HTTP, live.UNMETERED)
SDL_DRIVERS = ("SDL_VIDEO_DRIVER", "SDL_AUDIO_DRIVER")  # For a run without a screen.
LENGTH_S = live.LENGTH_US // 1_000_000
READY_S = 30
STOP_S = 15  # Longer than the hard exit of the server.
LAST_S = 60  # For the turn that runs when a limit is reached.
EURO_PER_RECOGNIZED_MS = 1 / 3_600_000
EURO_PER_CHARACTER = 16 / 1e6
EURO_PER_MODEL_UNIT = 25 / 1e6  # As if all of it were output.

# Runs the robot and asks it to end once stdin closes. The descriptor is copied, because a shell
# gives its background jobs an empty stdin.
TIED = """exec 3<&0
"$@" 3<&- & robot=$!
{ cat <&3; kill "$robot"; } >/dev/null 2>&1 & exec 3<&-
wait "$robot"
"""

# A question, the automatic follow-up, a cancel and a retry.
PROBA = (
    *("wait online", "greet", "wait playing", "wait listening", "say c3", "wait playing"),
    *("wait listening", "say c31", "wait playing", "sleep 300", "cancel", "wait idle"),
    *("talk c3", "wait playing", "wait listening", "quit"),
)
CLIPS = (3, 31)

KEYS = """Billentyűk a robot ablakában:
  szóköz  beszélgetés indítása, a kérdés lezárása, vagy a válasz félbeszakítása
  g  köszönés    w  ébresztés    c  megszakítás    q  kilépés
Ebben a terminálban a Ctrl-C is mindent leállít."""
QUESTIONS = """Ezekre válaszolj magadnak, és írd fel:
  [ ] Megértette, amit mondtál?
  [ ] Jól hallható és érthető volt a válasz?
  [ ] A válasz után magától figyelt tovább, és ment a folytatás?
  [ ] A szóköz lezárta a kérdést, illetve elhallgattatta a választ?
  [ ] A megszakítás (c) azonnali volt, és semmi régi nem szólt utána?
  [ ] Megszakítás után ment az újrapróbálás?
  [ ] A szem követte, hogy figyel, gondolkodik vagy beszél?"""


class Stop(Exception):
    """The reason in Hungarian, for the user."""


@dataclass(frozen=True)
class Plan:
    sim: Path
    providers: str
    devices: tuple[str, ...]
    steps: tuple[str, ...] = ()
    secrets: dict[str, str] = field(default_factory=dict, repr=False)
    length_s: float = LENGTH_S


@dataclass
class Session:
    """What both processes said. Numbers and fixed words only."""

    server: list[dict[str, Any]] = field(default_factory=list)
    robot: list[dict[str, Any]] = field(default_factory=list)
    over: asyncio.Event = field(default_factory=asyncio.Event)
    idle: asyncio.Event = field(default_factory=asyncio.Event)
    ended: str = ""

    def hear_server(self, line: dict[str, Any]) -> None:
        self.server.append(line)
        if line.get("event") == "trial_over":
            self.over.set()

    def hear_robot(self, line: dict[str, Any]) -> None:
        self.robot.append(line)
        name = str(line.get("name"))
        if name in ("talk", "wake_scripted", "listen_open"):
            self.idle.clear()
        elif name.startswith("turn_") or name in ("peer_cancel", "cancel", "offline"):
            self.idle.set()

    @property
    def trial(self) -> dict[str, Any]:
        return next((line for line in self.server if line.get("event") == "trial_closed"), {})


# What has to be there


def missing(mode: str) -> list[str]:
    """One sentence for each thing that is not there."""
    found = [
        f"Hiányzik ez a program: {name}."
        for name in ("git", "clang", "clang++", "openssl")
        if shutil.which(name) is None
    ]
    try:
        checkout = find_checkout()
        revision = json.loads(LOCK.read_text())["firmware"]["revision"]
        if not (checkout / ".venv/bin/ninja").exists():
            found.append("A firmware repóban nincs .venv, futtasd ott ezt: uv sync --locked")
        try:
            git(checkout, "cat-file", "-e", f"{revision}^{{commit}}")
        except Mismatch:
            found.append(f"A firmware repóban nincs meg a {revision[:12]} commit: git fetch kell.")
    except Mismatch:
        found.append(
            "Nincs meg a firmware: klónozd a mikrobi-firmware repót a szerver repója mellé, "
            f"vagy add meg a helyét a {VARIABLE} változóban."
        )
    if mode != "--proba":
        try:
            live.settings(os.environ)
        except live.SettingsError as error:
            if error.missing:
                found.append(f"Hiányzó környezeti változók: {error.missing}")
            if error.unusable:
                found.append(f"Ezek közül valamelyik értéke használhatatlan: {error.unusable}")
    return found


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
        raise Stop(f"Nem sikerült: {step}. A részletek itt vannak: {log.relative_to(ROOT)}")


def fetch(url: str, digest: str, work: Path) -> Path:
    """The unpacked source. Nothing is unpacked before the digest fits."""
    archive = work / "source.tar.gz"
    try:
        with urlopen(url, timeout=60) as source, archive.open("wb") as target:
            shutil.copyfileobj(source, target)
    except OSError as error:
        raise Stop(f"Nem sikerült az SDL letöltése ({type(error).__name__}).") from None
    if sha256(archive.read_bytes()).hexdigest() != digest:
        raise Stop("A letöltött SDL ellenőrző összege nem egyezik, ezért nem használom fel.")
    with tarfile.open(archive) as packed:
        packed.extractall(work, filter="data")
    (unpacked,) = (path for path in work.iterdir() if path.is_dir())
    return unpacked


def build_sdl(cmake: Path, ninja: Path, url: str = SDL_URL, digest: str = SDL_SHA256) -> Path:
    """Once. The directory gets its name only when it is complete."""
    prefix = WORK / f"sdl-{digest[:16]}"
    if prefix.is_dir():
        return prefix
    print("Az SDL letöltése és fordítása, csak az első alkalommal, néhány perc …", flush=True)
    log = WORK / "build.log"
    with TemporaryDirectory(prefix="sdl-", dir=WORK) as name:
        work, made = Path(name), Path(name) / "made"
        source = fetch(url, digest, work)
        run(
            "az SDL beállítása",
            *(str(cmake), "-S", str(source), "-B", str(work / "objects"), "-G", "Ninja"),
            *(f"-DCMAKE_MAKE_PROGRAM={ninja}", "-DCMAKE_BUILD_TYPE=Release"),
            *("-DSDL_SHARED=ON", "-DSDL_STATIC=OFF", "-DSDL_TEST_LIBRARY=OFF"),
            f"-DCMAKE_INSTALL_PREFIX={made}",
            log=log,
        )
        objects = str(work / "objects")
        run("az SDL fordítása", str(cmake), "--build", objects, "--parallel", JOBS, log=log)
        run("az SDL telepítése", str(cmake), "--install", objects, log=log)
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
        raise Stop(f"A firmware nem illik ehhez a szerverhez ({error}).") from None
    tools = checkout / ".venv/bin"
    sdl = build_sdl(tools / "cmake", tools / "ninja")
    print("A robot fordítása …", flush=True)
    objects = str(tree / "build/talk")
    run(
        "a robot beállítása",
        *(str(tools / "cmake"), "-S", str(tree / "host"), "-B", objects, "-G", "Ninja"),
        *(f"-DCMAKE_MAKE_PROGRAM={tools / 'ninja'}", "-DCMAKE_BUILD_TYPE=Release"),
        *("-DMIKROBI_HOST_SDL=ON", f"-DSDL3_DIR={sdl / 'lib/cmake/SDL3'}"),
        log=log,
    )
    target = ("--parallel", JOBS, "--target", "mikrobi_sim_sdl")
    run("a robot fordítása", str(tools / "cmake"), "--build", objects, *target, log=log)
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
            print("Elfogyott a keret. Ez a forduló még befejeződhet, új már nem indul.", flush=True)
            idle = asyncio.create_task(session.idle.wait())
            waits["idle"] = idle
            await asyncio.wait([*ends, idle], timeout=LAST_S, return_when="FIRST_COMPLETED")
        if waits["server"].done():
            raise Stop("A szerver váratlanul leállt, ezért a beszélgetésnek vége.")
        if waits["robot"].done() and robot.returncode:
            raise Stop(
                f"A robot hibával állt le ({robot.returncode}). A 3-as kód azt jelenti, hogy az "
                "ablak, a hangszóró vagy a mikrofon nem nyitható meg."
            )
        if stop.is_set():
            return "Megszakítottad."
        return "Kiléptél." if waits["robot"].done() else "A keret elfogyott."
    finally:
        for task in waits.values():
            task.cancel()


async def converse(plan: Plan) -> Session:
    """Pre: a live plan was confirmed. Post: no process and no private file is left."""
    session, stop, loop = Session(), asyncio.Event(), asyncio.get_running_loop()
    session.idle.set()
    for number in (signal.SIGINT, signal.SIGTERM, signal.SIGHUP):
        loop.add_signal_handler(number, stop.set)
    with TemporaryDirectory(prefix="mikrobi-talk-", ignore_cleanup_errors=True) as name:
        folder = Path(name)
        command = [sys.executable, "-m", "addon.v1", "--providers", plan.providers]
        env = environment() | plan.secrets | {"TMPDIR": name}
        server = await start([*command, "--households", "1"], env)
        assert server.stdin is not None and server.stdout is not None
        readers: list[asyncio.Task[None]] = []
        try:
            facts: dict[str, Any] = {}
            with suppress(TimeoutError, ValueError):
                async with asyncio.timeout(READY_S):
                    facts = json.loads(await server.stdout.readline())
            if facts.get("event") != "ready":
                raise Stop("A szerver nem indult el.")
            readers.append(asyncio.create_task(listen(server, session.hear_server)))
            drivers = {key: os.environ[key] for key in SDL_DRIVERS if key in os.environ}
            robot_env = environment() | drivers
            tied = ["/bin/sh", "-c", TIED, "robot", *robot_command(plan, facts, folder)]
            robot = await start(tied, robot_env)
            assert robot.stdin is not None
            readers.append(asyncio.create_task(listen(robot, session.hear_robot)))
            try:
                session.ended = await watch(plan, session, stop, server, robot)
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


def euro(value: float) -> str:
    return f"{value:.3f}".replace(".", ",") + " EUR"


def limits(unmetered: bool) -> str:
    attempt = ((ATTEMPT_UNITS - MAX_TOKENS) * 5 + MAX_TOKENS * 25) / 1e6
    model = (
        "  A gateway nem jelent fogyasztást, ezért a modell költsége ismeretlen. Csak a kérések\n"
        f"  száma korlátozza: legfeljebb {live.REQUESTS}."
        if unmetered
        else f"  A modell egy kérése legfeljebb {euro(attempt)}, ha a gateway betartja a max_tokens\n"
        "  korlátot. Ha nem, az az egy kérés többe is kerülhet, és utána a próba véget ér."
    )
    return (
        "Keret: "
        + ("a beszédszolgáltatásra " if unmetered else "összesen ")
        + f"legfeljebb 1 EUR, {LENGTH_S // 60} perc, {live.TURNS} forduló,\n"
        f"  {live.RECOGNIZED_US // 60_000_000} perc felismert hang és {live.SYNTHESIZED_CHARS} "
        f"karakter szintézis. Listaárral számolva, áfa nélkül.\n{model}"
    )


def confirmed(unmetered: bool) -> bool:
    print(
        "ÉLES PRÓBA. Ezek a szolgáltatók kapnak adatot:\n"
        "  Azure Speech, felismerés      a mikrofon hangja, amíg a robot figyel\n"
        "  A megadott gateway és modell  a felismert szöveg és a beszélgetés eddigi része\n"
        "  Azure Speech, szintézis       a válasz szövege\n"
        "Hangot és szöveget ez a program nem ment el, és a robot semmit nem kapcsol a házban.\n\n"
        f"{limits(unmetered)}\n"
    )
    if not sys.stdin.isatty():
        raise Stop("Az éles próbát csak egy ember indíthatja, terminálból.")
    try:
        return input("Ha indulhat a mikrofon, írd be, hogy igen: ").strip().lower() == "igen"
    except EOFError:
        return False


def waits(events: list[dict[str, Any]], end: str) -> list[float]:
    """Milliseconds from the end of each question to its first `end`."""
    asked: dict[tuple[int, int], int] = {}
    found: dict[tuple[int, int], float] = {}
    session = 0  # Each one counts its turns from 1.
    for event in events:
        name, turn = event.get("name"), (session, event.get("turn", 0))
        if name == "online":
            session += 1
        elif name in ("listen_closed", "listen_stop"):
            asked.setdefault(turn, event["at_us"])
        elif name == end and turn in asked:
            found.setdefault(turn, (event["at_us"] - asked[turn]) / 1_000)
    return list(found.values())


def cost(trial: Mapping[str, Any]) -> str:
    if not trial:
        return "  Becsült költség: 0 EUR (helyi dublőrök)"
    speech = trial["recognized_ms"] * EURO_PER_RECOGNIZED_MS
    voice = trial["synthesized_chars"] * EURO_PER_CHARACTER
    units = trial["model_units"]
    known = units != "unknown"
    model = units * EURO_PER_MODEL_UNIT if known else 0
    return (
        "  Becsült költség, felső becslés listaárral, áfa nélkül:\n"
        f"    felismerés {euro(speech)} ({trial['recognized_ms'] / 1_000:.0f} s)\n"
        f"    szintézis  {euro(voice)} ({trial['synthesized_chars']} karakter)\n"
        + (
            f"    modell     {euro(model)} ({units} token)\n    együtt     "
            if known
            else "    modell     ismeretlen\n    együtt     ismeretlen, a modell nélkül "
        )
        + euro(speech + voice + model)
    )


def summary(session: Session, live_run: bool) -> str:
    report = next((line for line in session.robot if line.get("type") == "report"), {})
    lines = [session.ended, "", "Összegzés"]
    names = {
        "teljes forduló": ("turns_completed",),
        "üres": ("turns_empty",),
        "megszakítás": ("cancels",),
        "hibás": ("turns_failed", "turns_broken", "turns_busy", "turns_expired"),
    }
    counts = {name: sum(report.get(key, 0) for key in keys) for name, keys in names.items()}
    lines.append("  " + ", ".join(f"{name}: {count}" for name, count in counts.items()))
    phases = {"szöveg": "transcript", "első hang": "play"}
    for name, event in phases.items():
        if found := waits(session.robot, event):
            middle, worst = f"{median(found):.0f}", f"{max(found):.0f}"
            lines.append(
                f"  A kérdés lezárásától, {name}: középen {middle} ms, legrosszabb {worst} ms"
            )
    if live_run and not session.trial:
        lines.append("  Becsült költség: ismeretlen, a szerver nem adott záró jelentést")
    else:
        lines.append(cost(session.trial))
    if session.trial.get("reason") == "usage":
        lines.append(
            "  A gateway egy kérésnél nem jelentett elfogadható fogyasztást, ezért állt le."
        )
    return "\n".join([*lines, "", QUESTIONS])


def main(args: list[str]) -> int:
    mode = args[0] if args else ""
    if len(args) > 1 or mode not in ("", "--proba", "--ellenorzes"):
        print("Használat: tools/talk/talk.sh [--proba | --ellenorzes]")
        return 2
    try:
        if problems := missing(mode):
            print("\n".join(problems))
            return 1
        if mode == "--ellenorzes":
            print("Minden megvan. Az első indítás még letölti és lefordítja az SDL-t.")
            return 0
        sim = build()
        if mode == "--proba":
            plan = Plan(sim, "doubles", ("--window", "--speaker"), PROBA)
            print(
                "Próba dublőrökkel, mikrofon nélkül. Beszéd helyett sípolást hallasz.", flush=True
            )
        else:
            if not confirmed(live.settings(os.environ).unmetered):
                print("Nem indult el semmi, a mikrofon zárva maradt.")
                return 1
            secrets = {name: os.environ[name] for name in SETTINGS if name in os.environ}
            devices = ("--window", "--speaker", "--microphone")
            plan = Plan(sim, "tools.talk.live:live", devices, secrets=secrets)
            print(f"\n{KEYS}\n", flush=True)
        print(summary(asyncio.run(converse(plan)), mode == ""))
        return 0
    except Stop as reason:
        print(reason)
        return 1
    except KeyboardInterrupt:
        print("\nMegszakítottad.")
        return 130


if __name__ == "__main__":
    sys.exit(main(sys.argv[1:]))
