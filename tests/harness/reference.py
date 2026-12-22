"""Small scripted peer for exercising the harness before SV-063."""

import asyncio

from tests.harness.contracts import Effects, Model, Port, Recognizer, Synthesizer
from tests.harness.doubles import Ambiguous, ProviderError
from tests.harness.fixtures import Run
from tests.harness.trace import Trace
from tests.harness.transport import Peer
from tests.harness.turn import Turn
from tests.pr_005.model import MANDATORY, Policy
from tests.pr_005.roles import Scope, Server


async def generate(
    turn: Turn, trace: Trace, samples: int, asr: Recognizer, model: Model, tts: Synthesizer
) -> bytes | None:
    """Publish a result only if its original callback still owns this stage."""
    ticket = turn.ticket
    recognition = await asr.recognize(samples)
    if not turn.complete(ticket, "asr"):
        return None
    trace.mark("server_asr_final", "server_reply_dispatched")
    segment = await model.reply(recognition)
    if not turn.complete(ticket, "model"):
        return None
    trace.mark(
        "server_first_model_text", "server_first_speakable_segment", "server_synthesis_requested"
    )
    packet = await tts.synthesize(segment)
    if not turn.complete(ticket, "tts"):
        return None
    trace.mark("server_first_opus")
    return packet


async def stop_worker(run: Run, turn: Turn, task: asyncio.Task[bytes | None]) -> None:
    """FEN-7. The peer has already been fenced and answered. Reap independently."""
    stage = turn.stage
    turn.fence()
    run.trace.abort("server")
    task.cancel()
    run.trace.mark(f"server_{stage}_cancel_dispatched", "server_cancel_dispatch_complete")
    await run.clock.run_until(task, run.clock.now + 1_000_000)
    assert task.done(), "worker exceeded teardown budget"
    if not task.cancelled():
        assert task.result() is None, "FEN-6: stale provider result"
        run.trace.late += 1
    run.trace.mark(f"server_{stage}_cancel_completed", "server_workers_reclaimed")


async def emit(peer: Peer, run: Run, turn: Turn, packet: bytes) -> None:
    sid, number = turn.ticket
    tag = {"sid": sid, "turn": number}
    assert turn.stage == "ready"
    if run.scenario == "backpressured":
        await peer.act("block")
    await peer.act("text", **tag, final=True)
    await peer.act("reply", **tag, kind="answer")
    await peer.act("begin", **tag, role="answer")
    stream = peer.model.opened["down"]
    await peer.act("pcm", **tag, stream=stream, valid=480, payload=packet.hex())
    if peer.model.blocked:
        assert len(peer.model.queue) == 4
        turn.fence()
        await peer.act("cancel", reason="backpressure")
        run.trace.abort("server")
        await peer.act("unblock")
        await peer.expect("cancelled")
        return
    run.trace.mark("server_socket_write")
    await peer.act("finish", **tag, stream=stream)
    playout = await peer.expect("playout")
    assert playout["drained"]
    run.trace.mark("server_output_drained")
    outcome = commit(run.seed, number, run.storage, run.ha)
    turn.fence()
    await peer.act("complete", **tag, outcome=outcome)


def commit(scope: int, number: int, storage: Effects, ha: Effects) -> str:
    try:
        storage.apply(scope, number)
        ha.apply(scope, number)
    except Ambiguous:
        return "failed"
    return "ok"


async def respond(peer: Peer, run: Run, turn: Turn, samples: int) -> None:
    task = asyncio.create_task(generate(turn, run.trace, samples, run.asr, run.model, run.tts))
    try:
        if run.scenario in ("cancelled", "disconnected"):
            await run.clock.advance(0)
            try:
                await peer.expect("cancel")
            except EOFError:
                await peer.act("disconnect")
            await stop_worker(run, turn, task)
            return
        await run.clock.run_until(task, run.clock.now + 50_000)
        if not task.done():
            await peer.act("cancel", reason="timeout")
            await stop_worker(run, turn, task)
            await peer.expect("cancelled")
            return
        run.trace.mark("server_workers_reclaimed")
        try:
            packet = task.result()
        except ProviderError:
            turn.fence()
            await peer.act("complete", sid=turn.ticket[0], turn=turn.ticket[1], outcome="failed")
            return
        assert packet is not None
        await emit(peer, run, turn, packet)
    finally:
        if not task.done():
            turn.fence()
            task.cancel()
            await run.clock.advance(1_000_000)
            await asyncio.gather(task, return_exceptions=True)


async def serve(port: Port, run: Run) -> None:
    """Pre: isolated sim admission. Post: closed port, retired turn, no worker."""
    server = Server(Policy(board="sim", durations=(20,), caps=MANDATORY))
    peer = Peer(port, server, run.trace)
    alias = str(run.seed)
    try:
        await peer.act("admit", scope=Scope(alias, alias, alias))
        await peer.expect("hello")
        await peer.expect("listen_open")
        await peer.expect("media")
        run.trace.mark("server_packet_received")
        close = await peer.expect("listen_close")
        run.trace.mark("server_endpoint_decided")
        turn = Turn((server.sid, close["turn"]))
        await respond(peer, run, turn, close["samples"])
        assert turn.stage == "retired" and not server.awaiting and not server.queue
        if server.state == "open":
            await peer.expect("goodbye")
    finally:
        await port.close()
