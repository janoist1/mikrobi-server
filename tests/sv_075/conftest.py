"""The store works on a thread here too."""

import asyncio
from collections.abc import Callable
from datetime import datetime

import pytest

from mikrobi.tools.home.weather import Sky
from tests.integration.v1.rig import Lab
from tests.sv_032.test_server import real_io as real_io
from tests.sv_060.conftest import patient as patient


@pytest.fixture
def real_sky(monkeypatch: pytest.MonkeyPatch) -> None:
    """The requests to the fake home work in real time, so virtual time waits for them."""
    running: list[int] = []
    read, io = Sky._read, Lab._io

    async def counted(self: Sky, now: Callable[[], datetime]) -> str:
        running.append(1)
        try:
            return await read(self, now)
        finally:
            running.pop()

    monkeypatch.setattr(Sky, "_read", counted)
    monkeypatch.setattr(Lab, "_io", lambda self: asyncio.sleep(0.000_2) if running else io(self))
