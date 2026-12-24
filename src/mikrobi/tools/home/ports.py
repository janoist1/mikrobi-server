"""The other side of a home, for the adapter in client.py and the doubles."""

from collections.abc import Mapping
from enum import StrEnum
from typing import Protocol

from mikrobi.tools.home.speech import State


class Sent(StrEnum):
    DONE = "done"
    REFUSED = "refused"
    """Nothing happened."""
    UNCERTAIN = "uncertain"


class Assistant(Protocol):
    """No method raises for a fault of the network or of the other side."""

    async def read(self, entity: str) -> State | None: ...

    async def call(self, service: str, entity: str, data: Mapping[str, object]) -> Sent:
        """Pre: `entity` is allowed. Asked once, whatever happens."""
        ...
