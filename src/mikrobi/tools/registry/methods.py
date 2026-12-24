"""The closed set of method names and the typed base methods of contracts/tools/base."""

from collections.abc import Callable
from dataclasses import dataclass

from .types import Code, Result
from .wire import Object, canonical, opaque

# contracts/services/catalog.json decides the class. A registration cannot choose it.
READS = frozenset(
    "status audio.get schedule.list bag.scan bag.contents job.status".split(),
)
MUTATIONS = frozenset(
    """volume audio.set camera.capture wifi.setup schedule.set schedule.clear bag.select bag.rename
    bag.play bag.light bag.upload bag.remove job.cancel""".split(),
)


@dataclass(frozen=True, slots=True)
class Method:
    """`args` accepts exactly the declared shape. `data` returns the known members or None.

    `readback` names the read that shows the state which this mutation changes.
    """

    name: str
    args: Callable[[Object], bool]
    data: Callable[[Object], Object | None]
    readback: str | None = None

    def __post_init__(self) -> None:
        if self.name not in READS | MUTATIONS or self.mutates != (self.readback in READS):
            raise ValueError("unknown method, or a mutation without its read")

    @property
    def mutates(self) -> bool:
        return self.name in MUTATIONS

    def outcome(self, answer: Object) -> Result | None:
        """The definitive meaning of a device answer, None if it has none.

        The device stores nothing when it refuses (E3). Since a call is sent only once, a refusal
        proves that this operation did not run.
        """
        status, data = answer.get("status"), answer.get("data", {})
        if status in ("failed", "busy", "denied", "invalid"):
            return Result(Code.FAILED)
        if status == "unknown":
            return Result(Code.UNKNOWN if self.mutates else Code.FAILED)
        if not isinstance(data, dict):
            return None
        if status == "ok" and (known := self.data(data)) is not None:
            return Result(Code.OK, canonical(known) if known else None)
        if status == "accepted" and self.mutates and opaque(data.get("job_id")):
            return Result(Code.ACCEPTED, canonical({"job_id": data["job_id"]}))
        return None


def _percent(value: object) -> bool:
    return type(value) is int and 0 <= value <= 100


def _level(data: Object) -> Object | None:
    return {"level": data["level"]} if _percent(data.get("level")) else None


def _state(data: Object) -> Object | None:
    """A battery that is missing or makes no sense is not known. The level still counts."""
    known = _level(data)
    if known is not None and _percent(data.get("battery")):
        known["battery"] = data["battery"]
        known["charging"] = data.get("charging") is True
    return known


STATUS = Method("status", args=lambda args: not args, data=_state)
VOLUME = Method(
    "volume",
    args=lambda args: args.keys() == {"level"} and _percent(args["level"]),
    data=lambda data: _level(data) if "level" in data else {},
    readback="status",
)
