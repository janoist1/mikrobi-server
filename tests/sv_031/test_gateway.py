"""A tale may be longer than another reply, in tokens and in time."""

import pytest

from mikrobi.providers.gateway.client import TALE_US, TOTAL_US
from mikrobi.providers.gateway.stream import ATTEMPT_UNITS, MAX_TOKENS, TALE_TOKENS, TALE_UNITS
from tests.harness.clock import settle
from tests.sv_014.test_gateway import DONE, STOP, TEXT, Rig, delta, event, rig

__all__ = ["rig"]
pytestmark = pytest.mark.asyncio


def used(output: int) -> bytes:
    counts = {"prompt_tokens": 9, "completion_tokens": output, "total_tokens": 9 + output}
    return event(choices=[], usage=counts)


@pytest.mark.parametrize("tale", [True, False])
async def test_only_a_tale_may_be_long(rig: Rig, tale: bool) -> None:
    run, limit = rig.run, TALE_TOKENS if tale else MAX_TOKENS
    run.tale = tale
    async with rig.open() as gateway, run.session.open():
        run.begin(gateway)
        await settle()
        (request,) = rig.requests
        assert request["json"]["max_tokens"] == limit
        assert request["timeout"].total == (60 if tale else 20)
        usage = rig.service.directory.inspect_household_usage
        assert usage("south").reserved == (TALE_UNITS if tale else ATTEMPT_UNITS)
        rig.response.send(TEXT + STOP + used(limit) + DONE)
        await settle()
        assert run.error is None and run.text == ["Felhő"]
        assert usage("south").used == 1 + 9 + limit and not usage("south").reserved


async def test_a_tale_that_is_cut_off_at_its_limit_is_told(rig: Rig) -> None:
    run = rig.run
    run.tale = True
    async with rig.open() as gateway, run.session.open():
        run.begin(gateway)
        rig.response.send(TEXT + delta("length") + used(TALE_TOKENS) + DONE)
        await settle()
        assert run.error is None and run.text == ["Felhő"]


async def test_a_tale_has_more_time_and_no_more(rig: Rig) -> None:
    run = rig.run
    run.tale = True
    async with rig.open() as gateway, run.session.open():
        run.begin(gateway)
        await rig.clock.advance(TALE_US - 1)
        assert TALE_US > TOTAL_US and run.peer.sent == [] and not rig.response.closed
        await rig.clock.advance(1)
        assert run.peer.sent == ["cancel"] and rig.response.closed
