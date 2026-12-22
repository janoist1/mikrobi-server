"""Headless device and replaceable server entry points."""

import asyncio
from collections.abc import Callable, Coroutine

from tests.harness.contracts import Port
from tests.harness.fixtures import Run
from tests.harness.reference import serve
from tests.harness.transport import Peer, duplex, encode
from tests.pr_005.model import MANDATORY
from tests.pr_005.roles import Device


async def listen(peer: Peer, run: Run) -> None:
    await peer.act("connect", resume=False)
    await peer.expect("hello_ack")
    run.trace.mark("device_hello_complete")
    await peer.act("listen", mode="auto", pre=0)
    run.trace.mark("device_listen_started")
    await peer.act("frame", valid=320, payload=run.vectors.packets["up"][16:].hex())
    run.trace.mark("device_first_uplink_write")
    await peer.act("stop", reason="stop")


async def playback(peer: Peer, run: Run) -> None:
    while True:
        m = await peer.read()
        match m["type"]:
            case "media":
                run.trace.mark("device_first_downlink_accepted")
            case "media_end":
                await run.clock.advance(20_000)
                await peer.act("render", sid=peer.model.sid, turn=m["turn"], stream=m["stream"])
                run.trace.mark("device_playback_drained")
            case "turn_end":
                run.trace.outcome = m["outcome"]
                return
            case "cancel":
                run.trace.abort("device")
                run.trace.outcome = {"timeout": "expired", "backpressure": "busy"}[m["reason"]]
                return
            case "cancelled":
                run.trace.outcome = "cancelled"
                return


async def drive(port: Port, run: Run) -> None:
    """Start with an open transport. Return only after settlement or scripted loss."""
    device = Device((20,), (20,))
    device.offer.update(board="sim", caps=list(MANDATORY))
    peer = Peer(port, device, run.trace)
    try:
        await listen(peer, run)
        if run.scenario == "disconnected":
            run.trace.outcome = "failed"
            return
        if run.scenario == "cancelled":
            await peer.act("cancel", reason="button")
            assert peer.view.unacknowledged == {"D"}, "FEN-2: cancel was dropped"
            run.trace.abort("device")
        await playback(peer, run)
        assert not device.active and not device.awaiting and not peer.view.unacknowledged
        await port.send(encode({"type": "goodbye", "reason": "shutdown"}, device.sid))
    finally:
        await peer.act("disconnect")
        await port.close()


type ServerSide = Callable[[Port, Run], Coroutine[object, object, None]]


async def exchange(run: Run, server: ServerSide = serve) -> None:
    """One memory duplex per run. A failing peer cancels and joins its sibling."""
    device_port, server_port = duplex()
    async with asyncio.TaskGroup() as group:
        group.create_task(server(server_port, run))
        group.create_task(drive(device_port, run))
    device_port.check_drained()
    server_port.check_drained()
    assert not run.active and not run.clock.pending
