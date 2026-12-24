"""The trial server on this Mac that the real robot can reach (PR-030). Start it with home.sh.

    tools/talk/home.sh <private folder> --providers doubles   fixed answers, no key, no cost
    tools/talk/home.sh <private folder> --providers live      real providers, after a typed yes

folder.py explains the private folder. The firmware has to be built with the same server.toml.
This process only checks, asks and reads. home_server.py serves the robot in a process group of
its own, which ends on Ctrl-C, on Ctrl-Z, with this process and at the limits of live.py. As in
talk.py only that process gets the provider settings. Nothing here opens a microphone.

The events of a run go to events-<time>.jsonl in the private folder, mode 0600: numbers and
fixed words, no speech and no text. The text of the conversations is only in the memory folder
that folder.py names, on this Mac.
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
USAGE = "Usage: tools/talk/home.sh <private folder> --providers doubles|live"
SETTLE_S = 1  # home_server.py sees a new turn a little later than the trial does.
RESULTS = {"played": "spoken replies", "silent": "without sound", "aborted": "aborted"}
WAITS = {
    "asr_ms": "recognized text",
    "model_ms": "first word of the model",
    "audio_ms": "first audio sent (may be a filler)",
}
SAID = {
    "robot_connected": "The robot has connected.",
    "robot_gone": "The robot is gone.",
}
UNSEEN = """The robot did not connect. Check these:
  [ ] Is the robot on the same network as this Mac?
  [ ] Was the firmware built with this server.toml and this ca.crt?
  [ ] Does the macOS firewall allow incoming connections for Python?
  [ ] Does the robot reach the time server in time_source? Without the time it accepts no certificate."""
QUESTIONS = """Answer these for yourself and write it down:
  [ ] Did it understand what you said?
  [ ] Was the reply loud and clear?
  [ ] Did it go on listening by itself after the reply, and did the follow-up work?
  [ ] Did the button silence it at once, and did nothing old play after that?
  [ ] Did the eyes show whether it listens, thinks or speaks?"""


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
                    "This Mac does not have the address in the entry address of server.toml now. "
                    "The router may have given it another one, or it is on another network. The "
                    "robot knows only that address, so reserve it for this Mac in the router."
                ) from None
            if error.errno == errno.EADDRINUSE:
                raise Stop(
                    "Another program already uses the port in server.toml. An earlier trial may "
                    "still run, so stop it first."
                ) from None
            raise Stop(f"The address cannot be used ({type(error).__name__}).") from None


def announce(unmetered: bool, devices: tuple[str, ...]) -> None:
    switched = (
        f"The robot can reach these in the smart home: {', '.join(devices)}.\n"
        "The recognizer and the model get their names too."
        if devices
        else "The robot switches nothing in the house."
    )
    print(
        "LIVE TRIAL with the real robot. These providers get data:\n"
        "  Azure Speech, recognition     the sound of the robot's microphone while it listens\n"
        "  Your gateway and model        the recognized text, the conversation so far, the last\n"
        "                                questions and answers of earlier days, what the family\n"
        "                                asked to remember, and the conversations of finished\n"
        "                                days, to make short notes of them\n"
        "  Azure Speech, synthesis       the text of the reply\n"
        f"This program stores no audio. {switched}\n"
        "It stores the text of the conversations, so that the robot remembers them. Only on this\n"
        f"Mac, in the folder {folder.MEMORY} of the private folder. To read or delete it, stop the "
        "server\nand use: .venv/bin/python -m tools.talk.memory\n\n"
        f"{limits(unmetered)}\n"
    )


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
            print("The limit is reached. This turn may still end, no new one starts.", flush=True)
            await asyncio.wait({gone, stopped}, timeout=SETTLE_S, return_when="FIRST_COMPLETED")
            idle = asyncio.create_task(run.idle.wait())
            await asyncio.wait({gone, stopped, idle}, timeout=LAST_S, return_when="FIRST_COMPLETED")
        if gone.done():
            raise Stop("The server stopped unexpectedly, so the trial is over.")
        return "You stopped it." if stopped.done() else "The limit was reached."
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
                print(
                    "The server is ready and waits for the robot. Stop it with Ctrl-C.", flush=True
                )
                try:
                    run.ended = await watch(run, server, stop, length_s)
                except Stop as reason:
                    run.failure = str(reason)
            else:
                run.ended = "You stopped it."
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
        "Summary, as the server saw it",
        f"  connections: {events['robot_connected']}, "
        f"turns: {len(turns)}, greetings among them: {greetings}",
        f"  {counts}",
    ]
    for key, label in (("timeouts", "timeouts"), ("gaps", "gaps in the audio")):
        if total := sum(turn[key] for turn in turns):
            lines.append(f"  {label}: {total}")
    for name, label in WAITS.items():
        if found := [turn[name] for turn in turns if name in turn]:
            lines.append(
                f"  From the detected end of the question, {label}: "
                f"median {median(found):.0f} ms, worst {max(found)} ms"
            )
    if events["storage_failed"]:
        lines.append(f"  Texts that could not be stored: {events['storage_failed']}")
    faults = events["connection_failed"] + events["uncaught"] + events["library_log"]
    if events["home_failed"]:
        lines.append(f"  Failed requests to the smart home: {events['home_failed']}")
    if faults:
        lines.append(f"  Faults in the server: {faults}")
    if live_run and not run.trial:
        lines.append("  Estimated cost: unknown, the server gave no final report")
    else:
        lines.append(cost(run.trial))
    if run.trial.get("reason") == "usage":
        lines.append("  It stopped because the gateway reported no acceptable usage for a request.")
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
            announce(live.settings(os.environ).unmetered, devices)
            secrets = {name: os.environ[name] for name in SETTINGS if name in os.environ}
            length_s = LENGTH_S
        events = private.resolve() / folder.EVENTS.format(time.strftime("%Y%m%d-%H%M%S"))
        command = [sys.executable, "-m", "tools.talk.home_server", str(events.parent), SETS[chosen]]
        with open(os.open(events, os.O_WRONLY | os.O_CREAT | os.O_EXCL, 0o600), "w") as log:
            run = asyncio.run(converse(command, secrets, log, length_s))
        print(f"\n{summary(run, chosen == 'live')}\n\nEvents of the server: {events.name}")
        if run.failure:
            print(f"\n{run.failure}")
        return 1 if run.failure else 0
    except (Stop, folder.FolderError) as reason:
        print(reason)
        return 1
    except KeyboardInterrupt:
        print("\nYou stopped it.")
        return 130


if __name__ == "__main__":
    sys.exit(main(sys.argv[1:]))
