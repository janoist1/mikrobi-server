"""Offline providers for the headless path. No network, no cost, no audio or text kept."""

from asyncio import Event
from collections.abc import Callable, Iterable

from addon.speech.path import Providers
from mikrobi.dialogue.prompt import Prompt
from mikrobi.providers.asr.double import Script, ScriptedRecognizer
from mikrobi.providers.gateway.client import GatewayError
from mikrobi.providers.tts.tone import ToneSynthesizer
from mikrobi.sessions.core.ports import Clock, Fence
from mikrobi.sessions.core.session import Session

type Step = str | int | None


class ScriptedGateway:
    """Follows the Gateway port of SV-017, with one attempt per turn and no time limit.

    A step is a piece of the answer, a delay in microseconds, or None for a stall.
    """

    def __init__(self, clock: Clock, answer: Callable[[Prompt], Iterable[Step]]) -> None:
        self._clock = clock
        self._answer = answer

    async def stream(
        self, session: Session, fence: Fence, prompt: Prompt, emit: Callable[[Fence, str], bool]
    ) -> object:
        mine = prompt.fence is fence
        hook = session.on_cancel(fence, "model", lambda _: None) if mine else None
        if hook is None:
            raise GatewayError("gateway unavailable")
        session.mark(fence, "server_reply_dispatched")
        for step in self._answer(prompt):
            if step is None:
                await Event().wait()
            elif isinstance(step, int):
                await self._clock.delay(step)
            else:
                session.mark(fence, "server_first_model_text")
                if not emit(fence, step):
                    raise GatewayError("gateway failed")
        hook.release()
        return ()


def offline(
    clock: Clock, heard: Callable[[], Script], answer: Callable[[Prompt], Iterable[Step]]
) -> Providers:
    """`heard` gives the recognition of the next upload, `answer` the reply to a question."""
    return Providers(
        recognizer=lambda session, clock, fence: ScriptedRecognizer(heard()),
        gateway=ScriptedGateway(clock, answer),
        synthesizer=ToneSynthesizer(),
    )
