"""No flag, no cap, no provider. Nothing here opens a socket."""

import asyncio
from collections.abc import Mapping
from typing import Any

import pytest
from aiohttp import ClientSession

from mikrobi.providers.gateway.stream import ATTEMPT_UNITS
from tests.harness.clock import Clock
from tests.perf.reply.bench import candidate, requests
from tools.bench.reply import __main__ as cli
from tools.bench.reply import live, turn
from tools.bench.reply.live import ENDPOINT, KEY, LiveRefused, Permit, authorize
from tools.bench.reply.parts import ScriptedPool
from tools.bench.reply.turn import Budget, Observed, drive, run_candidate

READY = {ENDPOINT: "https://gateway.invalid/chat", KEY: "synthetic-key"}
CAP = 3 * ATTEMPT_UNITS


@pytest.fixture
def opened(monkeypatch: pytest.MonkeyPatch) -> list[str]:
    """Record every attempt to open the real gateway or its HTTP pool."""
    calls: list[str] = []

    def refuse(name: str) -> Any:
        def called(*args: object, **kwargs: object) -> None:
            calls.append(name)
            raise AssertionError(name)

        return called

    monkeypatch.setattr(live, "open_gateway", refuse("gateway"))
    monkeypatch.setattr(ClientSession, "__init__", refuse("pool"))
    return calls


@pytest.mark.parametrize(
    ("approved", "cap", "environ"),
    [
        (True, None, READY),
        (False, CAP, READY),
        (True, 0, READY),
        (True, -CAP, READY),
        (True, ATTEMPT_UNITS - 1, READY),
        (True, CAP, {}),
        (True, CAP, {ENDPOINT: READY[ENDPOINT]}),
        (True, CAP, READY | {ENDPOINT: "http://gateway.invalid/chat"}),
    ],
)
def test_live_needs_flag_cap_and_credentials(
    approved: bool, cap: int | None, environ: Mapping[str, str]
) -> None:
    with pytest.raises(LiveRefused) as refused:
        authorize(owner_approved=approved, cap_units=cap, environ=environ)
    assert READY[KEY] not in str(refused.value) and refused.value.__context__ is None


@pytest.mark.parametrize("approved", [False, 1, "yes", None])
def test_a_permit_cannot_be_made_without_the_flag(approved: Any) -> None:
    with pytest.raises(LiveRefused):
        Permit(approved, CAP, READY[ENDPOINT], READY[KEY])


@pytest.mark.parametrize("cap", [True, 1e9, None, "99999"])
def test_a_permit_cannot_be_made_without_a_cap(cap: Any) -> None:
    with pytest.raises(LiveRefused):
        Permit(True, cap, READY[ENDPOINT], READY[KEY])


def test_credentials_alone_leave_the_run_offline(
    opened: list[str], capsys: pytest.CaptureFixture[str]
) -> None:
    order: list[str] = []
    assert authorize(owner_approved=False, cap_units=None, environ=READY) is None
    code = cli.main(["--repeats", "1", "--only", "reference"], READY, lambda: order.append("block"))
    assert code == 0 and order == ["block"] and not opened
    assert '"live_model": 0' in capsys.readouterr().out


@pytest.mark.parametrize(
    "arguments",
    [
        ["--owner-approved-live"],
        ["--spend-cap-units", str(CAP)],
        ["--owner-approved-live", "--spend-cap-units", "0"],
        ["--owner-approved-live", "--spend-cap-units", "1"],
    ],
)
def test_half_a_permission_runs_nothing(
    arguments: list[str],
    opened: list[str],
    monkeypatch: pytest.MonkeyPatch,
    capsys: pytest.CaptureFixture[str],
) -> None:
    monkeypatch.setattr(cli, "compare", lambda *args: pytest.fail("the comparison started"))
    assert cli.main(arguments, READY, lambda: None) == 2
    captured = capsys.readouterr()
    assert "live access needs" in captured.err and not captured.out and not opened


def test_abbreviated_flags_are_refused(opened: list[str]) -> None:
    with pytest.raises(SystemExit):
        cli.main(["--owner", "--spend", str(CAP)], READY, lambda: None)
    assert not opened


def test_offline_blocks_the_network_before_the_first_turn(monkeypatch: pytest.MonkeyPatch) -> None:
    order: list[str] = []

    async def compare(*args: object) -> dict[str, object]:
        order.append("compare")
        return {}

    monkeypatch.setattr(cli, "compare", compare)
    cli.main([], {}, lambda: order.append("block"))
    assert order == ["block", "compare"]


def _live(
    patch: pytest.MonkeyPatch, budget: Budget, permit: Permit, *models: str
) -> tuple[list[list[Observed]], list[dict[str, Any]]]:
    """The live code path up to the HTTP request, which a double answers in virtual time."""
    clock = Clock()
    pool = ScriptedPool(clock)
    sent: list[dict[str, Any]] = []

    async def post(session: ClientSession, url: str, **options: Any) -> Any:
        sent.append({"url": url, **options})
        return await pool.post(url, **options)

    patch.setattr(ClientSession, "post", post)
    asked = requests(16, 18)
    attempts = cli.plan(asked, 100, 1)

    async def both() -> list[list[Observed]]:
        return [
            await run_candidate(candidate(m), attempts, asked, clock, budget, permit, pool)
            for m in models
        ]

    with asyncio.Runner(loop_factory=asyncio.new_event_loop) as runner:
        return runner.run(drive(clock, both())), sent


def test_the_cap_holds_over_all_candidates(monkeypatch: pytest.MonkeyPatch) -> None:
    permit = Permit(True, CAP, READY[ENDPOINT], READY[KEY])
    budget = Budget(permit.cap_units)
    runs, sent = _live(monkeypatch, budget, permit, "reference", "model-low-latency")
    assert 1 < len(runs[0]) < 200 and not runs[1]  # The first one used up what it could.
    assert len(sent) == len(runs[0])
    assert 0 <= budget.left < ATTEMPT_UNITS
    assert {s["json"]["model"] for s in sent} == {candidate().model}
    assert {s["url"] for s in sent} == {READY[ENDPOINT]}
    assert READY[KEY] not in repr(permit) + repr(runs)


def test_cli_hands_one_capped_budget_to_every_candidate(
    monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    seen: list[tuple[Budget, int, bool]] = []

    async def record(*args: Any) -> list[Observed]:
        _, _, _, clock, budget, permit = args
        seen.append((budget, budget.left, isinstance(clock, turn.WallClock)))
        assert permit.cap_units == CAP
        budget.left -= ATTEMPT_UNITS
        return []

    monkeypatch.setattr(cli, "run_candidate", record)
    flags = ["--owner-approved-live", "--spend-cap-units", str(CAP), "--only", "pooled-tts"]
    blocked: list[str] = []
    # Nothing ran, so the result is incomplete.
    assert cli.main(flags, READY, lambda: blocked.append("block")) == 3
    assert not blocked and len({id(budget) for budget, _, _ in seen}) == 1
    assert [(left, wall) for _, left, wall in seen] == [(CAP, True), (CAP - ATTEMPT_UNITS, True)]
    output = capsys.readouterr().out
    assert '"live_model": 1' in output and READY[KEY] not in output


def test_budget_above_the_cap_is_refused(
    opened: list[str], monkeypatch: pytest.MonkeyPatch
) -> None:
    permit = Permit(True, CAP, READY[ENDPOINT], READY[KEY])
    with pytest.raises(LiveRefused):
        _live(monkeypatch, Budget(CAP + 1), permit, "reference")
    assert not opened


async def _tick() -> int:
    clock = turn.WallClock()
    before = clock.now
    await clock.delay(1)
    return clock.now - before


def test_wall_clock_moves_forward() -> None:
    assert asyncio.run(_tick()) >= 1
