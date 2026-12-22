"""One device script, independent of the transport and the server under test."""

import asyncio
from dataclasses import replace

from tests.harness.clock import settle, virtual_only
from tests.harness.contracts import Port, ServerSide
from tests.harness.fixtures import Run
from tests.harness.observe import Observation, ObservedPort
from tests.harness.reference import Reference
from tests.harness.transport import Peer, duplex, encode
from tests.pr_005.model import MANDATORY
from tests.pr_005.roles import Device

STOP_BUDGET_US = 100_000


async def listen(peer: Peer, run: Run) -> None:
    work = peer.view.high + 1  # A local capture token that is never used again (FEN-6).
    await peer.act("listen", mode="auto", pre=0, work=work)
    peer.trace.mark("device_listen_started")
    frame = run.vectors.packets["up"][16:].hex()
    await peer.act("frame", valid=320, payload=frame, work=work)
    peer.trace.mark("device_first_uplink_write")
    await peer.act("stop", reason="stop", work=work)


async def playback(peer: Peer, run: Run) -> None:
    trace = peer.trace
    while True:
        m = await peer.read()
        match m["type"]:
            case "media":
                if "device_first_downlink_accepted" not in trace.device:
                    trace.mark("device_first_downlink_accepted")
            case "media_end":
                for _ in range(m["packets"]):
                    await run.clock.delay(20_000)
                    await peer.act(
                        "render",
                        sid=peer.model.sid,
                        turn=m["turn"],
                        stream=m["stream"],
                        report=False,
                    )
                trace.mark("device_playback_drained")
            case "turn_end":
                trace.outcome = m["outcome"]
                return
            case "cancel":
                trace.outcome = {"timeout": "expired", "backpressure": "busy"}[m["reason"]]
                return
            case "cancelled":
                trace.outcome = "cancelled"
                return


async def followup(peer: Peer, run: Run, watch: Observation) -> None:
    """FEN-1/6. Keep reading until all old provider deadlines pass, then reuse the sid."""
    quiet = asyncio.create_task(peer.port.receive())
    try:
        await run.clock.delay(
            max(STOP_BUDGET_US, run.asr.latency + run.model.latency + run.tts.latency) + 1
        )
        assert not quiet.done(), "FEN-1: traffic during quiet period"
    finally:
        quiet.cancel()
        await asyncio.gather(quiet, return_exceptions=True)
    assert not run.ha.attempts and not run.storage.attempts, "FEN-1: retired effect"
    assert "server_abort_local_work_stopped" in run.trace.server, (
        "FEN-7: stop budget exceeded (FEN-6: missing stop)"
    )
    run.next_turn()
    peer.trace = watch.trace = run.followup
    watch.fenced = False
    await listen(peer, run)
    await playback(peer, run)
    assert run.followup.outcome == "ok", "TRN-2: follow-up failed"


async def stall(run: Run, watch: Observation) -> None:
    """Hold media until a cancel attempt, with a fallback beyond the 250 ms limit."""
    deadline = asyncio.create_task(run.clock.delay(300_000))
    released = asyncio.create_task(watch.down.ready.wait())
    try:
        await asyncio.wait((deadline, released), return_when=asyncio.FIRST_COMPLETED)
    finally:
        watch.down.ready.set()
        deadline.cancel()
        released.cancel()
        await asyncio.gather(deadline, released, return_exceptions=True)


async def drive(port: Port, run: Run, watch: Observation) -> None:
    """Pre: upgraded sim socket. Post: observe peer EOF, including after goodbye."""
    device = Device((20,), (20,))
    device.offer.update(board="sim", caps=list(MANDATORY))
    peer = Peer(port, device, run.trace)
    await peer.act("connect", resume=False)
    await peer.expect("hello_ack")
    run.trace.mark("device_hello_complete")
    if run.scenario == "backpressured":
        watch.down.ready.clear()
    await listen(peer, run)
    if run.scenario in ("cancelled", "disconnected"):
        await run.clock.delay(0)
        if run.scenario == "disconnected":
            await peer.act("disconnect")
            await port.close()
            return
        await peer.act("cancel", reason="button")
        assert peer.view.unacknowledged == {"D"}, "FEN-2: cancel was dropped"
    if run.scenario == "backpressured":
        await stall(run, watch)
    await playback(peer, run)
    assert not device.active and not device.awaiting and not peer.view.unacknowledged
    if run.trace.ack_at:
        await followup(peer, run, watch)
    await port.send(encode({"type": "goodbye", "reason": "shutdown"}, device.sid))
    try:
        await port.receive()
    except EOFError:
        await peer.act("disconnect")
        return
    raise AssertionError("FEN-1: stale output at EOF")


def check(run: Run, watch: Observation) -> None:
    """Judge port evidence and double calls, never server internals."""
    trace = run.trace
    assert not watch.violation, watch.violation
    assert not trace.rejected_provider, "FEN-6: provider started after fence"
    assert not run.active and not run.clock.pending
    assert not watch.down.pending and not watch.up.pending, "undelivered frame"
    if run.scenario == "disconnected":
        assert trace.loss and "server_abort_local_work_stopped" in trace.server, "loss unobserved"
        trace.outcome = "failed"
    if run.scenario == "backpressured":
        assert trace.queued == 1 and 0 < trace.blocked_us <= 250_000, "writer bound"
    assert 0 < trace.high_water <= 8
    for (number, stage), value in run.reports.items():
        observed = {1: run.trace, 2: run.followup}.get(number)
        assert observed and stage in observed.server and observed.server[stage] == value, (
            "stage mismatch"
        )
    delivered = "server_output_drained" in trace.server
    attempts = [1] if delivered else [2] if trace.ack_at else []
    assert run.storage.attempts == attempts, "storage attempts"
    assert run.ha.attempts == ([] if run.storage.ambiguous is not None else attempts), "HA attempts"
    if trace.ack_at:
        assert "server_abort_local_work_stopped" in trace.server, "FEN-6: missing stop"
        start = trace.server["server_abort_received"]
        for stage in ("turn_fenced", "output_dropped", "local_work_stopped"):
            assert start <= trace.server[f"server_abort_{stage}"] <= start + STOP_BUDGET_US, (
                "FEN-7: stop budget exceeded"
            )
        assert run.followup.outcome == "ok"


async def reap(watch: Observation) -> None:
    """Cancel descendants and drive late providers for at most 100 ms of virtual time."""
    owned = watch.tasks()
    if not owned:
        return
    for task in owned:
        task.cancel()
    clock = watch.run.clock
    # Bound zero-delay rescheduling too.
    steps = 0

    def finished() -> bool:
        nonlocal steps
        steps += 1
        return not watch.tasks() or steps > 1000

    await clock.pump(finished, target=clock.now + 100_000)
    if pending := watch.tasks():
        for task in pending:
            task.cancel()
        await settle()
        raise AssertionError("teardown exceeded virtual budget")
    await asyncio.gather(*owned, return_exceptions=True)
    raise AssertionError("leaked task")


async def supervise(
    watch: Observation, serving: asyncio.Task[None], driving: asyncio.Task[None]
) -> None:
    def done() -> bool:
        # A driver EOF can precede the server's diagnostic, especially on WSS.
        return serving.done() and (
            driving.done() or serving.cancelled() or serving.exception() is not None
        )

    tasks = (serving, driving)
    try:
        await watch.run.clock.pump(done, io=watch.io)
        errors = [e for t in tasks if t.done() and not t.cancelled() and (e := t.exception())]
        # A finding comes first. The end of one side often only follows from the other's error.
        errors.sort(key=lambda e: (not isinstance(e, AssertionError), isinstance(e, EOFError)))
        for other in errors[1:]:
            text = str(other) if isinstance(other, AssertionError) else ""
            errors[0].add_note(f"{type(other).__name__} {text}".rstrip())
        if errors:
            raise errors[0]
        if any(t.cancelled() for t in tasks):
            raise EOFError
    except BaseException as error:
        try:
            await reap(watch)
        except AssertionError as cleanup:
            error.add_note(str(cleanup))
        raise
    else:
        await reap(watch)


async def session(run: Run, device: Port, server: Port, subject: ServerSide) -> None:
    """The harness owns the pump and both endpoint lifetimes, including descendants."""
    watch = Observation(run)
    client = ObservedPort(device, watch, "D")
    host = ObservedPort(server, watch, "S")

    async def device_side() -> None:
        watch.owner.set("D")
        try:
            await drive(client, run, watch)
        finally:
            await client.close()

    async def server_side() -> None:
        watch.owner.set("S")
        services = replace(run.services(), report=watch.report)
        await subject.serve(host, services, run.clock)

    with virtual_only(watch.created):
        serving = asyncio.create_task(server_side())
        driving = asyncio.create_task(device_side())
        try:
            await supervise(watch, serving, driving)
        finally:
            await asyncio.gather(client.close(), host.close())
    check(run, watch)


async def exchange(run: Run, server: ServerSide | None = None) -> None:
    device, host = duplex()
    await session(run, device, host, server or Reference())
    device.check_drained()
    host.check_drained()
