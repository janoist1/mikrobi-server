"""Independent two-packet sim server. No PR-005 implementation or scenario knowledge."""

import asyncio
import json
import struct
from typing import Any

from tests.harness.contracts import Frame, Port, Scheduler, Services
from tests.harness.doubles import Ambiguous

# These report the stop themselves or not at all.
NO_STOP_REPORT = ("missing stop", "live stop", "stop before ack", "working reader")


class Other:
    def __init__(self, fault: str = ""):
        self.fault = fault
        self.next_read: asyncio.Task[Frame] | None = None
        self.outbox: asyncio.Queue[Frame] | None = None

    async def serve(self, port: Port, services: Services, clock: Scheduler) -> None:
        self.port, self.services, self.clock = port, services, clock
        if self.fault == "server failure":
            await port.close()
            await clock.delay(5)
            raise AssertionError("server rejected")
        try:
            hello = await self.read()
            assert hello["board"] == "sim"
            await self.send(
                "hello_ack",
                minor=0,
                up=20,
                down=20,
                caps=hello["caps"],
                utc_ms=0,
                max_payload=512,
                resume_state="fresh",
            )
            self.stream = 2
            while True:
                opening = await self.read()
                if opening["type"] == "goodbye":
                    if self.fault == "after goodbye":
                        await self.send("transcript", turn=1, text="x", final=True)
                    if self.fault == "leak":
                        self.leak = asyncio.create_task(asyncio.Event().wait())
                    return
                assert opening["type"] == "listen_open"
                self.turn = opening["turn"]
                raw = await port.receive()
                assert isinstance(raw, bytes)
                close = await self.read()
                assert close["type"] == "listen_close" and close["samples"] == 320
                if self.fault == "ignore loss":
                    return
                self.aborted = False
                keep = await self.answer()
                if self.aborted and self.fault not in (
                    "missing stop",
                    "live stop",
                    "stop before ack",
                ):
                    stamp = self.clock.now + 1
                    if self.fault == "backdated stop":
                        stamp -= 2000
                    services.report(self.turn, "server_abort_local_work_stopped", stamp)
                    if self.fault == "restart":
                        await asyncio.create_task(clock.delay(20_000))
                    if self.fault == "brief restart":
                        await asyncio.create_task(self.finished_work())
                if not keep:
                    return
        finally:
            await port.close()

    async def finished_work(self) -> None:
        """A child that finishes before the next virtual step."""
        self.aborted = False

    async def read_and_clean(self) -> dict[str, Any]:
        message = await self.read()
        await self.clock.delay(20_000)
        return message

    async def read(self) -> dict[str, Any]:
        if self.next_read is not None:
            reader, self.next_read = self.next_read, None
            await asyncio.wait([reader])
            return dict(json.loads(reader.result()))
        return dict(json.loads(await self.port.receive()))

    async def emit(self, frame: Frame) -> None:
        if self.outbox is None:
            await self.port.send(frame)
        else:
            self.outbox.put_nowait(frame)

    async def send(self, name: str, **fields: object) -> None:
        await self.emit(json.dumps(dict(type=name, v=1, sid="alt", **fields)))

    async def speech(self) -> bytes:
        s = self.services
        nested = self.fault in ("slow cleanup", "live stop", "backdated stop")
        if nested:
            heard = await asyncio.create_task(s.asr.recognize(320))
        else:
            heard = await s.asr.recognize(320)
        task = asyncio.current_task()
        if task and task.cancelling():
            if nested:
                await self.clock.delay(2000)
            if self.fault == "legal cleanup":
                await self.clock.delay(90_000)
            if self.fault == "over budget":
                await self.clock.delay(100_000)
            raise asyncio.CancelledError
        offset = self.clock.now + 1 + int(self.fault == "wrong stage")
        s.report(self.turn, "server_asr_final", offset)
        return await s.tts.synthesize(await s.model.reply(heard))

    async def write(self, packet: bytes) -> None:
        await self.send("transcript", turn=self.turn, final=True, text="x")
        await self.send("reply_begin", turn=self.turn, kind="answer")
        await self.send("media_begin", turn=self.turn, stream=self.stream, role="answer")
        count = 12 if self.outbox is not None else 2
        for index in range(count):
            seq = 0 if self.fault == "duplicate" else index
            await self.emit(struct.pack(">BBHIII", 1, 0, 0, self.stream, seq, 480 * seq) + packet)
        await self.send(
            "media_end", turn=self.turn, stream=self.stream, packets=count, samples=480 * count
        )

    async def answer(self) -> bool:
        work = asyncio.create_task(self.speech())
        reader = asyncio.create_task(self.read())
        timeout = asyncio.create_task(self.clock.delay(50_000))
        if self.fault == "cancel failure":
            assert (await reader)["type"] == "cancel"
            timeout.cancel()
            raise AssertionError("server failed with ASR pending")
        try:
            await asyncio.wait([work, reader, timeout], return_when=asyncio.FIRST_COMPLETED)
            if reader.done():
                self.aborted = True
                try:
                    cancel = reader.result()
                except EOFError:
                    return False
                assert cancel["type"] == "cancel"
                if self.fault == "slow cleanup":
                    await self.clock.delay(100)
                await self.send("cancelled", turn=self.turn)
                if self.fault == "rearm":
                    self.next_read = asyncio.create_task(self.port.receive())
                if self.fault == "live stop":
                    work.cancel()
                    timeout.cancel()
                    await self.clock.delay(3500)
                    self.services.report(
                        self.turn, "server_abort_local_work_stopped", self.clock.now + 1
                    )
                if self.fault == "no fence":
                    await work
                if self.fault == "late text":
                    await self.send("transcript", turn=self.turn, final=True, text="x")
                if self.fault == "late media":
                    await self.emit(b"stale")
            elif timeout.done():
                self.aborted = True
                work.cancel()
                await self.send("cancel", turn=self.turn, reason="timeout")
                if self.fault in ("stop before ack", "working reader"):
                    reader.cancel()
                    await asyncio.gather(reader, work, return_exceptions=True)
                    self.services.report(
                        self.turn, "server_abort_local_work_stopped", self.clock.now + 1
                    )
                    late = self.fault == "working reader"
                    reader = asyncio.create_task(self.read_and_clean() if late else self.read())
                assert (await reader)["type"] == "cancelled"
            else:
                timeout.cancel()
                await self.output(work.result(), reader)
            return True
        finally:
            for task in (reader, work, timeout):
                if not task.done() and not task.cancelling():
                    task.cancel()
            await asyncio.gather(reader, work, timeout, return_exceptions=True)

    async def output(self, packet: bytes, reader: asyncio.Task[dict[str, Any]]) -> None:
        if self.fault == "unbounded":
            # The entire reply queues without waiting for the stalled port.
            self.outbox = asyncio.Queue()
            await self.write(packet)
            while not self.outbox.empty():
                await self.port.send(self.outbox.get_nowait())
            self.outbox = None
            ack = await reader
            assert ack["played"] == 5760
            await self.send("turn_end", turn=self.turn, outcome=self.dispatch(), next="idle")
            return
        writer = asyncio.create_task(self.write(packet))
        bound = 251_000 if self.fault == "late abort" else 250_000
        timeout = asyncio.create_task(self.clock.delay(bound))
        try:
            if self.fault == "concurrent writes":
                await self.clock.delay(1)
                await self.write(packet)
            await asyncio.wait([writer, timeout], return_when=asyncio.FIRST_COMPLETED)
            if timeout.done():
                self.aborted = True
                writer.cancel()
                await asyncio.gather(writer, return_exceptions=True)
                await self.send("cancel", turn=self.turn, reason="backpressure")
                ack = await reader
                assert ack["type"] == "cancelled" and ack["played"] == 0
                self.stream += 2
                return
            writer.result()
        finally:
            writer.cancel()
            timeout.cancel()
            await asyncio.gather(writer, timeout, return_exceptions=True)
        ack = await reader
        assert ack["drained"] and ack["played"] == 960
        self.stream += 2
        await self.send("turn_end", turn=self.turn, outcome=self.dispatch(), next="idle")

    def dispatch(self) -> str:
        s = self.services
        for effect in (s.storage, s.ha):
            try:
                effect.apply(s.scope, self.turn)
                if effect is s.ha and self.fault == "double dispatch":
                    effect.apply(s.scope, self.turn)
            except Ambiguous:
                if self.fault in ("retry", "retry store"):
                    try:
                        effect.apply(s.scope, self.turn)
                    except Ambiguous:
                        pass
                return "failed"
        return "ok"
