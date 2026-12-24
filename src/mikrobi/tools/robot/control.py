"""Carrying out what speech.py has found, on one connected robot."""

from collections.abc import Callable, Coroutine
from dataclasses import dataclass
from typing import Any, Protocol

from .speech import (
    FAILED,
    HAND_BATTERY,
    HAND_VOLUME,
    SILENT,
    UNMEASURED,
    Battery,
    Request,
    Volume,
    changed,
    charge,
    find,
    loudness,
    same,
)


@dataclass(frozen=True, slots=True)
class State:
    level: int
    battery: int | None = None
    charging: bool = False


class Hands(Protocol):
    """The robot of this conversation. Every call ends within a few seconds."""

    def can(self, name: str) -> bool: ...

    async def state(self) -> State | None:
        """None if the robot did not say."""
        ...

    async def set_volume(self, level: int) -> int | None:
        """The level that the robot has now, or None if it is not known."""
        ...


def commands(hands: Callable[[], Hands | None]) -> Callable[[str], Coroutine[Any, Any, str] | None]:
    async def obey(asked: Request) -> str:
        robot = hands()
        if robot is None or not robot.can("volume" if isinstance(asked, Volume) else "status"):
            return HAND_BATTERY if isinstance(asked, Battery) else HAND_VOLUME
        state = await robot.state()
        if state is None:
            return FAILED if isinstance(asked, Volume) else SILENT
        if isinstance(asked, Battery):
            if state.battery is None:
                return UNMEASURED
            return charge(state.battery, state.charging)
        if not isinstance(asked, Volume):
            return loudness(state.level)
        level = asked.target(state.level)
        if level == state.level:
            return same(level)
        now = await robot.set_volume(level)
        if now is None:  # It may have done it all the same.
            state = await robot.state()
            now = level if state is not None and state.level == level else None
        return FAILED if now is None else changed(now)

    def command(text: str) -> Coroutine[Any, Any, str] | None:
        asked = find(text)
        return None if asked is None else obey(asked)

    return command
