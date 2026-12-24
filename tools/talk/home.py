"""The trial server on this Mac that the real robot can reach (PR-030). Start it with home.sh.

    tools/talk/home.sh <private folder> --providers doubles   fixed answers, no key, no cost
    tools/talk/home.sh <private folder> --providers live      real providers, after a typed yes

folder.py explains the private folder. The firmware has to be built with the same server.toml.
This process only checks, asks and reads. home_server.py serves the robot in a process group of
its own, which ends on Ctrl-C, on Ctrl-Z, with this process and at the limits of live.py. As in
talk.py only that process gets the provider settings. Nothing here opens a microphone.

The events of a run go to events-<time>.jsonl in the private folder, mode 0600: numbers and
fixed words, no speech and no text. The text of the conversations is only in the memory folder
that folder.py names, on this Mac. What the user reads is Hungarian.
"""

import asyncio
import errno
import json
import os
import socket
import sys
import time
from collections import Counter
from collections.abc import Sequence
from dataclasses import dataclass
from pathlib import Path
from statistics import median
from typing import Any, TextIO

from tests.integration.interop.firmware import environment
from tools.talk import folder, live, talk
from tools.talk.outcome import LENGTH_S, Session, cost, limits
from tools.talk.talk import LAST_S, SETTINGS, STOP_S, Stop

SETS = {"doubles": "doubles", "live": "tools.talk.live:live"}
USAGE = "Használat: tools/talk/home.sh <privát mappa> --providers doubles|live"
SETTLE_S = 1  # home_server.py sees a new turn a little later than the trial does.
RESULTS = {"played": "hangos válasz", "silent": "hang nélkül", "aborted": "megszakadt"}
WAITS = {
    "asr_ms": "felismert szöveg",
    "model_ms": "a modell első szava",
    "audio_ms": "első elküldött hang (lehet töltelék is)",
}
SAID = {
    "robot_connected": "A robot kapcsolódott.",
    "robot_gone": "A robot kapcsolata megszűnt.",
}
UNSEEN = """A robot nem kapcsolódott. Ezeket nézd meg:
  [ ] A robot ugyanazon a hálózaton van, mint ez a Mac?
  [ ] A firmware ezzel a server.toml fájllal és ezzel a ca.crt tanúsítvánnyal készült?
  [ ] A macOS tűzfala engedi a Pythonnak a bejövő kapcsolatot?
  [ ] A robot eléri a time_source időszervert? Pontos idő nélkül nem fogad el tanúsítványt."""
QUESTIONS = """Ezekre válaszolj magadnak, és írd fel:
  [ ] Megértette, amit mondtál?
  [ ] Jól hallható és érthető volt a válasz?
  [ ] A válasz után magától figyelt tovább, és ment a folytatás?
  [ ] A gomb azonnal elhallgattatta, és semmi régi nem szólt utána?
  [ ] A szem követte, hogy figyel, gondolkodik vagy beszél?"""


@dataclass
class Run(Session):
    """`log` gets each event as it comes, so it is complete even if this process is killed."""

    log: TextIO | None = None

    def hear_server(self, line: dict[str, Any]) -> None:
        super().hear_server(line)
        assert self.log is not None
        self.log.write(json.dumps(line) + "\n")
        self.log.flush()
        event = str(line.get("event"))
        if event == "turn_started":
            self.idle.clear()
        elif event == "turn_finished":
            self.idle.set()
        if event in SAID:
            print(SAID[event], flush=True)


# Before the start


def require_address(address: str, port: int) -> None:
    """Bind once without listening. The reasons are the two that the user can do something about."""
    with socket.socket(socket.AF_INET, socket.SOCK_STREAM) as probe:
        probe.setsockopt(socket.SOL_SOCKET, socket.SO_REUSEADDR, 1)
        try:
            probe.bind((address, port))
        except OSError as error:
            if error.errno == errno.EADDRNOTAVAIL:
                raise Stop(
                    "Ennek a Macnek most nem az a címe, amelyik a server.toml „address” "
                    "bejegyzésében van. Lehet, hogy a router másikat adott neki, vagy másik "
                    "hálózaton van. A robot csak azt a címet ismeri, ezért a routerben azt a címet "
                    "kell ehhez a Machez rögzíteni."
                ) from None
            if error.errno == errno.EADDRINUSE:
                raise Stop(
                    "A server.toml „port” bejegyzésében lévő portot már használja egy program. "
                    "Talán még fut egy korábbi próba."
                ) from None
            raise Stop(f"A cím nem használható ({type(error).__name__}).") from None


def confirmed(unmetered: bool, devices: tuple[str, ...]) -> bool:
    switched = (
        f"a robot ezeket éri el az okosotthonban: {', '.join(devices)}. Nevüket a felismerés és a "
        "modell is megkapja"
        if devices
        else "a robot semmit nem kapcsol a házban"
    )
    print(
        "ÉLES PRÓBA az igazi robottal. Ezek a szolgáltatók kapnak adatot:\n"
        "  Azure Speech, felismerés      a robot mikrofonjának hangja, amíg a robot figyel\n"
        "  A megadott gateway és modell  a felismert szöveg, a beszélgetés eddigi része, az elmúlt\n"
        "                                napok utolsó kérdései és válaszai, amit a család kért\n"
        "                                megjegyezni, és a már véget ért napok beszélgetései,\n"
        "                                hogy rövid emlékek készüljenek belőlük\n"
        "  Azure Speech, szintézis       a válasz szövege\n"
        f"Hangot ez a program nem ment el, és {switched}.\n"
        "A beszélgetések szövegét megjegyzi, hogy a robot emlékezzen rájuk. Csak ezen a Macen,\n"
        f"a privát mappa „{folder.MEMORY}” almappájában. Megnézni és törölni a szerver leállítása "
        "után lehet: .venv/bin/python -m tools.talk.memory\n\n"
        f"{limits(unmetered)}\n"
    )
    if not sys.stdin.isatty():
        raise Stop("Az éles próbát csak egy ember indíthatja, terminálból.")
    try:
        return input("Ha indulhat a szerver, írd be, hogy igen: ").strip().lower() == "igen"
    except EOFError:
        return False


# The run


async def watch(
    run: Run, server: asyncio.subprocess.Process, stop: asyncio.Event, length_s: float | None
) -> str:
    """Wait for the first reason to end, and say it."""
    gone = asyncio.create_task(server.wait())
    stopped = asyncio.create_task(stop.wait())
    over = asyncio.create_task(run.over.wait())
    idle: asyncio.Task[bool] | None = None
    try:
        await asyncio.wait({gone, stopped, over}, timeout=length_s, return_when="FIRST_COMPLETED")
        if not (gone.done() or stopped.done()):
            print("Elfogyott a keret. Ez a forduló még befejeződhet, új már nem indul.", flush=True)
            await asyncio.wait({gone, stopped}, timeout=SETTLE_S, return_when="FIRST_COMPLETED")
            idle = asyncio.create_task(run.idle.wait())
            await asyncio.wait({gone, stopped, idle}, timeout=LAST_S, return_when="FIRST_COMPLETED")
        if gone.done():
            raise Stop("A szerver váratlanul leállt, ezért a próbának vége.")
        return "Megszakítottad." if stopped.done() else "A keret elfogyott."
    finally:
        for task in (gone, stopped, over, idle):
            if task is not None:
                task.cancel()


async def converse(
    command: Sequence[str], secrets: dict[str, str], log: TextIO, length_s: float | None
) -> Run:
    """Post: no process is left. Raises Stop only if the server did not start."""
    run, stop = Run(log=log), asyncio.Event()
    run.idle.set()
    with talk.stopping(stop):
        server = await talk.start(command, environment() | secrets)
        assert server.stdin is not None
        reader: asyncio.Task[None] | None = None
        try:
            if facts := await talk.facts_of(server, stop):
                run.hear_server(facts)
                reader = asyncio.create_task(talk.listen(server, run.hear_server))
                print("A szerver készen áll, várja a robotot. Leállítás: Ctrl-C.", flush=True)
                try:
                    run.ended = await watch(run, server, stop, length_s)
                except Stop as reason:
                    run.failure = str(reason)
            else:
                run.ended = "Megszakítottad."
        finally:
            server.stdin.close()
            await talk.finish(server)
            if reader is not None:
                await asyncio.wait({reader}, timeout=STOP_S)
    return run


def summary(run: Run, live_run: bool) -> str:
    events = Counter(str(line.get("event")) for line in run.server)
    turns = [line for line in run.server if line.get("event") == "turn_finished"]
    results = Counter(str(turn["result"]) for turn in turns)
    greetings = sum(turn["kind"] == "greeting" for turn in turns)
    counts = ", ".join(f"{label}: {results[name]}" for name, label in RESULTS.items())
    lines = [run.ended, ""] if run.ended else []
    lines += [
        "Összegzés, a szerver szemével",
        f"  kapcsolódás: {events['robot_connected']}, "
        f"forduló: {len(turns)}, ebből köszönés: {greetings}",
        f"  {counts}",
    ]
    for key, label in (("timeouts", "időtúllépés"), ("gaps", "hiányzó hang")):
        if total := sum(turn[key] for turn in turns):
            lines.append(f"  {label}: {total}")
    for name, label in WAITS.items():
        if found := [turn[name] for turn in turns if name in turn]:
            lines.append(
                f"  A kérdés végének felismerésétől, {label}: "
                f"középen {median(found):.0f} ms, legrosszabb {max(found)} ms"
            )
    if events["storage_failed"]:
        lines.append(f"  Szöveg, amit nem sikerült megjegyezni: {events['storage_failed']}")
    faults = events["connection_failed"] + events["uncaught"] + events["library_log"]
    if events["home_failed"]:
        lines.append(f"  Sikertelen kérés az okosotthonhoz: {events['home_failed']}")
    if faults:
        lines.append(f"  Hibajelzés a szerverben: {faults}")
    if live_run and not run.trial:
        lines.append("  Becsült költség: ismeretlen, a szerver nem adott záró jelentést")
    else:
        lines.append(cost(run.trial))
    if run.trial.get("reason") == "usage":
        lines.append(
            "  A gateway egy kérésnél nem jelentett elfogadható fogyasztást, ezért állt le."
        )
    lines += ["", QUESTIONS if events["robot_connected"] else UNSEEN]
    return "\n".join(lines)


def main(args: list[str]) -> int:
    match args:
        case [str(name), "--providers", ("doubles" | "live") as chosen] if name[:1] not in (
            "",
            "-",
        ):
            private = Path(name)
        case _:
            print(USAGE)
            return 2
    try:
        home = folder.load(private)
        folder.require_unpublished(private)
        require_address(home.address, home.port)
        secrets, length_s = {}, None
        if chosen == "live":
            if problems := talk.unset():
                raise Stop("\n".join(problems))
            devices = folder.device_names(private)
            if not confirmed(live.settings(os.environ).unmetered, devices):
                print("Nem indult el semmi.")
                return 1
            secrets = {name: os.environ[name] for name in SETTINGS if name in os.environ}
            length_s = LENGTH_S
        events = private.resolve() / folder.EVENTS.format(time.strftime("%Y%m%d-%H%M%S"))
        command = [sys.executable, "-m", "tools.talk.home_server", str(events.parent), SETS[chosen]]
        with open(os.open(events, os.O_WRONLY | os.O_CREAT | os.O_EXCL, 0o600), "w") as log:
            run = asyncio.run(converse(command, secrets, log, length_s))
        print(f"\n{summary(run, chosen == 'live')}\n\nA szerver eseményei: {events.name}")
        if run.failure:
            print(f"\n{run.failure}")
        return 1 if run.failure else 0
    except (Stop, folder.FolderError) as reason:
        print(reason)
        return 1
    except KeyboardInterrupt:
        print("\nMegszakítottad.")
        return 130


if __name__ == "__main__":
    sys.exit(main(sys.argv[1:]))
