"""One turn with stalled providers, one abort, one report. Faults are injected on request."""

import asyncio
import socket
import subprocess
import sys
import threading
from collections.abc import AsyncIterator, Callable
from concurrent.futures import ThreadPoolExecutor
from contextlib import asynccontextmanager
from dataclasses import dataclass
from enum import Enum
from functools import partial
from typing import Any, cast
from urllib.parse import urlsplit

import pytest
from aiohttp import ThreadedResolver

from mikrobi.identity.principals import DemoPrincipal
from mikrobi.providers.asr.azure import serve
from mikrobi.providers.asr.worker import AzureConfig, WorkerRecognizer
from mikrobi.providers.cancel.qualify import Census, Qualification, Traffic, Witness
from mikrobi.providers.cancel.report import Report
from mikrobi.providers.gateway.client import Config, Gateway, open_gateway
from mikrobi.providers.gateway.resolver import Resolver, _Lookup
from mikrobi.providers.tts.azure import AzureSynthesizer, open_azure
from mikrobi.runtime_workers import pool
from mikrobi.runtime_workers.process import Child, prewarm
from mikrobi.sessions.core.ports import Effect, Fence, Frame
from mikrobi.sessions.core.session import CancelHook, Session
from tests.sv_005.service import Service
from tests.sv_006.test_session import PACKET, Peer
from tests.sv_014.test_gateway import CONFIG
from tests.sv_015.wire import CONFIG as SPEECH
from tests.sv_015.wire import VOICE
from tests.sv_054 import stages
from tests.sv_054.bench import LATE_US, PASS_US, Clock, Loop, run
from tests.sv_054.census import Counting, Running
from tests.sv_054.stages import UNSENT, Killed, Phantom, Trail, Work, blocking

SPEECH_KEY = AzureConfig("syntheticKey1", "westeurope")


class Fault(Enum):
    BLOCKS = "the hook keeps the loop busy for 40 ms"
    DEFERS = "the hook returns before it cuts the request"
    SLOW = "the transport goes 150 ms after the adapter aborted it"
    LIES = "the hook returns and cuts nothing"
    RAISES = "the hook raises before it cuts the request"
    UNREGISTERED = "the provider never registers its hook"
    DETACHES = "the hook leaves a task behind"
    RETRIES = "the hook starts a task 110 ms later, which ends before 1 s"
    JOB = "the hook leaves an executor job behind"
    THREAD = "the hook leaves a thread behind"
    PREWARMED = "the hook leaves a call in a thread that was there before the turn"
    WOKEN = "the hook gives a task from before the turn work that does not end"
    CHILD = "the hook leaves a child process behind"
    LOOKUP = "the hook looks up an endpoint of the service past its resolver"
    BYPASS = "the hook runs a lookup on the shared resolver past its one job"
    UNOWNED = "the hook starts the lookup of the shared resolver outside its slot"
    RESOLVER = "the hook looks up an endpoint with a resolver of its own"
    ASTRAY = "the hook has the shared resolver look up a host that is no endpoint"
    CLEANUP = "the work needs four nested cleanup awaits, two more than the session allows"
    LATE_RESULT = "a callback publishes a result after the fence"
    LATE_FRAME = "a callback writes to the socket after the fence"


@dataclass(frozen=True)
class Case:
    """`stages` maps a provider class to the point where it hangs."""

    stages: tuple[tuple[str, str], ...] = ()
    blocked: str = ""
    trigger: str = "peer"
    faulty: str = ""
    fault: Fault | None = None
    cleanups: int = 0
    exit_us: int = 5_000
    exposes: tuple[str, ...] = ()
    unwitnessed: str = ""


def cuts_itself(case: Case) -> bool:
    """These adapters abort their request in the step that fails the turn, so it is
    really gone in time even if their hook does nothing."""
    own = case.trigger == "provider" and case.faulty in ("asr", "model")
    return own and case.fault in (Fault.DEFERS, Fault.LIES)


@dataclass(frozen=True)
class Services:
    gateway: Gateway
    speech: AzureSynthesizer
    workers: pool.Workers


def classify(frame: Frame) -> Traffic:
    if frame in ("ack", "cancel"):
        return Traffic.ANNOUNCEMENT
    return Traffic.SESSION if frame == "health" else Traffic.TURN


class Turn(Session):
    """The production session. Only what the hook of a provider does is replaced."""

    world: "World"

    def on_cancel(
        self, fence: Fence, provider: str, dispatch: Callable[[int], None]
    ) -> CancelHook | None:
        case = self.world.case
        if provider == case.faulty and case.fault is Fault.UNREGISTERED:
            return CancelHook({}, provider, fence, self.trace, dispatch)

        def invoke(us: int) -> None:
            if provider == case.faulty:
                self.world.spoil(dispatch, us)
            else:
                dispatch(us)
            for step in case.exposes:
                assert hook is not None
                self.world.loop.call_later(0.2, hook.post_cancel, fence, step)

        hook = super().on_cancel(fence, provider, invoke)
        return hook


class World:
    """Pre: one use, on the given loop. Post: run leaves no task, thread or child."""

    endpoint: Config = CONFIG

    def __init__(
        self,
        loop: Loop,
        case: Case,
        patch: pytest.MonkeyPatch,
        peer: Peer | None = None,
        after: Callable[[], None] = lambda: None,
    ) -> None:
        self.loop, self.case, self.patch = loop, case, patch
        self.clock = Clock(loop)
        self.peer, self.after = peer or Peer(), after
        self.release = threading.Event()
        self.children: list[Running] = []
        self.processes: list[subprocess.Popen[bytes]] = []
        self.sdk = ThreadPoolExecutor(1, "sdk")
        self.sdk.submit(int).result()
        self.service = Service(device=100_000, household=100_000)
        admission = self.service.admitted("sim")
        assert not isinstance(admission.principal, DemoPrincipal)
        self.scope = admission.principal.scope
        self.probe = Qualification(self.clock, self.peer, classify, self.census)
        is_current = self.service.access.is_current
        self.session = Turn(self.probe, self.clock, admission, is_current, 20, 512)
        self.session.world = self
        self.published = self.probe.consumer(self.session.send)
        self.heard: list[str] = []
        self.woken = asyncio.Event()
        self.trails = {
            name: Trail(
                self.clock, f"op-{name}", slow=name == case.faulty and case.fault is Fault.SLOW
            )
            for name, _ in case.stages
        }

    def declared(self) -> set[asyncio.Task[Any]]:
        """The session joins or bounds its own tasks. The replacement of a killed child
        has the 1 s target."""
        session = self.session
        return {*session._group._tasks, *session._running, *self.workers._warming}

    def census(self) -> Census:
        return self.counting.take(self.declared())

    def hear(self, _: Fence, text: str) -> bool:
        """A consumer behind the session that forgot to ask whether the turn is live."""
        self.heard.append(text)
        return True

    async def parked(self) -> None:
        await self.woken.wait()
        await self.clock.delay(5_000_000)

    def spoil(self, dispatch: Callable[[int], None], us: int) -> None:
        fault, loop = self.case.fault, self.loop
        if fault is Fault.DEFERS:
            loop.call_later(0.15, self._later, dispatch, us)
        elif fault is Fault.RAISES:
            raise ConnectionError
        elif fault is not Fault.LIES:
            if fault is Fault.BLOCKS:
                loop.burn(40_000)
            elif fault is Fault.LATE_RESULT:
                late = self.probe.consumer(self.hear)
                loop.call_later(0.05, late, self.fence, "késő")
            elif fault is Fault.LATE_FRAME:
                self._left = loop.create_task(self.probe.send(PACKET, lambda: True, lambda: None))
            else:
                self._leave()
            dispatch(us)

    def _leave(self) -> None:
        """Start the work that nobody joins."""
        fault, loop = self.case.fault, self.loop

        def linger(us: int) -> None:
            self._left = loop.create_task(self.clock.delay(us))

        if fault is Fault.DETACHES:
            linger(300_000)
        elif fault is Fault.RETRIES:
            loop.call_later(0.09, linger, 600_000)
        elif fault is Fault.JOB:
            loop.run_in_executor(None, self.release.wait)
        elif fault is Fault.THREAD:
            threading.Thread(target=self.release.wait).start()
        elif fault is Fault.PREWARMED:
            begun = threading.Event()

            def call() -> None:
                begun.set()
                self.release.wait()

            self.sdk.submit(call)
            begun.wait()
        elif fault is Fault.WOKEN:
            self.woken.set()
        elif fault is Fault.LOOKUP:
            self.hang_lookups()
            host = next(iter(self.resolvers.values()))
            loop.run_in_executor(None, socket.getaddrinfo, host, 443)
        elif fault in (Fault.BYPASS, Fault.UNOWNED, Fault.RESOLVER, Fault.ASTRAY):
            self.hang_lookups()
            resolver, host = next(iter(self.resolvers.items()))
            look_up = resolver.resolve
            if fault is Fault.BYPASS:
                look_up = partial(ThreadedResolver.resolve, resolver)
            elif fault is Fault.UNOWNED:
                own = {"job": _Lookup()} if isinstance(resolver, Resolver) else {}
                look_up = partial(cast(Any, resolver)._lookup, family=0, **own)
            elif fault is Fault.RESOLVER:
                look_up = Resolver(cast(asyncio.TaskGroup, loop)).resolve
            else:
                host = "other.invalid"
            self._asked = loop.create_task(look_up(host, 443))
            loop.call_soon(self._asked.cancel)  # Only the lookup stays, as after a cancelled turn.
        elif fault is Fault.CHILD and loop.wall:
            code = "import time; time.sleep(3)"
            self.processes.append(subprocess.Popen([sys.executable, "-c", code]))
        elif fault is Fault.CHILD:
            child = Phantom(loop, 0)
            child.start()
            self.children.append(child)

    @staticmethod
    def _later(dispatch: Callable[[int], None], us: int) -> None:
        try:
            dispatch(us)
        except Exception:
            pass  # The turn's own unwinding was faster.

    async def unwind(self, provider: str, work: Work, fence: Fence) -> None:
        broken = provider == self.case.faulty and self.case.fault is Fault.CLEANUP

        async def nested(level: int) -> None:
            if not level:
                await work(self.session, fence, self.published)
                return
            try:
                await nested(level - 1)
            finally:
                await self.clock.delay(500_000)

        await nested(4 if broken else self.case.cleanups)

    def block(self) -> None:
        """Each way in which the socket can hold back the announcement."""
        session, blocked = self.session, self.case.blocked
        if blocked in ("drain", "slow drain"):
            self.peer.drained.clear()
        elif blocked:
            self.peer.ready.clear()
        if blocked in ("write", "drain"):
            stream = session._stream or session.stream(self.fence, 2)
            assert session.send(stream, PACKET)
        elif blocked == "control":
            assert session.send(session.socket_fence, "health")

    def abort(self) -> None:
        session, trigger = self.session, self.case.trigger
        if trigger == "peer":
            session.peer_cancel(self.fence, "ack")
        elif trigger == "local":
            session.cancel(self.fence, "cancel")
        else:
            assert trigger == "lost"
            session.close()

    @asynccontextmanager
    async def services(self) -> AsyncIterator[Services]:
        contained = {
            name: stage
            for name, stage in self.case.stages
            if stage == "native" or stage.startswith("worker-")
        }
        effect = None
        if contained:
            effect = blocking if "native" in contained.values() else serve

        async def warm(effect: Effect) -> Child:
            if not contained:
                return Phantom(self.loop, 0)  # The replacement is never started.
            name, stage = contained.popitem()
            real = self.loop.wall and stage == "native"
            process = await prewarm(effect) if real else Phantom(self.loop, self.case.exit_us)
            child = Killed(process, self.trails[name])
            self.children.append(child)
            return child

        self.patch.setattr(pool, "prewarm", warm)
        async with (
            open_gateway(self.endpoint, self.service.access, self.clock) as gateway,
            open_azure(SPEECH, VOICE, self.clock) as speech,
            pool.Workers(self.clock, blocking=effect) as workers,  # type: ignore[arg-type]
        ):
            yield Services(gateway, speech, workers)

    def shared(self, services: Services) -> dict[ThreadedResolver, str]:
        """The resolvers that the open services really use, each with its configured host."""
        return {
            cast(Any, http.connector)._resolver: urlsplit(url).hostname or ""
            for http, url in (
                (services.gateway._pool, self.endpoint.endpoint),
                (services.speech._http, SPEECH.url),
            )
        }

    def hang_lookups(self) -> None:
        def hang(*args: object, **kwargs: object) -> list[object]:
            self.release.wait()
            return []

        self.patch.setattr(socket, "getaddrinfo", hang)

    def work(self, name: str, stage: str, services: Services) -> Work:
        trail = self.trails[name]
        if stage == "native":
            return stages.native(services.workers.bind(self.session), name)
        if stage == "bare":
            return stages.bare(self.loop, name, self.release.wait, trail)
        if name == "tts":
            return stages.tts(services.speech, self.clock)
        if name == "model":
            return stages.model(services.gateway, self.scope, trail)
        if stage.startswith("worker-"):
            stage = stage.removeprefix("worker-")
            link = stages.StalledLink(trail, stage)
            linking = stages.Linking(services.workers.bind(self.session), link)

            async def linked(session: Session, fence: Fence, publish: stages.Publish) -> None:
                ears = WorkerRecognizer(session, self.clock, fence, linking, SPEECH_KEY)
                await stages.asr(ears, stage, self.clock, self.scope)(session, fence, publish)

            return linked
        return stages.asr(stages.StalledRecognizer(trail, stage), stage, self.clock, self.scope)

    async def stalled(self, name: str, stage: str) -> None:
        await (self.loop.native if stage == "lookup" else self.trails[name].stalled).wait()

    async def run(self) -> Report:
        if any(stage == "lookup" for _, stage in self.case.stages):
            self.hang_lookups()
        lines = {
            name: (self.trails[name], stage)
            for name, stage in self.case.stages
            if name in ("model", "tts") and stage not in ("lookup", "wire", "native", "bare")
        }
        made = stages.dial(self.patch, lines) if lines else []
        async with self.services() as services, self.session.open():
            self.workers = services.workers
            reader, parked = asyncio.create_task(self.read()), asyncio.create_task(self.parked())
            await asyncio.sleep(0)  # Both wait for work now, as the census has to find them.
            self.resolvers = self.shared(services)
            self.counting = Counting(self.loop, self.patch, self.children, self.resolvers)
            works = {
                name: stages.held(self.trails[name], self.work(name, stage, services))
                for name, stage in self.case.stages
            }

            async def turn(fence: Fence) -> str:
                for name, work in works.items():
                    self.session.spawn(fence, partial(self.unwind, name, work))
                await asyncio.Event().wait()
                return "end"

            self.fence = self.session.start(1, turn, "cancel")
            for name, stage in self.case.stages:
                await self.stalled(name, stage)
            await self.clock.delay(50_000)
            self.block()
            await self.clock.delay(50_000)
            assert not self.peer.closed
            try:
                return await self.measure()
            finally:
                self.release.set()
                for line in made:
                    if isinstance(line, stages.SpokenLine):
                        line.drop()  # An adapter that only closes would wait for ever.
                self.usable = not self.peer.closed
                self.session.close()
                parked.cancel()
                self.after()
                await asyncio.wait([reader])
                for process in self.processes:
                    process.kill()
                    process.wait()
                self.sdk.shutdown()

    async def measure(self) -> Report:
        witnesses: dict[str, Witness] = {
            name: self.trails[name]
            for name, stage in self.case.stages
            if stage not in UNSENT and name != self.case.unwitnessed
        }
        # A provider limit ends the turn by itself, through the adapter's own failure path.
        trigger = None if self.case.trigger == "provider" else self.abort
        self.loop.max_late = self.loop.max_pass = 0
        return await self.probe.measure(self.session, witnesses, trigger)

    async def read(self) -> None:
        try:
            while True:
                await self.session.receive()
        except EOFError:
            pass


def judge(
    case: Case,
    *,
    wall: bool = False,
    late_us: int = LATE_US,
    pass_us: int = PASS_US,
    peer: Peer | None = None,
    after: Callable[[], None] = lambda: None,
) -> tuple[Report, World, Loop]:
    """`after` lets a faulty peer go, once it has been judged."""
    worlds: list[World] = []

    async def scenario(loop: Loop) -> Report:
        worlds.append(World(loop, case, patch, peer, after))
        return await worlds[0].run()

    with pytest.MonkeyPatch.context() as patch:
        report, loop = run(scenario, wall=wall, late_us=late_us, pass_us=pass_us)
    return report, worlds[0], loop
