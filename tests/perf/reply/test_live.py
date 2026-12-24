"""No flag, no cap, no provider. Nothing here opens a socket."""

import asyncio
import json
from collections.abc import Mapping
from pathlib import Path
from typing import Any

import pytest
from aiohttp import ClientSession

from mikrobi.providers.gateway.stream import ATTEMPT_UNITS
from tests.harness.clock import Clock
from tests.perf.reply.bench import candidate, requests
from tools.bench.reply import __main__ as cli
from tools.bench.reply import live, parts, turn
from tools.bench.reply.config import HERE, load_requests
from tools.bench.reply.live import ENDPOINT, KEY, LiveRefused, Permit, authorize
from tools.bench.reply.parts import ScriptedPool
from tools.bench.reply.turn import Budget, drive, run_candidate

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
        (True, ATTEMPT_UNITS, READY),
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

    async def compare(*args: object) -> None:
        order.append("compare")

    monkeypatch.setattr(cli, "compare", compare)
    cli.main([], {}, lambda: order.append("block"))
    assert order == ["block", "compare"]


class Provider:
    """The live code path up to the HTTP request, which a double answers in virtual time."""

    def __init__(self, patch: pytest.MonkeyPatch) -> None:
        self.sent: list[dict[str, Any]] = []
        self.fault = ""
        self.good = 0  # Requests answered properly before the fault.
        clock = Clock()
        pool = ScriptedPool(clock)
        compare, event = cli.compare, parts._event

        async def driven(*args: Any) -> None:
            await drive(clock, compare(*args))

        async def post(session: ClientSession, url: str, **options: Any) -> Any:
            self.sent.append({"url": url, **options})
            if self._faulty("unreachable"):
                raise OSError
            response = await pool.post(url, **options)
            if self._faulty("refused"):
                response.status = 401
            return response

        def reported(**fields: Any) -> bytes:
            if "usage" in fields and self._faulty("missing"):
                return b""
            total = 50_000 if self._faulty("above") else ATTEMPT_UNITS
            if "usage" in fields and (self._faulty("above") or self._faulty("reserve")):
                fields["usage"] = {"total_tokens": total}
            return event(**fields)

        patch.setattr(cli, "compare", driven)
        patch.setattr(cli, "WallClock", lambda: clock)
        patch.setattr(parts, "ScriptedPool", lambda clock: pool)
        patch.setattr(parts, "_event", reported)
        patch.setattr(ClientSession, "post", post)

    def _faulty(self, fault: str) -> bool:
        return self.fault == fault and len(self.sent) > self.good


@pytest.fixture
def provider(monkeypatch: pytest.MonkeyPatch) -> Provider:
    return Provider(monkeypatch)


def _run(cap: int, *arguments: str) -> int:
    flags = ["--owner-approved-live", "--spend-cap-units", str(cap)]
    return cli.main([*flags, *arguments], READY, lambda: pytest.fail("blocked"))


@pytest.mark.parametrize("fault", ["missing", "above", "reserve", "refused", "unreachable"])
@pytest.mark.parametrize("good", [0, 40])
def test_the_run_ends_at_the_first_attempt_without_accepted_usage(
    fault: str, good: int, provider: Provider, capsys: pytest.CaptureFixture[str]
) -> None:
    provider.fault, provider.good = fault, good
    assert _run(1 << 30, "--repeats", "2") == 4
    assert len(provider.sent) == good + 1  # Nothing for any other candidate either.
    result = json.loads(capsys.readouterr().out)
    assert result["stopped_without_usage"] == 1
    sent = [c["usage"]["model_requests"] for c in result["candidates"].values()]
    assert sum(sent) == good + (fault != "unreachable")
    assert sum(1 for count in sent if count) == (2 if good else int(fault != "unreachable"))


def test_the_last_attempt_without_usage_is_reported_too(
    provider: Provider, capsys: pytest.CaptureFixture[str]
) -> None:
    assert _run(1 << 30, "--repeats", "1", "--only", "reference") == 0
    provider.good, provider.fault = 2 * len(provider.sent) - 1, "missing"
    capsys.readouterr()
    assert _run(1 << 30, "--repeats", "1", "--only", "reference") == 4
    quality = json.loads(capsys.readouterr().out)["candidates"]["reference"]["quality"]
    assert quality["attempts"] == quality["planned"] and quality["failed"] == 0
    assert (quality["without_usage"], quality["qualified"]) == (1, 0)


def test_only_the_candidate_that_stopped_the_run_is_blamed(
    provider: Provider, capsys: pytest.CaptureFixture[str]
) -> None:
    provider.fault, provider.good = "missing", 40
    assert _run(1 << 30, "--repeats", "1", "--only", "combined") == 4
    candidates = json.loads(capsys.readouterr().out)["candidates"]
    blamed = {name: c["quality"]["without_usage"] for name, c in candidates.items()}
    assert blamed == {"reference": 0, "combined": 1}
    assert candidates["reference"]["quality"]["qualified"] == 1


def test_connecting_turns_of_both_kinds_share_one_report(
    provider: Provider, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    """Every send fails after a paid reply, so every turn connects, with an action or without."""
    monkeypatch.setattr(cli, "load_candidates", lambda path: [candidate(send=251_000)])
    monkeypatch.setattr(cli, "load_requests", lambda: requests(1, 2, 16))
    assert _run(1 << 30, "--repeats", "1") == 0
    summary = json.loads(capsys.readouterr().out)["candidates"]["reference"]
    assert len(provider.sent) == 3 and list(summary["reports"]) == ["cold"]
    assert not summary["rejected"]
    spans = summary["bench_spans"]["cold"]
    assert spans["dispatch_to_tool_proposal"]["attempts"] == 2
    assert spans["last_text_to_stream_end"]["attempts"] == 1


def test_the_cap_holds_over_all_candidates(
    provider: Provider, capsys: pytest.CaptureFixture[str]
) -> None:
    cap = 14 * ATTEMPT_UNITS  # Enough for every candidate to get its turn.
    assert _run(cap, "--repeats", "20") == 3
    output = capsys.readouterr().out
    result = json.loads(output)
    candidates = result["candidates"].values()
    units = [c["usage"]["model_units"] for c in candidates]
    assert cap - ATTEMPT_UNITS - 1 < sum(units) <= cap and result["stopped_without_usage"] == 0
    assert len(provider.sent) == sum(c["usage"]["model_requests"] for c in candidates)
    # Seven candidates take turns, so none is a whole repeat ahead of another.
    attempts = [c["quality"]["attempts"] for c in candidates]
    assert max(attempts) - min(attempts) <= 32 and min(attempts) > 0
    assert {s["url"] for s in provider.sent} == {READY[ENDPOINT]}
    assert READY[KEY] not in output


def test_the_smallest_cap_covers_one_attempt(
    provider: Provider, capsys: pytest.CaptureFixture[str]
) -> None:
    assert _run(ATTEMPT_UNITS + 1) == 3
    assert len(provider.sent) == 1


def test_connecting_turns_and_injected_stages_stay_apart(
    provider: Provider, capsys: pytest.CaptureFixture[str]
) -> None:
    assert _run(1 << 30, "--repeats", "3", "--only", "reference") == 0
    result = json.loads(capsys.readouterr().out)
    assert result["delays"] == "model measured, all others injected"
    assert result["model_units"] == "reported by the gateway"
    summary = result["candidates"]["reference"]
    cohorts = {path: list(report["pooled"]) for path, report in summary["reports"].items()}
    assert cohorts == {
        "ordinary": ["warm/voice"],
        "tool": ["tool/voice"],
        "fast_path": ["warm/voice"],
        "cold": ["cold/voice"],
    }
    # One new connection per repeat, and the other paths lack exactly those.
    attempts = {p: r["last_voice_to_socket_write"] for p, r in summary["bench_spans"].items()}
    assert {path: row["attempts"] for path, row in attempts.items()} == {
        "ordinary": 51, "tool": 36, "fast_path": 6, "cold": 3,
    }  # fmt: skip
    # The first request of the corpus asks for an action, so its model stage is the proposal.
    proposals = summary["bench_spans"]["cold"]["dispatch_to_tool_proposal"]
    assert proposals["valid_not_failed"] == 3 and proposals["median_us"] > 0
    sources = summary["sources"]
    assert sources["cold"]["dispatch_to_tool_proposal"] == "measured"
    assert sources["ordinary"]["dispatch_to_model_text"] == "measured"
    assert sources["ordinary"]["synthesis_to_pcm"] == "injected"
    assert sources["ordinary"]["last_voice_to_socket_write"] == "mixed"
    assert set(sources["fast_path"].values()) == {"injected"}


def test_a_direct_answer_opens_no_connection(
    provider: Provider, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    """The first model turn is the connecting one, also behind a direct answer."""
    monkeypatch.setattr(cli, "load_requests", lambda: requests(6, 16, 18))
    assert _run(1 << 30, "--repeats", "1", "--only", "reference") == 0
    reports = json.loads(capsys.readouterr().out)["candidates"]["reference"]["bench_spans"]
    attempts = {p: r["last_voice_to_socket_write"]["attempts"] for p, r in reports.items()}
    assert attempts == {"fast_path": 1, "cold": 1, "ordinary": 1}


def test_a_real_model_name_needs_its_own_delays_entry(
    provider: Provider, tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    """The steps of the README."""
    text = (HERE / "candidates.json").read_text(encoding="utf-8")
    path = tmp_path / "candidates.json"
    path.write_text(text.replace('"reference-sonnet"', '"vendor/real-1"'), encoding="utf-8")
    assert _run(CAP, "--candidates", str(path), "--only", "reference") == 3
    assert {s["json"]["model"] for s in provider.sent} == {"vendor/real-1"}


def test_budget_above_the_cap_is_refused(opened: list[str]) -> None:
    permit = Permit(True, CAP, READY[ENDPOINT], READY[KEY])
    asked = load_requests()
    work = run_candidate(
        candidate(), cli.plan(asked, 1, 1), asked, Clock(), Budget(CAP + 1), [], permit
    )
    with pytest.raises(LiveRefused):
        asyncio.run(work)
    assert not opened


async def _tick() -> int:
    clock = turn.WallClock()
    before = clock.now
    await clock.delay(1)
    return clock.now - before


def test_wall_clock_moves_forward() -> None:
    assert asyncio.run(_tick()) >= 1
