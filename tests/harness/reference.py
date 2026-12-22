"""PR-005 scripted peer. All observations belong to the injected transport and services."""

import asyncio

from tests.harness.contracts import Port, Scheduler, Services
from tests.harness.doubles import Ambiguous, ProviderError
from tests.harness.trace import Trace
from tests.harness.transport import Peer
from tests.harness.turn import Turn
from tests.pr_005.model import MANDATORY, Policy
from tests.pr_005.roles import Scope, Server


async def generate(turn: Turn, services: Services, samples: int) -> bytes | None:
    ticket = turn.ticket
    recognition = await services.asr.recognize(samples)
    if not turn.complete(ticket, "asr"):
        return None
    segment = await services.model.reply(recognition)
    if not turn.complete(ticket, "model"):
        return None
    packet = await services.tts.synthesize(segment)
    return packet if turn.complete(ticket, "tts") else None


async def send_answer(peer: Peer, turn: Turn, packet: bytes) -> None:
    sid, number = turn.ticket
    tag = {"sid": sid, "turn": number}
    assert turn.stage == "ready"
    await peer.act("text", **tag, final=True)
    await peer.act("reply", **tag, kind="answer")
    await peer.act("begin", **tag, role="answer")
    stream = peer.model.opened["down"]
    await peer.act("pcm", **tag, stream=stream, valid=480, payload=packet.hex())
    await peer.act("finish", **tag, stream=stream)


async def cancel_task(task: asyncio.Task[object]) -> None:
    if not task.done() and not task.cancelling():
        task.cancel()
    await asyncio.gather(task, return_exceptions=True)


class Reference:
    """Only port events and deadlines decide transitions. No scenario access."""

    async def serve(self, port: Port, services: Services, clock: Scheduler) -> None:
        server = Server(Policy(board="sim", durations=(20,), caps=MANDATORY))
        peer = Peer(port, server, Trace(clock))
        alias = str(services.scope)
        try:
            await peer.act("admit", scope=Scope(alias, alias, alias))
            await peer.expect("hello")
            while server.state == "open":
                opening = await peer.read()
                if opening["type"] == "goodbye":
                    return
                assert opening["type"] == "listen_open"
                await peer.expect("media")
                close = await peer.expect("listen_close")
                turn = Turn((server.sid, close["turn"]))
                aborted = await self.respond(peer, turn, services, clock, close["samples"])
                if aborted:
                    services.report(close["turn"], "server_abort_local_work_stopped", clock.now + 1)
                assert turn.stage == "retired" and not server.awaiting and not server.queue
        finally:
            await port.close()

    async def respond(
        self, peer: Peer, turn: Turn, services: Services, clock: Scheduler, samples: int
    ) -> bool:
        work = asyncio.create_task(generate(turn, services, samples))
        incoming = asyncio.create_task(peer.read())
        timeout = asyncio.create_task(clock.delay(50_000))
        try:
            completed, _ = await asyncio.wait(
                (work, incoming, timeout), return_when=asyncio.FIRST_COMPLETED
            )
            if incoming in completed:
                turn.fence()
                try:
                    message = incoming.result()
                    assert message["type"] == "cancel"
                except EOFError:
                    await peer.act("disconnect")
                return True
            if work not in completed:
                turn.fence()
                work.cancel()
                await peer.act("cancel", reason="timeout")
                answer = await incoming
                assert answer["type"] == "cancelled"
                return True
            await cancel_task(timeout)
            try:
                packet = work.result()
            except ProviderError:
                turn.fence()
                await peer.act(
                    "complete", sid=turn.ticket[0], turn=turn.ticket[1], outcome="failed"
                )
                return False
            assert packet is not None
            return await self.deliver(peer, turn, services, clock, packet, incoming)
        finally:
            turn.fence()
            await cancel_task(work)
            await cancel_task(timeout)
            await cancel_task(incoming)

    async def deliver(
        self,
        peer: Peer,
        turn: Turn,
        services: Services,
        clock: Scheduler,
        packet: bytes,
        incoming: asyncio.Task[dict[str, object]],
    ) -> bool:
        writer = asyncio.create_task(send_answer(peer, turn, packet))
        timeout = asyncio.create_task(clock.delay(10_000))
        try:
            await asyncio.wait((writer, timeout), return_when=asyncio.FIRST_COMPLETED)
            if not writer.done():
                turn.fence()
                await cancel_task(writer)
                await peer.act("cancel", reason="backpressure")
                ack = await incoming
                assert ack["type"] == "cancelled"
                return True
            writer.result()
        finally:
            await cancel_task(writer)
            await cancel_task(timeout)
        playout = await incoming
        assert playout["type"] == "playout" and playout["drained"]
        sid, number = turn.ticket
        outcome = "ok"
        try:
            services.storage.apply(services.scope, number)
            services.ha.apply(services.scope, number)
        except Ambiguous:
            outcome = "failed"
        turn.fence()
        await peer.act("complete", sid=sid, turn=number, outcome=outcome)
        return False
