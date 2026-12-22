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
from collections.abc import Mapping, Sequence
from contextlib import suppress
from hashlib import sha256
from pathlib import Path

import pytest

from tests.integration.interop.check_gate import fake
from tests.integration.interop.firmware import ROOT, VARIABLE, Build, environment
from tools.talk import live, talk

SECRETS = {
    "MIKROBI_TALK_SPEECH_KEY": "syntheticSpeechKey",
    "MIKROBI_TALK_SPEECH_REGION": "synthregion",
    "MIKROBI_TALK_GATEWAY_URL": "https://gateway.invalid/v1",
    "MIKROBI_TALK_GATEWAY_KEY": "synthetic-gateway-key",
    "MIKROBI_TALK_GATEWAY_MODEL": "synthetic-model",
}
CAPPED = "tests.evidence.w1-dialogue.doubles:capped"
# Longer than a test, so that only the launcher can end it.
ENDLESS = ("wait online", "talk c3", "wait playing", "sleep 60000", "quit")
HOLD = """
import asyncio, sys
from pathlib import Path
from tools.talk import talk
plan = talk.Plan(Path(sys.argv[1]), "doubles", (), tuple(sys.argv[2].split(",")))
print(talk.summary(asyncio.run(talk.converse(plan)), False))
"""


@pytest.fixture(autouse=True)
def folder(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> Path:
    """Where every private directory of a run is made. It has to be empty again."""
    private = tmp_path / "private"
    private.mkdir()
    monkeypatch.setattr("tempfile.tempdir", str(private))
    return private


def processes(folder: Path) -> list[int]:
    """What has a file or its temporary directory in this folder: servers and robots."""
    if sys.platform == "linux":
        found = []
        for entry in Path("/proc").glob("[0-9]*"):
            with suppress(OSError):
                said = (entry / "cmdline").read_bytes() + (entry / "environ").read_bytes()
                if os.fsencode(folder) in said:
                    found.append(int(entry.name))
        return found
    shown = subprocess.run(["ps", "-axEww", "-o", "pid=,command="], capture_output=True, text=True)
    lines = [line.split(maxsplit=1) for line in shown.stdout.splitlines()]
    return [int(pid) for pid, *rest in lines if rest and str(folder) in rest[0]]


def gone(folder: Path, within_s: float = 20) -> bool:
    until = time.monotonic() + within_s
    while processes(folder) and time.monotonic() < until:
        time.sleep(0.1)
    return not processes(folder)


def private_files(folder: Path) -> list[Path]:
    """Secrets and keys. The clips and an empty directory are not private."""
    return [path for path in folder.rglob("*") if path.name in ("server.key", "ca.crt", "h1d1")]


@pytest.mark.asyncio
async def test_the_trial_run_ends_by_itself(sim: Build, folder: Path) -> None:
    session = await talk.converse(talk.Plan(sim.sim, "doubles", (), talk.PROBA))
    said = talk.summary(session, False)
    assert said.startswith("Kiléptél.")
    assert "teljes forduló: 3, üres: 0, megszakítás: 2, hibás: 0" in said
    assert "0 EUR (helyi dublőrök)" in said and "első hang: középen" in said
    assert "A szem követte" in said
    assert gone(folder, 0) and not list(folder.iterdir())


@pytest.mark.asyncio
async def test_a_limit_ends_the_run(
    sim: Build, folder: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    session = await talk.converse(talk.Plan(sim.sim, CAPPED, (), ENDLESS))
    assert "Elfogyott a keret" in capsys.readouterr().out
    said = talk.summary(session, True)
    assert said.startswith("A keret elfogyott.")
    assert "teljes forduló: 1" in said, "the last turn was cut"
    assert "felismerés 0,010 EUR" in said and "szintézis  0,016 EUR" in said
    assert "modell     ismeretlen" in said and "nélkül 0,026 EUR" in said
    assert gone(folder, 0) and not list(folder.iterdir())


@pytest.mark.asyncio
async def test_the_length_ends_the_run_too(
    sim: Build, folder: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    steps = ("wait online", "sleep 60000")
    plan = talk.Plan(sim.sim, "doubles", (), steps, length_s=1)
    session = await talk.converse(plan)
    assert session.ended == "A keret elfogyott."
    assert gone(folder, 0) and not list(folder.iterdir())


@pytest.mark.asyncio
async def test_a_killed_server_leaves_nothing(
    sim: Build, folder: Path, monkeypatch: pytest.MonkeyPatch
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
    with pytest.raises(talk.Stop, match="váratlanul leállt"):
        await talk.converse(talk.Plan(sim.sim, "doubles", (), ENDLESS))
    assert gone(folder, 0) and not list(folder.iterdir())


def test_a_robot_that_never_connects_ends_with_its_launcher(tmp_path: Path) -> None:
    """It has no event to print, so a broken pipe cannot end it."""
    waiting = fake(tmp_path, "trap 'echo asked; exit 0' TERM; while :; do sleep 0.1; done")
    tied = ["/bin/sh", "-c", talk.TIED, "robot", str(waiting)]
    shell = subprocess.Popen(tied, stdin=subprocess.PIPE, stdout=subprocess.PIPE)
    with pytest.raises(subprocess.TimeoutExpired):
        shell.wait(0.5)
    said, _ = shell.communicate(timeout=10)  # It closes stdin.
    assert (shell.returncode, said) == (0, b"asked\n")


@pytest.mark.parametrize("number", [signal.SIGINT, signal.SIGTERM, signal.SIGKILL])
def test_the_end_of_the_launcher_ends_all(sim: Build, folder: Path, number: int) -> None:
    launcher = subprocess.Popen(
        [sys.executable, "-c", HOLD, str(sim.sim), ",".join(ENDLESS)],
        cwd=ROOT,
        env=environment() | {"TMPDIR": str(folder)},
        stdout=subprocess.PIPE,
        text=True,
        start_new_session=True,
    )
    until = time.monotonic() + 30
    while not list(folder.rglob("scenario.txt")) or len(processes(folder)) < 3:
        assert launcher.poll() is None and time.monotonic() < until
        time.sleep(0.1)
    launcher.send_signal(number)
    said, _ = launcher.communicate(timeout=40)
    assert gone(folder)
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

    def converse(plan: talk.Plan) -> talk.Session:
        plans.append(plan)
        return talk.Session()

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


def test_an_unmetered_gateway_is_never_shown_as_free() -> None:
    assert "ismeretlen" in talk.limits(True) and str(live.REQUESTS) in talk.limits(True)
    counts = {"recognized_ms": 0, "synthesized_chars": 0}
    assert "modell     ismeretlen" in talk.cost(counts | {"model_units": "unknown"})
    assert "modell     0,025 EUR" in talk.cost(counts | {"model_units": 1_000})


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
