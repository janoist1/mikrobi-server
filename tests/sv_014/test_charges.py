"""What a failed request costs, and which failures are those of the service."""

import pytest

from mikrobi.providers.gateway.stream import ATTEMPT_UNITS
from tests.harness.clock import settle
from tests.sv_014.test_gateway import GOOD, Response, Rig

pytestmark = pytest.mark.asyncio


@pytest.fixture
def rig(monkeypatch: pytest.MonkeyPatch) -> Rig:
    return Rig(monkeypatch)


@pytest.mark.parametrize(
    "status,charged",
    [*((code, False) for code in (400, 401, 403, 404, 429)), (408, True), (500, True), (503, True)],
)
async def test_a_refused_request_costs_nothing(rig: Rig, status: int, charged: bool) -> None:
    rig.response.status = status
    async with rig.open() as gateway, rig.run.session.open():
        rig.run.begin(gateway)
        await settle()
        usage = rig.service.directory.inspect_device_usage("sim")
        assert rig.run.error and usage.reserved == 0
        assert usage.used == 1 + charged * ATTEMPT_UNITS
    assert rig.told == [False]


async def test_only_the_service_is_blamed(rig: Rig) -> None:
    """Neither for a turn that somebody cancels nor for our own full queue."""
    cancelled, full, good = rig.run, rig.device("robot-0"), rig.device("robot-1")
    full.accept = False
    async with rig.open() as gateway, cancelled.session.open(), full.session.open():
        cancelled.begin(gateway)
        await settle()
        assert cancelled.session.cancel(cancelled.fence, "cancel")
        await settle()
        rig.response = Response()
        full.begin(gateway)
        rig.response.send(GOOD)
        await settle()
        assert full.error and rig.told == []
        async with good.session.open():
            rig.response = Response()
            good.begin(gateway)
            rig.response.send(GOOD)
            await settle()
            assert good.text and rig.told == [True]
