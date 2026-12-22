"""The qualification fails, for the intended reason, on each hook or socket that misbehaves."""

import asyncio
import re
from collections.abc import Callable
from dataclasses import replace

import pytest

import mikrobi.sessions.core.session as session_module
import mikrobi.sessions.core.writer as writer_module
from mikrobi.providers.cancel.report import Report
from mikrobi.sessions.core.ports import Frame
from tests.sv_006.test_session import Peer
from tests.sv_054.scenario import Case, Fault, World, cuts_itself, judge
from tests.sv_054.test_cooperative import ALL, CONTAINED

STAGES = {"asr": "final", "model": "body", "tts": "body"}
SLOW = [
    "{} dispatch after 170000 us",
    "{} worker exit after 180000 us",
    "{} hook claimed its dispatch too early",
]
EARLY = ["{} hook claimed its dispatch too early"]
UNMARKED = ["{} dispatch marker never happened"]
FOREVER = ["local quiescence never happened"]
STALE = ["1 stale publications"]
EXPECTED = {
    Fault.BLOCKS: ["abort step blocked the loop for 40000 us"],
    Fault.DEFERS: EARLY,
    Fault.SLOW: SLOW,
    Fault.LIES: EARLY,
    Fault.RAISES: UNMARKED,
    Fault.UNREGISTERED: UNMARKED,
    Fault.DETACHES: ["local quiescence after 369000 us"],
    Fault.RETRIES: ["local quiescence after 771000 us"],
    Fault.JOB: FOREVER,
    Fault.THREAD: FOREVER,
    Fault.PREWARMED: FOREVER,
    Fault.CHILD: FOREVER,
    Fault.WOKEN: FOREVER,
    Fault.LOOKUP: FOREVER,
    Fault.BYPASS: FOREVER,
    Fault.UNOWNED: FOREVER,
    Fault.RESOLVER: FOREVER,
    Fault.ASTRAY: FOREVER,
    # The gateway's own limit fails the turn from inside its work, so that cancel already
    # ends the first of the four awaits.
    Fault.CLEANUP: ["turn join after 1[12]0000 us"],
    Fault.LATE_RESULT: STALE,
    Fault.LATE_FRAME: STALE,
}


@pytest.mark.parametrize("trigger", ["peer", "provider"])
@pytest.mark.parametrize("fault", Fault, ids=lambda fault: fault.name)
@pytest.mark.parametrize("provider", STAGES)
def test_faulty_hook_fails(provider: str, fault: Fault, trigger: str) -> None:
    # The other two adapters behave, and the report must blame none of them. If the
    # turn aborts itself, it has only the one provider whose limit expires.
    own = trigger == "provider"
    stalls = ((provider, STAGES[provider]),) if own else ALL.stages
    case = Case(stalls, trigger=trigger, faulty=provider, fault=fault)
    report, world, _ = judge(case)
    # The late result really got past the fence. It was not merely attempted.
    assert world.heard == (["késő"] if fault is Fault.LATE_RESULT else [])
    if cuts_itself(case):
        assert not report.failures and report.stops[0].dispatched_us == 0
        return
    expected = [line.replace("{}", provider) for line in EXPECTED[fault]]
    if fault is Fault.SLOW and provider == "model":
        # The service job that waits for the connection loss is counted as well.
        expected.insert(0, "local quiescence after 210000 us")
    assert len(report.failures) == len(expected), report.failures
    for line, found in zip(expected, report.failures, strict=True):
        assert re.fullmatch(line, found), report.failures


@pytest.mark.parametrize("trigger", ["peer", "provider"])
@pytest.mark.parametrize("provider", STAGES)
def test_unwitnessed_hook_fails(provider: str, trigger: str) -> None:
    """A provider that left a marker cannot pass on the word of its hook."""
    stalls = ((provider, STAGES[provider]),)
    report, _, _ = judge(Case(stalls, trigger=trigger, unwitnessed=provider))
    assert report.failures == (
        f"{provider} dispatch never happened",
        f"{provider} worker exit never happened",
    )


@pytest.mark.parametrize("stage", ["worker-begin", "worker-write", "worker-final"])
def test_speech_child_that_stays_fails(stage: str) -> None:
    report, _, _ = judge(Case((("asr", stage),), exit_us=2_000_000))
    assert report.failures == (
        "turn join never happened",
        "local quiescence never happened",
        "asr worker exit never happened",
    )


@pytest.mark.parametrize("case", [ALL, CONTAINED], ids=["loop", "worker"])
def test_three_cleanup_awaits_fail(case: Case) -> None:
    """One more than the session allows. `test_two_cleanup_awaits_fit` is the other side."""
    report, _, _ = judge(replace(case, cleanups=3))
    assert report.failures == ("turn join after 110000 us",)


@pytest.mark.parametrize("case", [ALL, CONTAINED], ids=["loop", "worker"])
def test_later_cleanup_cutoff_fails(monkeypatch: pytest.MonkeyPatch, case: Case) -> None:
    """Regression for CLEANUP_CUTOFF_US: with the former 30 ms two allowed awaits are late."""
    monkeypatch.setattr(session_module, "CLEANUP_CUTOFF_US", 30_000)
    report, _, _ = judge(replace(case, cleanups=2))
    assert report.failures == ("turn join after 110000 us",)


@pytest.mark.parametrize("blocked", ["drain", "control", "ack"])
@pytest.mark.parametrize(
    ("cutoff", "failures"),
    [
        (
            80_000,
            (
                "control write or transport abort after 110000 us",
                "blocked write end after 120000 us",
            ),
        ),
        (70_000, ("blocked write end after 110000 us",)),
    ],
)
def test_later_write_cutoff_fails(
    monkeypatch: pytest.MonkeyPatch, blocked: str, cutoff: int, failures: tuple[str, ...]
) -> None:
    """Regression for CUTOFF_US: 80 ms was too late, and 70 ms still leaves a blocked write.

    A turn with a worker, as in production, depends on this cutoff alone. A loaded turn whose
    recognizer runs on the loop is covered twice: its cleanup limit closes the socket first,
    so there the same break does no harm.
    """
    for module in (writer_module, session_module):
        monkeypatch.setattr(module, "CUTOFF_US", cutoff)
    report, _, _ = judge(replace(CONTAINED, blocked=blocked))
    assert report.failures == failures
    report, _, _ = judge(replace(ALL, blocked=blocked))
    assert not report.failures and report.settled_us == 50_000


class Deaf(Peer):
    """The reader notices the abort only after `lag` seconds, or never."""

    def __init__(self, lag: float | None = None) -> None:
        super().__init__()
        self._lag = lag

    def abort(self, code: int) -> None:
        self.closed.append(code)
        self.drained.set()
        self.ready.set()
        if self._lag is not None:
            asyncio.get_running_loop().call_later(self._lag, self.leave)

    def leave(self) -> None:
        self.incoming.put_nowait(None)


class Stubborn(Peer):
    """A blocked write that ends neither with the transport nor with its task."""

    def __init__(self) -> None:
        super().__init__()
        self.freed = asyncio.Event()

    async def send(
        self, frame: Frame, allowed: Callable[[], bool], committed: Callable[[], None]
    ) -> None:
        while not self.freed.is_set():
            try:
                await self.freed.wait()
            except asyncio.CancelledError:
                continue
        raise ConnectionError


@pytest.mark.parametrize(("stage", "settled"), [("begin", 50_000), ("worker-begin", 90_000)])
def test_write_that_ignores_the_abort_fails(stage: str, settled: int) -> None:
    """Whichever limit aborts the transport, the cleanup's or the writer's."""
    peer = Stubborn()
    report, _, _ = judge(Case((("asr", stage),), "ack"), peer=peer, after=peer.freed.set)
    assert report.settled_us == settled
    assert report.failures == ("blocked write end never happened", "aborted socket never released")


def test_reader_that_outlives_the_abort_fails() -> None:
    """With a worker the write cutoff aborts at 90 ms, so the lag of 0.8 s counts from there."""
    case, peer = replace(CONTAINED, blocked="ack"), Deaf()
    report, _, _ = judge(case, peer=peer, after=peer.leave)
    assert report.failures == ("aborted socket never released",)
    report, _, _ = judge(case, peer=Deaf(0.8))
    assert report.failures == ("aborted socket released after 830000 us",)


@pytest.mark.parametrize("early", ["turn", "socket"])
def test_turn_that_is_already_aborted_is_refused(
    monkeypatch: pytest.MonkeyPatch, early: str
) -> None:
    """Otherwise a provider that takes forever would look long finished."""
    measure = World.measure

    async def late(world: World) -> Report:
        if early == "turn":
            world.session._fail(world.fence)
        else:
            world.probe.abort(1011)
        await world.clock.delay(300_000)
        return await measure(world)

    monkeypatch.setattr(World, "measure", late)
    peer = Deaf()  # Its session does not see the loss of the socket.
    with pytest.raises(ExceptionGroup) as raised:
        judge(
            Case((("model", "body"),), faulty="model", fault=Fault.SLOW),
            peer=peer,
            after=peer.leave,
        )
    assert raised.group_contains(RuntimeError, match="^the turn is already aborted$")


def test_request_cut_well_before_its_turn_fails(monkeypatch: pytest.MonkeyPatch) -> None:
    """An adapter may cut its request first, but in the same step as it fails the turn."""

    async def early(world: World) -> Report:
        world.trails["asr"].cut()
        world.loop.call_later(0.05, world.session._fail, world.fence)
        return await world.probe.measure(world.session, world.trails)

    monkeypatch.setattr(World, "measure", early)
    report, _, _ = judge(Case((("asr", "final"),)))
    [failure] = report.failures
    assert re.fullmatch("asr dispatch [5-7][0-9]000 us before the receipt", failure)
