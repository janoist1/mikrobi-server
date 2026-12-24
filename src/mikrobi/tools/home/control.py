"""One conversation's hand on the devices of its household. The package contract has the rules."""

from collections.abc import Callable
from dataclasses import dataclass
from enum import StrEnum
from json import dumps

from mikrobi.identity.principals import Redacted
from mikrobi.language import pack
from mikrobi.providers.gateway.stream import ToolCall
from mikrobi.storage.operations import Outcome, begin, settle
from mikrobi.storage.store import Place, Rows, StorageError, Store
from mikrobi.tools.home import speech
from mikrobi.tools.home.devices import Device, DevicesError, Kind, find
from mikrobi.tools.home.heard import Heard, Way, understand, verdict
from mikrobi.tools.home.ports import Assistant, Sent
from mikrobi.tools.home.speech import State, Step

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


_POWER = (Action.ON, Action.OFF)
_WAYS = {Action.ON: Way.UP, Action.RAISE: Way.UP, Action.OFF: Way.DOWN, Action.LOWER: Way.DOWN}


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
            "speaks the result itself, so write nothing about the device, and no text at all if "
            "the user wants nothing else. If the user also wants something else, such as a tale, "
            "or answers your riddle, write that as text beside the call. Never say that a device "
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
                    f'"{pack.home.LOWER_BY_HALF}" is lower with 0.5.',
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
    """The Tools port of SV-017 for one connection. `sid` is the name of its session.

    `failed` gets the reason if the store does not take the record of a change.
    """

    def __init__(
        self,
        home: Home,
        store: Store,
        place: Place,
        sid: str,
        failed: Callable[[str], None] = lambda reason: None,
    ) -> None:
        self.functions, self.size, self.phrases = home.functions, home.size, home.phrases
        self._known = home.known
        self._assistant = home.assistant
        self._store = store
        self._place = place
        self._sid = sid
        self._failed = failed
        self._posed: Step | None = None
        """In a question of ours that the robot has not played to its end yet."""
        self._asked: Step | None = None
        self._agreed: Step | None = None
        self._repeated: Step | None = None
        self._times = 0
        store.post(place, _trim)

    # The question that we asked back

    def asked(self) -> None:
        self._asked, self._posed = self._posed, None

    def forget(self) -> None:
        self._asked = self._posed = self._agreed = self._repeated = None

    def settles(self, heard: str) -> bool:
        asked, repeated = self._asked, self._repeated
        self.forget()
        answer = verdict(heard) if asked else None
        self._agreed = asked if answer else None
        if asked and answer is None:
            self._repeated = repeated
        return answer is not None

    # The effect

    async def run(
        self, turn: int, live: Callable[[], bool], heard: str, calls: tuple[ToolCall, ...]
    ) -> str:
        if not calls:
            agreed, self._agreed = self._agreed, None
            return pack.home.LEFT if agreed is None else await self._act(turn, live, agreed)
        requests: list[_Request] = []
        for call in calls:
            request = self._request(call)
            if isinstance(request, str):
                return request
            requests.append(request)
        if all(request.action is Action.STATUS for request in requests):
            return await self._tell(requests)
        if len(requests) > 1:
            return pack.home.ONE_AT_A_TIME
        return await self._change(turn, live, heard, requests[0])

    def _request(self, call: ToolCall) -> _Request | str:
        """The gateway client has refused repeated members and numbers that are not finite.

        No other spelling matters: a number is only compared with the bounds.
        """
        given = call.arguments
        name, action, value = given.get("device"), given.get("action"), given.get("value")
        if call.name != NAME or given.keys() - {"device", "action", "value"}:
            return pack.home.CONFUSED
        if not isinstance(name, str) or not isinstance(action, str) or action not in {*Action}:
            return pack.home.CONFUSED
        if value is not None and (isinstance(value, bool) or not isinstance(value, int | float)):
            return pack.home.CONFUSED
        device, wanted = find(self._known, name), Action(action)
        if device is None:
            return pack.home.UNKNOWN
        if device.kind is Kind.SENSOR and wanted is not Action.STATUS:
            return pack.home.cannot(device.name)
        if wanted is Action.SET and value is None:
            return pack.home.CONFUSED
        if value is not None and not abs(value) <= 100:
            if device.kind is Kind.SENSOR:
                return pack.home.CONFUSED
            return speech.out_of_bounds(device)
        return _Request(device, wanted, value)

    async def _tell(self, requests: list[_Request]) -> str:
        said: list[str] = []
        for request in requests:
            state = await self._assistant.read(request.device.entity)
            if state is None:
                return " ".join([*said, pack.home.UNAVAILABLE])
            said.append(speech.status(request.device, state))
        return " ".join(said)

    async def _change(
        self, turn: int, live: Callable[[], bool], heard: str, request: _Request
    ) -> str:
        """The state comes first. A change that nobody could check is not made."""
        device = request.device
        state = await self._assistant.read(device.entity)
        if state is None:
            return pack.home.UNAVAILABLE
        if not state.known:
            return speech.status(device, state)
        words = understand(heard, self._known, device)
        if device.kind is Kind.CLIMATE and not state.on and request.action not in _POWER:
            return self._ask(Step(device), pack.home.thermostat_is_off(device.name))
        step = _step(request, state, words)
        if isinstance(step, str):
            return step
        if _doubtful(words, request, step, state):
            return self._ask(step, f"{pack.home.DOUBT} {speech.question(step)}")
        if not step.holds(state):
            return await self._act(turn, live, step)
        if step.level is None:
            return self._ask(Step(device, not step.on), speech.already(step))
        return speech.already(step)

    def _ask(self, step: Step, question: str) -> str:
        """The same question a third time in a row would only go round in circles."""
        times = self._times + 1 if step == self._repeated else 1
        if times > 2:
            self._repeated = None
            return pack.home.GIVEN_UP
        self._posed = self._repeated = step
        self._times = times
        return question

    async def _act(self, turn: int, live: Callable[[], bool], step: Step) -> str:
        """The one place with an effect. It is begun once for each turn, on disk, before it starts."""
        id, entity = f"{self._sid}:{turn}", step.device.entity
        service, data = step.service
        try:
            request = dumps([entity, service, data])
            operation = await begin(self._store, self._place, id, request)
        except StorageError as error:
            self._failed(error.reason)
            return pack.home.UNRECORDED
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
            return pack.home.refused(step.device.name)
        state = await self._assistant.read(entity)
        if state is None:
            return pack.home.UNSURE
        if step.holds(state):
            await self._settle(id, Outcome.DONE)
            return speech.done(step)
        # It may still come, so it stays uncertain.
        return f"{pack.home.UNSURE} {speech.status(step.device, state)}"

    async def _settle(self, id: str, outcome: Outcome) -> None:
        try:
            await settle(self._store, self._place, id, outcome)
        except StorageError:
            pass  # It stays uncertain, which is safe. What is said is true all the same.


def _step(request: _Request, state: State, words: Heard) -> Step | str:
    """The absolute change that is asked for, or why there is none."""
    device, action, value = request.device, request.action, request.value
    if action in _POWER:
        return Step(device, action is Action.ON)
    if action is Action.SET:
        assert value is not None
        wanted = value
    else:
        now = speech.level(device, state) if state.on else None
        if now is None:
            return speech.status(device, state)
        by = _by(request)
        if by <= 0:
            return pack.home.CONFUSED
        wanted = now + by if action is Action.RAISE else now - by
        if by <= device.kind.move and not words.levels:  # "A bit more" goes as far as it can.
            wanted = min(max(wanted, device.low), device.high)
    if words.limit and _WAYS.get(action, words.limit) is words.limit:
        wanted = device.high if words.limit is Way.UP else device.low
    wanted = round(wanted * 2) / 2 if device.kind is Kind.CLIMATE else round(wanted)
    if not device.low <= wanted <= device.high:
        return speech.out_of_bounds(device)
    return Step(device, level=wanted)


def _by(request: _Request) -> float:
    return request.device.kind.move if request.value is None else request.value


def _doubtful(words: Heard, request: _Request, step: Step, state: State) -> bool:
    """The recognizer takes "down" for "up" and back. Do the words agree with the change?"""
    if words.refused or words.astray:
        return True
    if step.level is None:
        return words.power != {_WAYS[request.action]}
    if request.action is not Action.SET:
        if words.move != {_WAYS[request.action]} or words.limit not in (None, *words.move):
            return True
        return bool(words.levels) and words.levels.isdisjoint({_by(request), step.level})
    if words.limit:
        return not words.move <= {words.limit}
    now = speech.level(request.device, state)
    if now is None or now == step.level:
        return step.level not in words.levels or len(words.move) > 1
    agrees = words.move == {Way.UP if step.level > now else Way.DOWN}
    if step.level in words.levels:
        return bool(words.move) and not agrees
    # A difference, from which the model has worked out the level, or no number at all.
    return not agrees or (
        bool(words.levels) and round(abs(step.level - now), 1) not in words.levels
    )
