"""One request to the model that belongs to no turn of a robot, such as the notes of a day.

    ask = errands(gateway, clock)
    text = await ask(place, rules, text)

SV-014 answers only a live turn of a session. So each errand is one, with nobody on the line.

Preconditions
    `gateway` is not the one of the conversations, because it takes one request per robot.
    Its account does not ask whether an admission is current: this one was never admitted.
Postconditions
    The whole answer. Refused if nothing was sent. ErrandError if something was, and it may be
    billed. A cancel aborts the request.
"""

from asyncio import Event
from collections.abc import Callable
from dataclasses import dataclass

from mikrobi.dialogue.prompt import Prompt
from mikrobi.dialogue.turn.ports import Gateway
from mikrobi.identity.admission import Admission
from mikrobi.identity.principals import Scope, SimPrincipal
from mikrobi.memory.context.digest import Ask, Refused
from mikrobi.sessions.core.ports import Clock, Effect, Fence, Frame
from mikrobi.sessions.core.session import Session
from mikrobi.storage.store import Place


class ErrandError(Exception):
    """A request without a complete answer."""


@dataclass(frozen=True, slots=True, repr=False)
class _Errand(Prompt):
    rules: str = ""

    def messages(self) -> list[dict[str, str]]:
        return [
            {"role": "system", "content": self.rules},
            {"role": "user", "content": self.text},
        ]


class _Nobody:
    async def receive(self) -> Frame:
        raise EOFError

    async def send(self, frame: Frame, allowed: Callable[[], bool], committed: Effect) -> None:
        if allowed():
            committed()

    def abort(self, code: int) -> None:
        pass


def errands(gateway: Gateway, clock: Clock) -> Ask:
    async def ask(place: Place, rules: str, text: str) -> str:
        scope = Scope(place.device, place.device, place.household, 0)
        admission = Admission(SimPrincipal(scope, frozenset()))
        session = Session(_Nobody(), clock, admission, lambda _: True, 20, 512)
        parts: list[str] = []
        complete, over = False, Event()

        def emit(fence: Fence, part: str) -> bool:
            parts.append(part)
            return True

        async def work(fence: Fence) -> str:
            nonlocal complete
            try:
                await gateway.stream(session, fence, _Errand(scope, fence, text, rules=rules), emit)
                complete = True
            finally:
                over.set()
            return ""

        async with session.open():
            session.start(1, work, "")
            await over.wait()
        if complete:
            return "".join(parts)
        if session.trace.markers.get("server_reply_dispatched") is None:
            raise Refused
        raise ErrandError

    return ask
