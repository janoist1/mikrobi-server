"""The only door to a real gateway. The offline run never comes near it.

Pre: the owner's flag, a unit cap that covers at least one attempt, and an
endpoint and key from the environment. All of them, or nothing is opened.
Inv: the cap counts booked units, over all candidates of the process. An
attempt books ATTEMPT_UNITS before it sends and then what the gateway reported.
That bounds the spend only while a report within the reserve arrives, so the
first model attempt without one ends the whole run. What remains uncovered is
that one attempt: it can cost more than its reserve, by an unknown amount. Only
the model is real. Speech, recognition, synthesis and output stay doubles, no proposed
action is executed, and only the synthetic requests are sent.
"""

from collections.abc import AsyncIterator, Mapping
from contextlib import asynccontextmanager
from dataclasses import dataclass

from mikrobi.identity.admission import AccessControl
from mikrobi.identity.principals import Redacted
from mikrobi.providers.gateway.client import Config, Gateway, open_gateway
from mikrobi.providers.gateway.stream import ATTEMPT_UNITS
from mikrobi.sessions.core.ports import Clock

ENDPOINT = "MIKROBI_BENCH_GATEWAY_URL"
KEY = "MIKROBI_BENCH_GATEWAY_KEY"


class LiveRefused(Exception):
    """Fixed diagnostic only."""


@dataclass(frozen=True, slots=True, repr=False)
class Permit(Redacted):
    """Cannot exist without the owner's flag, a spend cap and a usable endpoint and key."""

    owner_approved: bool
    cap_units: int
    endpoint: str
    key: str

    def __post_init__(self) -> None:
        if self.owner_approved is not True:
            raise LiveRefused("live access needs the owner's flag")
        # Opening a session costs one unit as well.
        if type(self.cap_units) is not int or self.cap_units <= ATTEMPT_UNITS:
            raise LiveRefused("live access needs a spend cap that covers one attempt")
        try:
            Config(self.endpoint, "model", self.key)
        except ValueError:
            pass
        else:
            return
        raise LiveRefused("live access needs a valid endpoint and key")


def authorize(
    *, owner_approved: bool, cap_units: int | None, environ: Mapping[str, str]
) -> Permit | None:
    """None means offline. A request for live access that lacks anything is refused."""
    if not owner_approved and cap_units is None:
        return None
    return Permit(owner_approved, cap_units or 0, environ.get(ENDPOINT, ""), environ.get(KEY, ""))


@asynccontextmanager
async def open_model(
    permit: Permit, model: str, access: AccessControl, clock: Clock
) -> AsyncIterator[Gateway]:
    async with open_gateway(Config(permit.endpoint, model, permit.key), access, clock) as gateway:
        yield gateway
