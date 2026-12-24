"""The store works on a thread. While somebody waits for it, simulated time stands still here."""

import asyncio
from collections.abc import Callable
from typing import Any

import pytest

from mikrobi.storage.store import Place, Rows, Store
from tests.integration.v1.rig import Lab


@pytest.fixture(autouse=True)
def patient(monkeypatch: pytest.MonkeyPatch) -> None:
    waiting = 0
    run, io = Store.run, Lab._io

    async def counted[T](self: Store, place: Place, work: Callable[[Rows], T]) -> T:
        nonlocal waiting
        waiting += 1
        try:
            return await run(self, place, work)
        finally:
            waiting -= 1

    def busy(self: Lab) -> Any:
        return asyncio.sleep(0.000_2) if waiting else io(self)

    monkeypatch.setattr(Store, "run", counted)
    monkeypatch.setattr(Lab, "_io", busy)
