"""One conversation's hand on the devices of its household. The package contract has the rules."""

from collections.abc import Callable
from dataclasses import dataclass
from enum import StrEnum
from json import dumps

from mikrobi.identity.principals import Redacted
from mikrobi.providers.gateway.stream import ToolCall
from mikrobi.storage.operations import Outcome, begin, settle
from mikrobi.storage.store import Place, Rows, StorageError, Store
from mikrobi.tools.home import speech
from mikrobi.tools.home.devices import Device, DevicesError, Kind, find, named
from mikrobi.tools.home.ports import Assistant, Sent
from mikrobi.tools.home.speech import State, Step, Way

NAME = "home_control"
FUNCTION_BYTES = 2_560
KEPT = 1_000  # Finished operations of one robot.


class Action(StrEnum):
    STATUS = "status"
    ON = "turn_on"
    OFF = "turn_off"
    SET = "set"
    RAISE = "raise"
    LOWER = "lower"


_KINDS = {Kind.LIGHT: "light, %", Kind.CLIMATE: "thermostat, °C", Kind.SENSOR: "sensor"}


def _function(known: tuple[Device, ...]) -> dict[str, object]:
    lines = "; ".join(
        f"{device.name} ({', '.join(filter(None, (_KINDS[device.kind], device.area)))}"
        f"{''.join(f', = {alias}' for alias in device.aliases)})"
        for device in known
    )
    return {
        "name": NAME,
        "description": (
            "Read or change a device of this home, now and only when the user asks for it. It "
            "speaks the result itself, so write no text with the call. Never say that a device "
            "changed without a call. One change per answer. Only these devices exist, so never "
            f"take one for another: {lines}."
        ),
        "parameters": {
            "type": "object",
            "properties": {
                "device": {"type": "string", "enum": [device.name for device in known]},
                "action": {
                    "type": "string",
                    "enum": [*Action],
                    "description": "status reads a state or temperature. set needs the new value. "
                    "raise and lower change by value, or by a usual step without it. "
                    '"vedd le fél fokkal" is lower with 0.5.',
                },
                "value": {"type": "number", "description": "Percent or °C."},
            },
            "required": ["device", "action"],
        },
    }


@dataclass(frozen=True, slots=True, repr=False)
class _Request(Redacted):
    device: Device
    action: Action
    value: float | None


class Home(Redacted):
    """The allowed devices of one household. ValueError if the model could not be told of them."""

    def __init__(self, known: tuple[Device, ...], assistant: Assistant) -> None:
        self.known = known
        self.assistant = assistant
        self.functions: tuple[dict[str, object], ...] = (_function(known),)
        self.size = len(dumps(self.functions, ensure_ascii=False).encode()) + 64
        """Their part of a request to the model, with its envelope."""
        if self.size > FUNCTION_BYTES:
            raise DevicesError("SIZE")
        self.phrases = tuple(phrase for d in known for phrase in speech.examples(d))


def _trim(rows: Rows) -> None:
    """An id has the random name of its session, so an old one never comes back."""
    tail = f"ORDER BY rowid DESC LIMIT 1 OFFSET {KEPT}"
    for (last,) in rows.select("operations", "rowid", tail=tail):
        rows.delete("operations", "rowid <= ?", last)


class Hand(Redacted):
    """The Tools port of SV-017 for one connection. `sid` is the name of its session."""

    def __init__(self, home: Home, store: Store, place: Place, sid: str) -> None:
        self.functions, self.size, self.phrases = home.functions, home.size, home.phrases
        self._known = home.known
        self._assistant = home.assistant
        self._store = store
        self._place = place
        self._sid = sid
        self._posed: Step | None = None
        """In a question of ours that the robot has not played to its end yet."""
        self._asked: Step | None = None
        self._agreed: Step | None = None
        store.post(place, _trim)

    # The question that we asked back

    def asked(self) -> None:
        self._asked, self._posed = self._posed, None

    def forget(self) -> None:
        self._asked = self._posed = self._agreed = None

    def settles(self, heard: str) -> bool:
        asked = self._asked
        self.forget()
        verdict = speech.verdict(heard) if asked else None
        self._agreed = asked if verdict else None
        return verdict is not None

    # The effect

    async def run(
        self, turn: int, live: Callable[[], bool], heard: str, calls: tuple[ToolCall, ...]
    ) -> str:
        if not calls:
            agreed, self._agreed = self._agreed, None
            return speech.LEFT if agreed is None else await self._act(turn, live, agreed)
        requests: list[_Request] = []
        for call in calls:
            request = self._request(call)
            if isinstance(request, str):
                return request
            requests.append(request)
        if all(request.action is Action.STATUS for request in requests):
            return await self._tell(requests)
        if len(requests) > 1:
            return speech.ONE_AT_A_TIME
        return await self._change(turn, live, heard, requests[0])

    def _request(self, call: ToolCall) -> _Request | str:
        """The gateway client has refused repeated members and numbers that are not finite.

        No other spelling matters: a number is only compared with the bounds.
        """
        given = call.arguments
        name, action, value = given.get("device"), given.get("action"), given.get("value")
        if call.name != NAME or given.keys() - {"device", "action", "value"}:
            return speech.CONFUSED
        if not isinstance(name, str) or not isinstance(action, str) or action not in {*Action}:
            return speech.CONFUSED
        if value is not None and (isinstance(value, bool) or not isinstance(value, int | float)):
            return speech.CONFUSED
        device, wanted = find(self._known, name), Action(action)
        if device is None:
            return speech.UNKNOWN
        if device.kind is Kind.SENSOR and wanted is not Action.STATUS:
            return speech.cannot(device)
        if wanted is Action.SET and value is None:
            return speech.CONFUSED
        if value is not None and not abs(value) <= 100:
            return speech.CONFUSED if device.kind is Kind.SENSOR else speech.out_of_bounds(device)
        return _Request(device, wanted, value)

    async def _tell(self, requests: list[_Request]) -> str:
        said: list[str] = []
        for request in requests:
            state = await self._assistant.read(request.device.entity)
            if state is None:
                return " ".join([*said, speech.UNAVAILABLE])
            said.append(speech.status(request.device, state))
        return " ".join(said)

    async def _change(
        self, turn: int, live: Callable[[], bool], heard: str, request: _Request
    ) -> str:
        """The state comes first. A change that nobody could check is not made."""
        device = request.device
        state = await self._assistant.read(device.entity)
        if state is None:
            return speech.UNAVAILABLE
        if not state.known:
            return speech.status(device, state)
        step = _step(request, state)
        if isinstance(step, str):
            return step
        meant = named(self._known, heard)
        strayed = len(meant) == 1 and meant[0] is not device
        if strayed or _doubtful(heard, request, step, state):
            self._posed = step
            return f"{speech.DOUBT} {speech.question(step)}"
        if step.holds(state):
            if step.level is None:
                self._posed = Step(device, not step.on)
            return speech.already(step)
        return await self._act(turn, live, step)

    async def _act(self, turn: int, live: Callable[[], bool], step: Step) -> str:
        """The one place with an effect. It is begun once for each turn, on disk, before it starts."""
        id, entity = f"{self._sid}:{turn}", step.device.entity
        service, data = step.service
        try:
            request = dumps([entity, service, data])
            operation = await begin(self._store, self._place, id, request)
        except StorageError:
            return speech.UNAVAILABLE
        outcome = operation.outcome
        if operation.fresh:
            # Without an await between the last look at the fence and the request.
            sent = await self._assistant.call(service, entity, data) if live() else Sent.REFUSED
            if sent is not Sent.UNCERTAIN:
                outcome = Outcome.DONE if sent is Sent.DONE else Outcome.NOT_DONE
                await self._settle(id, outcome)
        if outcome is Outcome.DONE:
            return speech.done(step)
        if outcome is Outcome.NOT_DONE:
            return speech.refused(step.device)
        state = await self._assistant.read(entity)
        if state is None:
            return speech.UNSURE
        if step.holds(state):
            await self._settle(id, Outcome.DONE)
            return speech.done(step)
        # It may still come, so it stays uncertain.
        return f"{speech.UNSURE} {speech.status(step.device, state)}"

    async def _settle(self, id: str, outcome: Outcome) -> None:
        try:
            await settle(self._store, self._place, id, outcome)
        except StorageError:
            pass  # It stays uncertain, which is safe. What is said is true all the same.


def _step(request: _Request, state: State) -> Step | str:
    """The absolute change that is asked for, or why there is none."""
    device, action, value = request.device, request.action, request.value
    if action in (Action.ON, Action.OFF):
        return Step(device, action is Action.ON)
    if action is Action.SET:
        assert value is not None
        wanted = value
    else:
        now = speech.level(device, state) if state.on else None
        if now is None:
            return speech.status(device, state)
        by = device.kind.move if value is None else value
        if by <= 0:
            return speech.CONFUSED
        wanted = now + by if action is Action.RAISE else now - by
    wanted = round(wanted * 2) / 2 if device.kind is Kind.CLIMATE else round(wanted)
    if not device.low <= wanted <= device.high:
        return speech.out_of_bounds(device)
    return Step(device, level=wanted)


def _doubtful(heard: str, request: _Request, step: Step, state: State) -> bool:
    """The recognizer takes "le" for "fel" and back. Do the words agree with the change?"""
    if speech.forbids(heard):
        return True
    ways = speech.ways(heard, power=step.level is None)
    if request.action is Action.SET:
        now = speech.level(request.device, state)
        assert step.level is not None
        if not ways:  # Then the number has to be theirs, and not from a tale or a note.
            return not speech.names_level(heard, step.level)
        if now is None or now == step.level:
            return len(ways) > 1
        return ways != {Way.UP if step.level > now else Way.DOWN}
    return ways != {Way.UP if request.action in (Action.ON, Action.RAISE) else Way.DOWN}
