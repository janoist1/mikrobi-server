"""The launcher of the owner's try-out with its real processes, without a window or a microphone.

The robot is the headless one of PR-017. No SDL is downloaded or built here.
"""

import asyncio
import json
import os
import signal
import subprocess
import sys
import tarfile
import time
from collections.abc import Iterator, Mapping, Sequence
from contextlib import suppress
from hashlib import sha256
from pathlib import Path
from typing import Any

import pytest

from tests.integration.interop.check_gate import fake
from tests.integration.interop.firmware import ROOT, VARIABLE, Build, environment
from tools.talk import live, outcome, talk

SECRETS = {
    "MIKROBI_TALK_SPEECH_KEY": "syntheticSpeechKey",
    "MIKROBI_TALK_SPEECH_REGION": "synthregion",
    "MIKROBI_TALK_GATEWAY_URL": "https://gateway.invalid/v1",
    "MIKROBI_TALK_GATEWAY_KEY": "synthetic-gateway-key",
    "MIKROBI_TALK_GATEWAY_MODEL": "synthetic-model",
}
PROC = Path("/proc")
CAPPED = "tests.evidence.w1-dialogue.doubles:capped"
# Longer than a test, so that only the launcher can end it.
ENDLESS = ("wait online", "talk c3", "wait playing", "sleep 60000", "quit")
HOLD = """
import asyncio, sys
from pathlib import Path
from tools.talk import outcome, talk
plan = talk.Plan(Path(sys.argv[1]), "doubles", (), tuple(sys.argv[2].split(",")))
print(outcome.summary(asyncio.run(talk.converse(plan)), False))
"""


@pytest.fixture(autouse=True)
def folder(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> Path:
    """Where every private directory of a run is made. It has to be empty again."""
    private = tmp_path / "private"
    private.mkdir()
    monkeypatch.setattr("tempfile.tempdir", str(private))
    return private


def proc_rows(folder: Path) -> list[list[str]]:
    """What ps would list, on Linux. The slim image of the add-on has no ps."""
    rows = []
    for path in folder.glob("[0-9]*/stat"):
        with suppress(FileNotFoundError, ProcessLookupError):  # It ended in between.
            # The name in parentheses may hold anything, a parenthesis too.
            state, parent, group, *_ = path.read_bytes().rpartition(b")")[2].split()
            rows.append([path.parent.name, parent.decode(), group.decode(), state.decode()])
    return rows


def ps_rows() -> list[list[str]]:
    columns = ["ps", "-A", "-o", "pid=,ppid=,pgid=,state="]
    shown = subprocess.run(columns, capture_output=True, text=True, check=True)
    return [line.split() for line in shown.stdout.splitlines()]


class Tracked:
    """The processes of a run, by number only. The environment of a process is never read."""

    def __init__(self) -> None:
        self.roots: set[int] = set()
        self.seen: set[int] = set()
        self.groups: set[int] = set()

    @staticmethod
    def table() -> dict[int, tuple[int, int]]:
        """Parent and group of each process that has not ended."""
        rows = proc_rows(PROC) if sys.platform == "linux" else ps_rows()
        found = {int(row[0]): (int(row[1]), int(row[2])) for row in rows if row[3][0] != "Z"}
        assert os.getpid() in found, "the process list is not complete"
        return found

    def follow(self) -> set[int]:
        """The roots and all below them, remembered for after the end of their parents."""
        table = self.table()
        found = self.roots & table.keys()
        while more := {pid for pid, (parent, _) in table.items() if parent in found} - found:
            found |= more
        self.seen |= found
        self.groups |= {table[pid][1] for pid in found} - {os.getpgrp()}
        return found

    def left(self) -> list[int]:
        table = self.table().items()
        return [pid for pid, (_, group) in table if pid in self.seen or group in self.groups]

    def gone(self, within_s: float = 0) -> bool:
        assert self.seen, "nothing was tracked"
        until = time.monotonic() + within_s
        while (left := self.left()) and time.monotonic() < until:
            time.sleep(0.1)
        return not left


@pytest.fixture(autouse=True)
def tracked(monkeypatch: pytest.MonkeyPatch) -> Iterator[Tracked]:
    """Knows what talk.start() starts here. What a test starts itself is added by hand.

    A failed test must not leave a process either, so the rest is killed at the end."""
    found, begin = Tracked(), talk.start

    async def start(command: Sequence[str], env: Mapping[str, str]) -> asyncio.subprocess.Process:
        process = await begin(command, env)
        found.roots.add(process.pid)
        found.groups.add(process.pid)  # Its own group, also if it has ended already.
        found.follow()
        return process

    monkeypatch.setattr(talk, "start", start)
    yield found
    for pid in found.left():
        with suppress(ProcessLookupError):
            os.kill(pid, signal.SIGKILL)


def test_the_process_check_sees_a_bare_child(tracked: Tracked) -> None:
    """The child has no environment and no path of ours, and it outlives its parent."""
    command = ["/bin/sh", "-c", "sleep 60 & read _"]
    parent = subprocess.Popen(command, env={}, stdin=subprocess.PIPE, start_new_session=True)
    tracked.roots.add(parent.pid)
    until = time.monotonic() + 10
    while len(tracked.follow()) < 2 and time.monotonic() < until:
        time.sleep(0.05)
    parent.communicate(timeout=10)
    try:
        assert len(tracked.left()) == 1 and not tracked.gone()
    finally:
        os.killpg(parent.pid, signal.SIGKILL)
    assert tracked.gone(10)


def test_a_process_list_that_fails_is_no_empty_list(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    other = str(os.getpid() + 1)
    (tmp_path / other).mkdir()
    # A name is cut after 15 bytes, so it may end within a letter.
    (tmp_path / other / "stat").write_bytes(other.encode() + b" (a) b\xc3) S 1 5 5 0 -1")
    assert proc_rows(tmp_path) == [[other, "1", "5", "S"]]
    if sys.platform == "linux":
        with monkeypatch.context() as patch:
            patch.setattr(sys.modules[__name__], "PROC", tmp_path)
            with pytest.raises(AssertionError, match="not complete"):
                Tracked.table()
        return
    with monkeypatch.context() as patch:
        patch.setenv("PATH", "")
        with pytest.raises(OSError):
            Tracked.table()
    for code, error in ((1, subprocess.CalledProcessError), (0, AssertionError)):
        silent = f"import sys; sys.exit({code})"
        run = subprocess.run
        with monkeypatch.context() as patch:
            patch.setattr(
                "subprocess.run",
                lambda _, silent=silent, run=run, **more: run(
                    [sys.executable, "-c", silent], **more
                ),
            )
            with pytest.raises(error):
                Tracked.table()


def private_files(folder: Path) -> list[Path]:
    """Secrets and keys. The clips and an empty directory are not private."""
    return [path for path in folder.rglob("*") if path.name in ("server.key", "ca.crt", "h1d1")]


@pytest.mark.asyncio
async def test_the_trial_run_ends_by_itself(sim: Build, folder: Path, tracked: Tracked) -> None:
    session = await talk.converse(talk.Plan(sim.sim, "doubles", (), talk.PROBA))
    said = outcome.summary(session, False)
    assert said.startswith("Kiléptél.")
    assert "teljes forduló: 3, üres: 0, megszakítás: 2, hibás: 0" in said
    assert "0 EUR (helyi dublőrök)" in said and "első hang (lehet töltelék is): középen" in said
    assert "A szem követte" in said
    assert tracked.gone() and not list(folder.iterdir())


@pytest.mark.asyncio
async def test_a_limit_ends_the_run(
    sim: Build, folder: Path, tracked: Tracked, capsys: pytest.CaptureFixture[str]
) -> None:
    session = await talk.converse(talk.Plan(sim.sim, CAPPED, (), ENDLESS))
    assert "Elfogyott a keret" in capsys.readouterr().out
    said = outcome.summary(session, True)
    assert said.startswith("A keret elfogyott.")
    assert "teljes forduló: 1" in said, "the last turn was cut"
    assert "felismerés 0,010 EUR" in said and "szintézis  0,016 EUR" in said
    assert "modell     ismeretlen" in said and "nélkül 0,026 EUR" in said
    assert tracked.gone() and not list(folder.iterdir())


@pytest.mark.asyncio
async def test_the_length_ends_the_run_too(
    sim: Build, folder: Path, tracked: Tracked, capsys: pytest.CaptureFixture[str]
) -> None:
    steps = ("wait online", "sleep 60000")
    plan = talk.Plan(sim.sim, "doubles", (), steps, length_s=1)
    session = await talk.converse(plan)
    assert session.ended == "A keret elfogyott."
    assert tracked.gone() and not list(folder.iterdir())


@pytest.mark.asyncio
async def test_a_killed_server_leaves_nothing(
    sim: Build, folder: Path, tracked: Tracked, monkeypatch: pytest.MonkeyPatch
) -> None:
    begin = talk.start

    async def start(command: Sequence[str], env: Mapping[str, str]) -> asyncio.subprocess.Process:
        """The server is killed as soon as the robot runs."""
        process = await begin(command, env)
        started.append(process)
        if len(started) == 2:
            (secret,) = folder.rglob("h1d1")
            assert secret.stat().st_mode & 0o077 == 0
            started[0].kill()
        return process

    started: list[asyncio.subprocess.Process] = []
    monkeypatch.setattr(talk, "start", start)
    session = await talk.converse(talk.Plan(sim.sim, "doubles", (), ENDLESS))
    assert "váratlanul leállt" in session.failure
    assert "ismeretlen, a szerver nem adott záró" in outcome.summary(session, True)
    # Nobody waits for the children of a killed server: the signal needs a moment to end them.
    assert tracked.gone(within_s=2) and not list(folder.iterdir())


@pytest.mark.asyncio
@pytest.mark.parametrize("number", [signal.SIGINT, signal.SIGTSTP])
async def test_a_stop_while_the_server_starts_starts_no_robot(
    number: int, folder: Path, tmp_path: Path, tracked: Tracked, monkeypatch: pytest.MonkeyPatch
) -> None:
    begin, commands = talk.start, []

    async def start(command: Sequence[str], env: Mapping[str, str]) -> asyncio.subprocess.Process:
        commands.append(command)
        process = await begin(command, env)
        if len(commands) == 1:
            os.kill(os.getpid(), number)
        return process

    monkeypatch.setattr(talk, "start", start)
    robot = fake(tmp_path, "sleep 1")
    with pytest.raises(talk.Stop, match="a mikrofon zárva maradt"):
        await talk.converse(talk.Plan(robot, "doubles", ("--microphone",)))
    assert len(commands) == 1 and "addon.v1" in commands[0]
    assert tracked.gone() and not list(folder.iterdir())


@pytest.mark.asyncio
async def test_a_stop_beside_the_ready_line_starts_no_robot(
    folder: Path, tmp_path: Path, tracked: Tracked, monkeypatch: pytest.MonkeyPatch
) -> None:
    """The server is ready, and the signal comes before the loop has seen another pass."""
    command, before = talk.robot_command, signal.getsignal(signal.SIGINT)

    def stopped(plan: talk.Plan, facts: Mapping[str, Any], private: Path) -> list[str]:
        os.kill(os.getpid(), signal.SIGINT)
        return command(plan, facts, private)

    monkeypatch.setattr(talk, "robot_command", stopped)
    robot, opened = fake(tmp_path, f"touch {tmp_path / 'opened'}"), tmp_path / "opened"
    with pytest.raises(talk.Stop, match="a mikrofon zárva maradt"):
        await talk.converse(talk.Plan(robot, "doubles", ("--microphone",)))
    assert not opened.exists() and tracked.gone() and not list(folder.iterdir())
    assert signal.getsignal(signal.SIGINT) is before


@pytest.mark.asyncio
async def test_a_server_that_does_not_start_says_why(folder: Path, tmp_path: Path) -> None:
    """The live set without its settings. The names of the variables are not repeated."""
    with pytest.raises(talk.Stop) as raised:
        await talk.converse(talk.Plan(fake(tmp_path, "exit 0"), "tools.talk.live:live", ()))
    assert "nem indult el (settings_rejected" in str(raised.value)
    assert "MIKROBI" not in str(raised.value)


@pytest.mark.asyncio
async def test_the_summary_survives_a_crash_of_the_robot(folder: Path, tmp_path: Path) -> None:
    said = [
        {"type": "event", "name": name, "turn": 1, "at_us": at}
        for at, name in enumerate(("online", "listen_closed", "play", "turn_ok", "cancel"))
    ]
    lines = "; ".join(f"echo '{json.dumps(line)}'" for line in said)
    robot = fake(tmp_path, f"{lines}; exit 3")
    session = await talk.converse(talk.Plan(robot, CAPPED, ()))
    assert "hibával állt le (3)" in session.failure
    shown = outcome.summary(session, True)
    assert "teljes forduló: 1, üres: 0, megszakítás: 1, hibás: 0" in shown
    assert "felismerés 0,010 EUR" in shown and "együtt     ismeretlen" in shown


def test_a_robot_that_ignores_the_request_is_killed(tmp_path: Path, tracked: Tracked) -> None:
    """As when it hangs in a device. Nobody but the shell is left to end it."""
    stuck = fake(tmp_path, "trap '' TERM; echo on; while :; do sleep 0.1; done")
    tied = ["/bin/sh", "-c", talk.TIED, "robot", str(stuck)]
    shell = subprocess.Popen(tied, stdin=subprocess.PIPE, stdout=subprocess.PIPE)
    assert shell.stdout is not None and shell.stdout.readline() == b"on\n"
    tracked.roots.add(shell.pid)
    tracked.follow()
    shell.communicate(timeout=12)  # It closes stdin.
    assert shell.returncode == 128 + signal.SIGKILL


def test_a_robot_that_never_connects_ends_with_its_launcher(tmp_path: Path) -> None:
    """It has no event to print, so a broken pipe cannot end it."""
    waiting = fake(tmp_path, "trap 'echo asked; exit 0' TERM; while :; do sleep 0.1; done")
    tied = ["/bin/sh", "-c", talk.TIED, "robot", str(waiting)]
    shell = subprocess.Popen(tied, stdin=subprocess.PIPE, stdout=subprocess.PIPE)
    with pytest.raises(subprocess.TimeoutExpired):
        shell.wait(0.5)
    said, _ = shell.communicate(timeout=10)  # It closes stdin.
    assert (shell.returncode, said) == (0, b"asked\n")


@pytest.mark.parametrize("number", [signal.SIGINT, signal.SIGTERM, signal.SIGTSTP, signal.SIGKILL])
def test_the_end_of_the_launcher_ends_all(
    sim: Build, folder: Path, tracked: Tracked, number: int
) -> None:
    launcher = subprocess.Popen(
        [sys.executable, "-c", HOLD, str(sim.sim), ",".join(ENDLESS)],
        cwd=ROOT,
        env=environment() | {"TMPDIR": str(folder)},
        stdout=subprocess.PIPE,
        text=True,
        start_new_session=True,
    )
    tracked.roots.add(launcher.pid)
    until = time.monotonic() + 30
    # The launcher, the server, the shell, its watch and the robot.
    while not list(folder.rglob("scenario.txt")) or len(tracked.follow()) < 5:
        assert launcher.poll() is None and time.monotonic() < until
        time.sleep(0.1)
    launcher.send_signal(number)
    said, _ = launcher.communicate(timeout=40)
    assert tracked.gone(20)
    if number == signal.SIGKILL:
        assert not private_files(folder)
    else:
        assert launcher.returncode == 0 and said.startswith("Megszakítottad.")
        assert not list(folder.iterdir())


@pytest.mark.asyncio
async def test_only_the_server_gets_the_settings(
    sim: Build, folder: Path, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """The robot writes down what it can see of them, and which files lie around."""
    for name, value in SECRETS.items():
        monkeypatch.setenv(name, value)
    monkeypatch.setenv("SDL_AUDIO_DRIVER", "disk")
    seen = tmp_path / "seen"
    robot = fake(tmp_path, f'(env; echo "$@"; cat "{folder}"/*/*/h1d1 "{folder}"/*/*.txt) > {seen}')
    plan = talk.Plan(robot, "doubles", ("--window",), ENDLESS, SECRETS)
    commands: list[str] = []
    environments: list[str] = []
    begin = talk.start

    async def start(command: list[str], env: dict[str, str]) -> asyncio.subprocess.Process:
        commands.append(" ".join(command))
        environments.append(json.dumps(dict(env)))
        return await begin(command, env)

    monkeypatch.setattr(talk, "start", start)
    await talk.converse(plan)
    text = seen.read_text()
    assert "--window" in text and "--microphone" not in text
    assert "SDL_" not in environments[1]
    for value in SECRETS.values():
        assert value in environments[0]
        assert value not in text + environments[1] + "".join(commands) + repr(plan)


def test_missing_settings_are_named(folder: Path) -> None:
    kept = "MIKROBI_TALK_SPEECH_KEY"
    done = subprocess.run(
        [sys.executable, "-m", "tools.talk.talk"],
        cwd=ROOT,
        env=environment() | {kept: SECRETS[kept]},
        capture_output=True,
        text=True,
    )
    names = " ".join(name for name in (*live.SPEECH, *live.GATEWAY) if name != kept)
    assert done.returncode == 1
    assert f"Hiányzó környezeti változók: {names}" in done.stdout.splitlines()
    assert SECRETS[kept] not in done.stdout + done.stderr


@pytest.fixture
def owner(monkeypatch: pytest.MonkeyPatch, tmp_path: Path) -> list[talk.Plan]:
    """Settings are there, nothing is built, and the plans that would run are kept."""
    for name, value in SECRETS.items():
        monkeypatch.setenv(name, value)
    plans: list[talk.Plan] = []

    def converse(plan: talk.Plan) -> outcome.Session:
        plans.append(plan)
        return outcome.Session()

    monkeypatch.setattr(talk, "build", lambda: tmp_path / "sim")
    monkeypatch.setattr(talk, "converse", converse)
    # The real one would drop the loop that the plugin keeps for the tests after these.
    monkeypatch.setattr("asyncio.run", lambda session: session)
    monkeypatch.setattr(talk, "missing", lambda mode: [])
    monkeypatch.setattr("sys.stdin.isatty", lambda: True, raising=False)
    return plans


@pytest.mark.parametrize(
    "typed,starts", [("igen", True), ("", False), ("nem", False), ("i", False)]
)
def test_live_starts_only_after_a_typed_yes(
    typed: str,
    starts: bool,
    owner: list[talk.Plan],
    monkeypatch: pytest.MonkeyPatch,
    capsys: pytest.CaptureFixture[str],
) -> None:
    monkeypatch.setattr("builtins.input", lambda prompt: typed)
    assert talk.main([]) == (0 if starts else 1)
    said = capsys.readouterr().out
    for part in ("Azure Speech, felismerés", "gateway", "1 EUR, 15 perc, 10 forduló"):
        assert part in said
    assert not any(value in said for value in SECRETS.values())
    assert [("--microphone" in p.devices, p.providers) for p in owner] == [
        (True, "tools.talk.live:live")
    ] * starts


def test_live_needs_a_person(
    owner: list[talk.Plan], monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    monkeypatch.setattr("builtins.input", lambda prompt: "igen")
    monkeypatch.setattr("sys.stdin.isatty", lambda: False, raising=False)
    assert talk.main([]) == 1 and owner == []


def test_the_trial_run_needs_no_yes_and_opens_no_microphone(owner: list[talk.Plan]) -> None:
    assert talk.main(["--proba"]) == 0
    (plan,) = owner
    assert plan.devices == ("--window", "--speaker") and not plan.secrets
    assert plan.providers == "doubles"


def test_only_the_trial_run_takes_a_driver_and_only_the_dummy(
    owner: list[talk.Plan], monkeypatch: pytest.MonkeyPatch
) -> None:
    """With "disk" SDL would write what is played into a file and read the microphone from one."""
    monkeypatch.setattr("builtins.input", lambda prompt: "igen")
    monkeypatch.setenv("SDL_VIDEO_DRIVER", "dummy")
    monkeypatch.setenv("SDL_AUDIO_DRIVER", "disk")
    assert (talk.main([]), talk.main(["--proba"])) == (0, 0)
    live_plan, trial_plan = owner
    assert live_plan.drivers == {} and trial_plan.drivers == {"SDL_VIDEO_DRIVER": "dummy"}


def test_a_failure_comes_after_the_summary(
    owner: list[talk.Plan], monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    broken = outcome.Session(failure="Elromlott.")
    monkeypatch.setattr(talk, "converse", lambda plan: broken)
    assert talk.main(["--proba"]) == 1
    said = capsys.readouterr().out
    assert 0 < said.index("Összegzés") < said.index("Becsült költség") < said.index("Elromlott.")


def test_a_small_cost_is_not_shown_as_nothing() -> None:
    shown = [outcome.euro(value) for value in (0, 0.00016, 0.00099, 0.001, 0.0256)]
    under = "0,001 EUR alatt"
    assert shown == ["0,000 EUR", under, under, "0,001 EUR", "0,026 EUR"]


def test_an_unmetered_gateway_is_never_shown_as_free() -> None:
    assert "ismeretlen" in outcome.limits(True) and str(live.REQUESTS) in outcome.limits(True)
    counts = {"recognized_ms": 0, "synthesized_chars": 0}
    assert "modell     ismeretlen" in outcome.cost(counts | {"model_units": "unknown"})
    assert "modell     0,025 EUR" in outcome.cost(counts | {"model_units": 1_000})


def test_only_the_check(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    def never() -> Path:
        raise AssertionError("it only looks")

    monkeypatch.setattr(talk, "build", never)
    monkeypatch.setattr("shutil.which", lambda name: name)
    monkeypatch.setattr(talk, "git", lambda *args: b"")
    monkeypatch.setenv(VARIABLE, str(tmp_path))
    for name, value in SECRETS.items():
        monkeypatch.setenv(name, value)
    assert talk.main(["--ellenorzes"]) == 1
    assert ["klónozd" in sentence for sentence in talk.missing("--proba")] == [True]
    for part in (".git", ".venv/bin/ninja"):
        (tmp_path / part).mkdir(parents=True)
    assert talk.main(["--ellenorzes"]) == 0
    assert talk.main(["--elo"]) == 2


def test_sdl_is_verified_before_it_is_unpacked(sim: Build, tmp_path: Path) -> None:
    source = tmp_path / "SDL3-3.4.22"
    source.mkdir()
    (source / "LICENSE.txt").write_text("synthetic\n")
    packed = tmp_path / "packed.tar.gz"
    with tarfile.open(packed, "w:gz") as archive:
        archive.add(source, source.name)
    digest = sha256(packed.read_bytes()).hexdigest()
    good, bad = tmp_path / "good", tmp_path / "bad"
    good.mkdir()
    bad.mkdir()
    unpacked = talk.fetch(packed.as_uri(), digest, good)
    assert (unpacked / "LICENSE.txt").read_text() == "synthetic\n"
    with pytest.raises(talk.Stop, match="ellenőrző összege"):
        talk.fetch(packed.as_uri(), talk.SDL_SHA256, bad)
    assert [path.name for path in bad.iterdir()] == ["source.tar.gz"]
    with pytest.raises(talk.Stop, match="letöltése"):
        talk.fetch((tmp_path / "absent.tar.gz").as_uri(), digest, bad)
    ledger = (sim.tree / "docs/provenance/firmware.toml").read_text()
    assert f'version = "3.4.22"\nsha256 = "{talk.SDL_SHA256}"' in ledger
