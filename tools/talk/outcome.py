"""What the owner reads about a try-out: the limits before it, counters, waits and cost after it."""

import asyncio
from collections import Counter
from collections.abc import Mapping
from dataclasses import dataclass, field
from statistics import median
from typing import Any

from mikrobi.providers.gateway.stream import TALE_TOKENS, TALE_UNITS
from tools.talk import live

LENGTH_S = live.LENGTH_US // 1_000_000
EURO_PER_RECOGNIZED_MS = 1 / 3_600_000
EURO_PER_CHARACTER = 16 / 1e6
EURO_PER_MODEL_UNIT = 25 / 1e6  # As if all of it were output.
QUESTIONS = """Answer these for yourself and write it down:
  [ ] Did it understand what you said?
  [ ] Was the reply loud and clear?
  [ ] Did it go on listening by itself after the reply, and did the follow-up work?
  [ ] Did the space key end the question, and silence the reply?
  [ ] Did cancel (c) work at once, and did nothing old play after that?
  [ ] Did another try work after a cancel?
  [ ] Did the eyes show whether it listens, thinks or speaks?"""


@dataclass
class Session:
    """What both processes said. Numbers and fixed words only."""

    server: list[dict[str, Any]] = field(default_factory=list)
    robot: list[dict[str, Any]] = field(default_factory=list)
    over: asyncio.Event = field(default_factory=asyncio.Event)
    idle: asyncio.Event = field(default_factory=asyncio.Event)
    ended: str = ""
    failure: str = ""
    """Why it broke off. Empty after a normal end."""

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


def euro(value: float) -> str:
    if 0 < value < 0.001:
        return "under 0.001 EUR"
    return f"{value:.3f} EUR"


def limits(unmetered: bool) -> str:
    attempt = ((TALE_UNITS - TALE_TOKENS) * 5 + TALE_TOKENS * 25) / 1e6
    model = (
        "  The gateway reports no usage, so the cost of the model is unknown. Only the number of\n"
        f"  requests limits it: at most {live.REQUESTS}."
        if unmetered
        else f"  One request to the model costs at most {euro(attempt)} if the gateway keeps to\n"
        "  max_tokens. If not, that one request may cost more, and the trial ends after it."
    )
    return (
        "Limit: at most 1 EUR "
        + ("for speech" if unmetered else "in all")
        + f", {LENGTH_S // 60} minutes, {live.TURNS} turns,\n"
        f"  {live.RECOGNIZED_US // 60_000_000} minutes of recognized audio and "
        f"{live.SYNTHESIZED_CHARS} synthesized characters. At list prices, without VAT.\n{model}"
    )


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
        return "  Estimated cost: 0 EUR (local doubles)"
    speech = trial["recognized_ms"] * EURO_PER_RECOGNIZED_MS
    voice = trial["synthesized_chars"] * EURO_PER_CHARACTER
    units = trial["model_units"]
    known = units != "unknown"  # An accepted report is missing, so there is no upper bound.
    model = units * EURO_PER_MODEL_UNIT if known else 0
    return (
        "  Estimated cost, an upper bound at list prices, without VAT:\n"
        f"    recognition  {euro(speech)} ({trial['recognized_ms'] / 1_000:.0f} s)\n"
        f"    synthesis    {euro(voice)} ({trial['synthesized_chars']} characters)\n"
        + (
            f"    model        {euro(model)} ({units} tokens)\n    total        "
            if known
            else "    model        unknown\n    total        unknown, without the model "
        )
        + euro(speech + voice + model)
    )


def summary(session: Session, live_run: bool) -> str:
    report = next((line for line in session.robot if line.get("type") == "report"), None)
    lines = [session.ended, ""] if session.ended else []
    lines.append("Summary")
    if report is None:  # It crashed. Its events tell the same, apart from a broken turn.
        report = Counter(str(line.get("name")) for line in session.robot)
        lines.append("  The robot gave no final report. This is from its events:")
    names = {
        "complete turns": ("turns_completed", "turn_ok"),
        "empty": ("turns_empty", "turn_empty"),
        "cancels": ("cancels", "cancel"),
        "failed": (
            *("turns_failed", "turns_broken", "turns_busy", "turns_expired"),
            *("turn_failed", "peer_cancel", "turn_busy", "turn_expired"),
        ),
    }
    counts = {name: sum(report.get(key, 0) for key in keys) for name, keys in names.items()}
    lines.append("  " + ", ".join(f"{name}: {count}" for name, count in counts.items()))
    # The robot does not say the role of a stream, so a filler looks like an answer.
    phases = {"text": "transcript", "first sound (may be a filler)": "play"}
    for name, event in phases.items():
        if found := waits(session.robot, event):
            middle, worst = f"{median(found):.0f}", f"{max(found):.0f}"
            lines.append(
                f"  From the end of the question, {name}: median {middle} ms, worst {worst} ms"
            )
    if live_run and not session.trial:
        lines.append("  Estimated cost: unknown, the server gave no final report")
    else:
        lines.append(cost(session.trial))
    if session.trial.get("reason") == "usage":
        lines.append("  It stopped because the gateway reported no acceptable usage for a request.")
    return "\n".join(lines if session.failure else [*lines, "", QUESTIONS])
