"""The command of the owner without its server process: checks, consent and summary."""

import asyncio
import errno
import io
import json
import socket
from collections.abc import Sequence
from pathlib import Path
from typing import Any, cast

import pytest

from tests.pr_030.private import BEARER, write
from tools.talk import folder, home, live, talk

type Files = tuple[Path, Path]
SECRETS = {
    "MIKROBI_TALK_SPEECH_KEY": "syntheticSpeechKey",
    "MIKROBI_TALK_SPEECH_REGION": "synthregion",
    "MIKROBI_TALK_GATEWAY_URL": "https://gateway.invalid/v1",
    "MIKROBI_TALK_GATEWAY_KEY": "synthetic-gateway-key",
    "MIKROBI_TALK_GATEWAY_MODEL": "synthetic-model",
}


def run_of(*lines: dict[str, Any], ended: str = "") -> home.Run:
    run = home.Run(log=io.StringIO(), ended=ended)
    for line in lines:
        run.hear_server(line)
    return run


def turn(number: int, **fields: str | int) -> dict[str, Any]:
    base = {"kind": "question", "result": "played", "timeouts": 0, "gaps": 0}
    return {"event": "turn_finished", "connection": 1, "turn": number, **base, **fields}


@pytest.fixture
def started(
    tmp_path: Path, loopback_files: Files, monkeypatch: pytest.MonkeyPatch
) -> list[tuple[Sequence[str], dict[str, str], float | None]]:
    """Every run that would start. Loopback is allowed here, and a person sits at the terminal."""
    write(tmp_path / "private", loopback_files)
    load = folder.load
    runs: list[tuple[Sequence[str], dict[str, str], float | None]] = []

    def converse(
        command: Sequence[str], secrets: dict[str, str], log: io.TextIOBase, length_s: float | None
    ) -> home.Run:
        runs.append((command, secrets, length_s))
        return run_of(ended="Megszakítottad.")

    monkeypatch.setattr(folder, "load", lambda path: load(path, loopback=True))
    monkeypatch.setattr(home, "require_address", lambda address, port: None)
    monkeypatch.setattr(home, "converse", converse)
    monkeypatch.setattr("asyncio.run", lambda run: run)
    monkeypatch.setattr("sys.stdin.isatty", lambda: True, raising=False)
    for name in talk.SETTINGS:
        monkeypatch.delenv(name, raising=False)
    return runs


def test_doubles_need_no_key_and_no_yes(
    started: list[Any], tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    private = tmp_path / "private"
    assert home.main([str(private), "--providers", "doubles"]) == 0
    ((command, secrets, length_s),) = started
    assert command[-3:] == ["tools.talk.home_server", str(private), "doubles"]
    assert secrets == {} and length_s is None
    (events,) = private.glob("events-*.jsonl")
    assert events.stat().st_mode & 0o777 == 0o600
    said = capsys.readouterr().out
    assert events.name in said and "nem kapcsolódott" in said and BEARER not in said


@pytest.mark.parametrize("typed", ["igen", " IGEN ", "", "nem", "i"])
def test_live_starts_only_after_a_typed_yes(
    typed: str,
    started: list[Any],
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    capsys: pytest.CaptureFixture[str],
) -> None:
    for name, value in SECRETS.items():
        monkeypatch.setenv(name, value)
    monkeypatch.setattr("builtins.input", lambda prompt: typed)
    starts = typed.strip().lower() == "igen"
    assert home.main([str(tmp_path / "private"), "--providers", "live"]) == (0 if starts else 1)
    said = capsys.readouterr().out
    assert "1 EUR, 15 perc, 10 forduló" in said and "a robot mikrofonjának hangja" in said
    assert not any(value in said for value in (*SECRETS.values(), BEARER))
    assert len(started) == starts
    for command, secrets, length_s in started:
        assert command[-1] == "tools.talk.live:live" and length_s == live.LENGTH_US / 1_000_000
        assert secrets == SECRETS and not set(command) & set(SECRETS.values())


def test_live_needs_its_settings_and_a_person(
    started: list[Any],
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    capsys: pytest.CaptureFixture[str],
) -> None:
    args = [str(tmp_path / "private"), "--providers", "live"]
    assert home.main(args) == 1
    assert (
        f"Hiányzó környezeti változók: {' '.join((*live.SPEECH, *live.GATEWAY))}"
        in capsys.readouterr().out
    )
    for name, value in SECRETS.items():
        monkeypatch.setenv(name, value)
    monkeypatch.setattr("sys.stdin.isatty", lambda: False, raising=False)
    monkeypatch.setattr("builtins.input", lambda prompt: "igen")
    assert home.main(args) == 1 and "terminálból" in capsys.readouterr().out
    assert started == []


@pytest.mark.parametrize(
    "args",
    [
        [],
        ["private"],
        ["private", "--providers"],
        ["private", "--providers", "azure"],
        ["--providers", "doubles"],
        ["", "--providers", "doubles"],
        ["private", "--providers", "doubles", "--loopback"],
    ],
)
def test_other_options_start_nothing(
    args: list[str], started: list[Any], capsys: pytest.CaptureFixture[str]
) -> None:
    assert home.main(args) == 2 and started == []
    assert capsys.readouterr().out == home.USAGE + "\n"


def test_the_command_line_allows_no_loopback(
    tmp_path: Path, loopback_files: Files, capsys: pytest.CaptureFixture[str]
) -> None:
    private = write(tmp_path / "private", loopback_files)
    assert home.main([str(private), "--providers", "doubles"]) == 1
    assert "otthoni hálózat" in capsys.readouterr().out
    assert not list(private.glob("events-*"))


def test_a_port_in_use() -> None:
    with socket.create_server(("127.0.0.1", 0)) as other:
        port = other.getsockname()[1]
        with pytest.raises(talk.Stop, match="portot már használja"):
            home.require_address("127.0.0.1", port)
    home.require_address("127.0.0.1", port)


@pytest.mark.parametrize(
    ("code", "part"), [(errno.EADDRNOTAVAIL, "nem az a címe"), (errno.EACCES, "PermissionError")]
)
def test_an_address_that_this_mac_does_not_have(
    code: int, part: str, monkeypatch: pytest.MonkeyPatch
) -> None:
    class Elsewhere(socket.socket):
        def bind(self, address: Any) -> None:
            raise OSError(code, "invented")

    monkeypatch.setattr("socket.socket", Elsewhere)
    with pytest.raises(talk.Stop, match=part) as raised:
        home.require_address("192.0.2.1", 18_443)
    assert "192.0.2.1" not in str(raised.value) and "18443" not in str(raised.value)


def test_the_summary_of_a_real_robot() -> None:
    closed = {"event": "trial_closed", "reason": "usage", "turns": 4, "recognized_ms": 36_000}
    closed |= {"synthesized_chars": 1_000, "model_units": "unknown"}
    said = home.summary(
        run_of(
            {"event": "ready"},
            {"event": "robot_connected", "connection": 1},
            turn(1, kind="greeting"),
            turn(2, asr_ms=100, audio_ms=900),
            turn(3, asr_ms=300, audio_ms=1_500),
            turn(4, result="silent", asr_ms=200),
            turn(5, result="aborted", timeouts=1, gaps=2),
            {"event": "connection_failed", "error": "other"},
            closed,
            ended="A keret elfogyott.",
        ),
        True,
    )
    for part in (
        "A keret elfogyott.\n",
        "kapcsolódás: 1, forduló: 5, ebből köszönés: 1",
        "hangos válasz: 3, hang nélkül: 1, megszakadt: 1",
        *("időtúllépés: 1", "hiányzó hang: 2", "Hibajelzés a szerverben: 1"),
        "felismert szöveg: középen 200 ms, legrosszabb 300 ms",
        "töltelék is): középen 1200 ms, legrosszabb 1500 ms",
        *("felismerés 0,010 EUR", "modell     ismeretlen", "elfogadható fogyasztást"),
        "Megértette, amit mondtál?",
    ):
        assert part in said, part
    assert "a modell első szava" not in said and "nem kapcsolódott" not in said


def test_an_unknown_cost_is_not_shown_as_nothing() -> None:
    assert "ismeretlen, a szerver nem adott záró" in home.summary(run_of(), True)
    assert "0 EUR (helyi dublőrök)" in home.summary(run_of(), False)


def test_each_event_is_kept_at_once_and_marks_the_running_turn() -> None:
    log = io.StringIO()
    run = home.Run(log=log)
    lines = [{"event": "turn_started", "connection": 1, "turn": 1}, turn(1)]
    for line, idle in zip(lines, (False, True), strict=True):
        run.hear_server(line)
        assert run.idle.is_set() is idle
        assert json.loads(log.getvalue().splitlines()[-1]) == line


class Process:
    """What watch() asks of the server process."""

    def __init__(self) -> None:
        self.ended = asyncio.Event()

    async def wait(self) -> int:
        await self.ended.wait()
        return 1


@pytest.mark.asyncio
async def test_the_last_turn_may_end_after_the_limit(monkeypatch: pytest.MonkeyPatch) -> None:
    """The trial says that it is over before the running turn is seen."""
    monkeypatch.setattr(home, "SETTLE_S", 0.1)
    run, server = run_of(), Process()
    run.idle.set()
    ending = asyncio.create_task(home.watch(run, cast(Any, server), asyncio.Event(), None))
    run.hear_server({"event": "trial_over"})
    await asyncio.sleep(0.02)
    run.hear_server({"event": "turn_started", "connection": 1, "turn": 10})
    await asyncio.sleep(0.2)
    assert not ending.done(), "the last turn was cut"
    run.hear_server(turn(10))
    assert await asyncio.wait_for(ending, 5) == "A keret elfogyott."


@pytest.mark.asyncio
async def test_the_other_ends(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(home, "SETTLE_S", 0.01)
    run, server, stop = run_of(), Process(), asyncio.Event()
    run.idle.set()
    assert await home.watch(run, cast(Any, server), stop, 0.01) == "A keret elfogyott."
    stop.set()
    assert await home.watch(run, cast(Any, server), stop, None) == "Megszakítottad."
    server.ended.set()
    with pytest.raises(talk.Stop, match="váratlanul leállt"):
        await home.watch(run, cast(Any, server), asyncio.Event(), None)
