"""A robot whose hearing can be tuned, as contracts/tools/tuning says."""

from dataclasses import dataclass, field
from typing import Any

from tests.integration.v1.rig import Lab
from tests.integration.v1.robot import Robot
from tests.pr_005.model import Message

TOOLS = ("status", "volume", "audio.get", "audio.set")


def knob(name: str, unit: str, usual: int, low: int, high: int, step: int) -> dict[str, Any]:
    values = {"value": usual, "wanted": usual, "default": usual}
    return {"name": name, "unit": unit, **values, "min": low, "max": high, "step": step}


@dataclass
class Ears:
    robot: Robot
    knobs: list[dict[str, Any]] = field(
        default_factory=lambda: [
            knob("speech_gain", "percent", 300, 100, 1600, 50),
            knob("hold", "ms", 200, 100, 1000, 50),
            knob("wake_a", "permille", 853, 500, 990, 5),
        ]
    )
    revision: int = 7
    talks: bool = False
    refuses: str | None = None
    """The status of every change, without any effect."""
    silent: set[str] = field(default_factory=set)
    """The calls whose answer gets lost."""

    def __post_init__(self) -> None:
        robot, usual, tell = self.robot, self.robot.answer, self.robot.tell

        def answer(call: Message) -> dict[str, Any]:
            return self.told(call) if call["name"].startswith("audio.") else usual(call)

        def told(kind: str, **fields: Any) -> None:
            if kind != "result" or robot.last("call")["name"] not in self.silent:
                tell(kind, **fields)

        robot.answer = answer
        robot.tell = told  # type: ignore[method-assign]

    def told(self, call: Message) -> dict[str, Any]:
        args = call["args"]
        if call["name"] == "audio.get":
            data: dict[str, Any] = {"revision": self.revision, "values": self.knobs}
            return {"status": "ok", "data": data}
        if self.refuses:
            return {"status": self.refuses}
        if args["revision"] != self.revision:
            return {"status": "invalid"}
        data = {"waits": self.talks}
        for found in self.knobs:
            if "factory" in args or found["name"] == args["name"]:
                found["wanted"] = args.get("value", found["default"])
                data |= {} if "factory" in args else {"value": found["value"]}
        self.revision += 1
        if not self.talks:
            self.rest()
        return {"status": "ok", "data": data | {"revision": self.revision}}

    def rest(self) -> None:
        """The turn is over."""
        self.talks = False
        for found in self.knobs:
            found["value"] = found["wanted"]

    @property
    def values(self) -> list[int]:
        return [found["value"] for found in self.knobs]

    @property
    def changes(self) -> list[dict[str, Any]]:
        """What the server asked for, without the revisions."""
        asked = [m["args"] for m in self.robot.log if m["type"] == "call"]
        return [{k: v for k, v in args.items() if k != "revision"} for args in asked if args]


async def listening(room: Lab, index: int = 0) -> Ears:
    ears = Ears(room.robot(index))
    await room.connect(ears.robot)
    ears.robot.tell("capabilities", revision=1, tools=[*TOOLS])
    await room.rest()
    return ears
