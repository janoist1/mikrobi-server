"""One device script, independent of the transport and the server under test."""

import asyncio
from contextvars import ContextVar

from tests.harness.contracts import Port, ServerSide
from tests.harness.fixtures import Run
from tests.harness.observe import Observation, ObservedPort
from tests.harness.reference import Reference
from tests.harness.transport import Peer, duplex, encode
from tests.pr_005.model import MANDATORY
from tests.pr_005.roles import Device


async def listen(peer: Peer, run: Run) -> None:
    await peer.act("listen", mode="auto", pre=0)
    peer.trace.mark("device_listen_started")
    await peer.act("frame", valid=320, payload=run.vectors.packets["up"][16:].hex())
    peer.trace.mark("device_first_uplink_write")
    await peer.act("stop", reason="stop")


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
            max(50_000, run.asr.latency + run.model.latency + run.tts.latency) + 1
        )
        assert not quiet.done(), "FEN-1: traffic during quiet period"
    finally:
        quiet.cancel()
        await asyncio.gather(quiet, return_exceptions=True)
    assert not run.ha.attempts and not run.storage.attempts, "FEN-1: retired effect"
    run.next_turn()
    peer.trace = watch.trace = run.followup
    watch.fenced = False
    await listen(peer, run)
    await playback(peer, run)
    assert run.followup.outcome == "ok", "TRN-2: follow-up failed"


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
        await run.clock.delay(26_000)
        watch.down.ready.set()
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
        assert trace.queued == 1 and trace.blocked_us == 10_000, "writer bound"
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
            assert start <= trace.server[f"server_abort_{stage}"] <= start + 100_000, "FEN-7"
        assert run.followup.outcome == "ok"


async def session(run: Run, device: Port, server: Port, subject: ServerSide) -> None:
    """The harness owns the pump and both endpoint lifetimes, including descendants."""
    watch = Observation(run)
    client = ObservedPort(device, watch, "D")
    host = ObservedPort(server, watch, "S")

    async def device_side() -> None:
        try:
            await drive(client, run, watch)
        finally:
            await client.close()

    owner: ContextVar[bool] = ContextVar("harness owner")
    token = owner.set(True)
    try:
        serving = asyncio.create_task(subject.serve(host, run.services(), run.clock))
        driving = asyncio.create_task(device_side())
    finally:
        owner.reset(token)
    tasks = (serving, driving)

    def done() -> bool:
        # A driver EOF can precede the server's diagnostic, especially on WSS.
        return serving.done() and (
            driving.done() or serving.cancelled() or serving.exception() is not None
        )

    try:
        await run.clock.pump(done, io=watch.io)
        for task in tasks:
            if task.done() and not task.cancelled() and (error := task.exception()):
                raise error
        if serving.cancelled() or driving.cancelled():
            raise EOFError
    finally:
        owned = [t for t in asyncio.all_tasks() if t.get_context().get(owner)]
        for t in owned:
            t.cancel()
        await asyncio.gather(*tasks, *owned, return_exceptions=True)
        await asyncio.gather(client.close(), host.close())
    assert not owned, "leaked task"
    check(run, watch)


async def exchange(run: Run, server: ServerSide | None = None) -> None:
    device, host = duplex()
    await session(run, device, host, server or Reference())
    device.check_drained()
    host.check_drained()
