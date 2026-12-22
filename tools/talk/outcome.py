"""What the owner reads about a try-out: the limits before it, counters, waits and cost after it."""

import asyncio
from collections import Counter
from collections.abc import Mapping
from dataclasses import dataclass, field
from statistics import median
from typing import Any

from mikrobi.providers.gateway.stream import ATTEMPT_UNITS, MAX_TOKENS
from tools.talk import live

LENGTH_S = live.LENGTH_US // 1_000_000
EURO_PER_RECOGNIZED_MS = 1 / 3_600_000
EURO_PER_CHARACTER = 16 / 1e6
EURO_PER_MODEL_UNIT = 25 / 1e6  # As if all of it were output.
QUESTIONS = """Ezekre válaszolj magadnak, és írd fel:
  [ ] Megértette, amit mondtál?
  [ ] Jól hallható és érthető volt a válasz?
  [ ] A válasz után magától figyelt tovább, és ment a folytatás?
  [ ] A szóköz lezárta a kérdést, illetve elhallgattatta a választ?
  [ ] A megszakítás (c) azonnali volt, és semmi régi nem szólt utána?
  [ ] Megszakítás után ment az újrapróbálás?
  [ ] A szem követte, hogy figyel, gondolkodik vagy beszél?"""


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
        return "0,001 EUR alatt"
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
    known = units != "unknown"  # An accepted report is missing, so there is no upper bound.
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
    report = next((line for line in session.robot if line.get("type") == "report"), None)
    lines = [session.ended, ""] if session.ended else []
    lines.append("Összegzés")
    if report is None:  # It crashed. Its events tell the same, apart from a broken turn.
        report = Counter(str(line.get("name")) for line in session.robot)
        lines.append("  A robot nem adott záró jelentést, ezek az eseményeiből vannak:")
    names = {
        "teljes forduló": ("turns_completed", "turn_ok"),
        "üres": ("turns_empty", "turn_empty"),
        "megszakítás": ("cancels", "cancel"),
        "hibás": (
            *("turns_failed", "turns_broken", "turns_busy", "turns_expired"),
            *("turn_failed", "peer_cancel", "turn_busy", "turn_expired"),
        ),
    }
    counts = {name: sum(report.get(key, 0) for key in keys) for name, keys in names.items()}
    lines.append("  " + ", ".join(f"{name}: {count}" for name, count in counts.items()))
    # The robot does not say the role of a stream, so a filler looks like an answer.
    phases = {"szöveg": "transcript", "első hang (lehet töltelék is)": "play"}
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
    return "\n".join(lines if session.failure else [*lines, "", QUESTIONS])
