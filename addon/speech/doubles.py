"""Offline providers for the headless path. No network, no cost, no audio or text kept."""

from asyncio import CancelledError, Event, sleep
from collections.abc import Callable, Iterable

from addon.speech.path import Providers
from mikrobi.dialogue.prompt import Prompt
from mikrobi.dialogue.turn.ports import Functions, ToolCall
from mikrobi.identity.principals import DemoPrincipal
from mikrobi.providers.asr.double import Script, ScriptedRecognizer
from mikrobi.providers.gateway.client import GatewayError
from mikrobi.providers.tts.tone import ToneSynthesizer
from mikrobi.sessions.core.ports import Clock, Fence
from mikrobi.sessions.core.session import Session

type Step = str | int | ToolCall | None


class ScriptedGateway:
    """Follows the Gateway port of SV-017 and refuses like the client of SV-014.

    A refusal changes nothing. Once the attempt has started, every failure
    fences the turn, as does its cancellation. It has no time limit, no quota
    and no limit of open requests. A step is a piece of the answer, a delay in
    microseconds, a call of an offered function, or None for a stall.
    """

    def __init__(self, clock: Clock, answer: Callable[[Prompt], Iterable[Step]]) -> None:
        self._clock = clock
        self._answer = answer

    async def stream(
        self,
        session: Session,
        fence: Fence,
        prompt: Prompt,
        emit: Callable[[Fence, str], bool],
        functions: Functions = (),
    ) -> tuple[ToolCall, ...]:
        principal = session._admission.principal
        if (
            isinstance(principal, DemoPrincipal)
            or prompt.scope != principal.scope
            or prompt.fence is not fence
            or fence.stream is not None
            # The trace belongs to this turn, so it remembers the one attempt.
            or session.trace.markers.get("server_reply_dispatched") is not None
        ):
            raise GatewayError("gateway unavailable")
        # None also for a dead fence.
        hook = session.on_cancel(fence, "model", lambda _: None)
        if hook is None:
            raise GatewayError("gateway unavailable")
        session.mark(fence, "server_reply_dispatched")
        try:
            return await self._run(session, fence, prompt, emit, functions)
        except CancelledError:
            session._fail(fence)
            raise
        except Exception:
            session._fail(fence)
        finally:
            hook.release()
        # Raised outside the handler, so that no cause is chained.
        raise GatewayError("gateway failed")

    async def _run(
        self,
        session: Session,
        fence: Fence,
        prompt: Prompt,
        emit: Callable[[Fence, str], bool],
        functions: Functions,
    ) -> tuple[ToolCall, ...]:
        calls: list[ToolCall] = []
        for step in self._answer(prompt):
            if step is None:
                await Event().wait()
            elif isinstance(step, int):
                await self._clock.delay(step)
            elif isinstance(step, ToolCall):
                if step.name not in [function["name"] for function in functions]:
                    raise GatewayError("gateway failed")
                calls.append(step)
            else:
                # Like a chunk from the network, so that a cancel can come between two pieces.
                await sleep(0)
                if not session.mark(fence, "server_first_model_text") or not emit(fence, step):
                    raise GatewayError("gateway backpressure")
        return tuple(calls)


def offline(
    clock: Clock, heard: Callable[[], Script], answer: Callable[[Prompt], Iterable[Step]]
) -> Providers:
    """`heard` gives the recognition of the next upload, `answer` the reply to a question.

    A retry of SV-012 hears the same again, so an upload without text ends as empty.
    """

    def recognizer(session: Session, clock: Clock, fence: Fence) -> ScriptedRecognizer:
        script = heard()
        return ScriptedRecognizer(script, script)

    return Providers(
        recognizer=recognizer,
        gateway=ScriptedGateway(clock, answer),
        synthesizer=ToneSynthesizer(),
    )
