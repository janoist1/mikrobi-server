"""The scripted gateway keeps the port of SV-017, so nobody builds on a kinder double."""

import asyncio
from collections.abc import Callable, Iterable
from dataclasses import replace

import pytest

from addon.speech.doubles import ScriptedGateway, Step
from mikrobi.dialogue.prompt import Prompt
from mikrobi.dialogue.turn.ports import Cancel
from mikrobi.providers.gateway.client import GatewayError
from mikrobi.sessions.core.ports import Fence
from mikrobi.sessions.core.session import Session
from tests.harness.clock import Clock, settle
from tests.integration.speech.rig import Path, talking
from tests.sv_006.test_session import Peer, make, waiting
from tests.sv_017.rig import SCOPE

pytestmark = pytest.mark.asyncio


class Call:
    """The gateway beside a running upload, so that a refusal has a live turn to spare."""

    def __init__(self, clock: Clock, steps: Iterable[Step] = ("Szia!",)) -> None:
        self.heard: list[str] = []
        self.sink: Callable[[Fence, str], bool] = self.accept
        self.model = ScriptedGateway(clock, lambda _: steps)

    def accept(self, _: Fence, text: str) -> bool:
        self.heard.append(text)
        return True

    async def ask(self, session: Session, prompt: Prompt, fence: Fence | None = None) -> object:
        return await self.model.stream(session, fence or prompt.fence, prompt, self.sink)

    async def refused(self, session: Session, prompt: Prompt, fence: Fence | None = None) -> None:
        before = session.trace.markers, dict(session._dispatch), session.live(prompt.fence)
        with pytest.raises(GatewayError):
            await self.ask(session, prompt, fence)
        assert before == (session.trace.markers, session._dispatch, session.live(prompt.fence))


async def finish(rig: Path) -> None:
    """The turn that lent its fence ends, and the next one works."""
    if not rig.ended:
        rig.robot.act("cancel", reason="button")
    await rig.run(0)
    await rig.ask("Mi újság?")
    assert (await rig.run())[-1] == "turn_end:ok:listen"


async def test_a_refusal_changes_nothing() -> None:
    async with talking() as rig:
        rig.listen()
        old = rig.fence
        rig.robot.act("cancel", reason="button")
        await rig.run(0)
        rig.listen()
        await settle()
        call, mine = Call(rig.clock), Prompt(SCOPE, rig.fence, "Mi újság?")
        stream = rig.session.stream(rig.fence, 1)
        for prompt, fence in (
            (replace(mine, scope=replace(SCOPE, household="other")), None),
            (mine, old),
            (replace(mine, fence=old), rig.fence),
            (replace(mine, fence=old), None),
            (replace(mine, fence=stream), None),
        ):
            await call.refused(rig.session, prompt, fence)
        assert rig.session.retire(stream)
        hook = rig.session.on_cancel(rig.fence, "model", lambda _: None)
        await call.refused(rig.session, mine)
        assert hook is not None and hook.release()
        assert call.heard == []
        await finish(rig)


async def test_a_demo_has_no_model() -> None:
    clock = Clock()
    session = make(Peer(), clock, demo=True)
    async with session.open():
        fence = session.start(1, waiting, "cancel")
        await Call(clock).refused(session, Prompt(SCOPE, fence, "Mi újság?"))


async def test_a_turn_has_one_attempt() -> None:
    async with talking() as rig:
        rig.listen()
        call, mine = Call(rig.clock), Prompt(SCOPE, rig.fence, "Mi újság?")
        await call.ask(rig.session, mine)
        await call.refused(rig.session, mine)
        assert call.heard == ["Szia!"]
        rig.robot.act("cancel", reason="button")
        await rig.run(0)
        assert "server_model_cancel_dispatched" not in rig.markers(), "nothing was left to cancel"
        await finish(rig)


async def test_a_cancel_can_come_between_two_pieces() -> None:
    async with talking() as rig:
        rig.listen()
        await settle()
        call = Call(rig.clock, ("Szia!", "Jó napot!"))

        def accept(fence: Fence, text: str) -> bool:
            stop = rig.wire.cancel(Cancel.TIMEOUT)
            asyncio.get_running_loop().call_soon(rig.session.cancel, fence, stop)
            return call.accept(fence, text)

        call.sink = accept
        with pytest.raises(GatewayError):
            await call.ask(rig.session, Prompt(SCOPE, rig.fence, "Mi újság?"))
        assert call.heard == ["Szia!"]
        await rig.run(0)
        await finish(rig)


def broken() -> Iterable[Step]:
    yield "Szia"
    raise LookupError("private detail")


@pytest.mark.parametrize("failure", ["sink", "answer", "cancelled"])
async def test_every_failure_after_the_start_fences_the_turn(failure: str) -> None:
    async with talking() as rig:
        rig.listen()
        await settle()
        steps = {"sink": ("Szia!",), "answer": broken(), "cancelled": (None,)}[failure]
        call, mine = Call(rig.clock, steps), Prompt(SCOPE, rig.fence, "Mi újság?")
        if failure == "sink":
            call.sink = lambda *_: False
        task = asyncio.create_task(call.ask(rig.session, mine))
        if failure == "cancelled":
            await settle()
            task.cancel()
        await asyncio.wait({task})
        assert not rig.session.live(rig.fence) and rig.session._dispatch == {}
        if failure == "cancelled":
            assert task.cancelled()
        else:
            error = task.exception()
            assert isinstance(error, GatewayError) and error.__context__ is None
        assert await rig.run(0) == ["cancel:timeout"]
        await finish(rig)
