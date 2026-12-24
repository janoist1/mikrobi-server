"""Open faults that only show when the parts meet. Each test is the smallest evening with one.

They are strict: whoever repairs a fault has to remove its mark.
"""

from pathlib import Path

import pytest

from tests.integration.v1.rig import Tls
from tests.sv_034.evening import evening, home
from tests.sv_034.test_evenings import BED, FOX, HAT, ON, ONE

pytestmark = pytest.mark.asyncio


@pytest.mark.parametrize("pause", ["two minutes", "good night", "restart"])
@pytest.mark.parametrize(
    "lamp",
    [
        False,
        pytest.param(
            True,
            marks=pytest.mark.xfail(
                strict=True,
                raises=AssertionError,
                reason="SV-034 fault 1: Modes forgets that the lamp only came between",
            ),
        ),
    ],
)
async def test_a_tale_goes_on_after_a_pause(
    loopback_tls: Tls, monkeypatch: pytest.MonkeyPatch, tmp_path: Path, pause: str, lamp: bool
) -> None:
    async with evening(loopback_tls, monkeypatch, tmp_path) as family:
        family.homes["h1"].lamp = "on"
        async with family.server(ONE):
            await family.say(ONE, "mesélj egy mesét", *FOX)
            if lamp:
                await family.say(ONE, "kapcsold le a lámpát", home("turn_off"))
            if pause == "good night":
                await family.say(ONE, "jó éjszakát")
            if pause != "restart":
                await family.silence(3)
                said = await family.say(ONE, "folytasd", "Hazament.")
        if pause == "restart":
            async with family.server(ONE):
                said = await family.say(ONE, "folytasd", "Hazament.")
        assert said.asked and said.asked.tale


@pytest.mark.xfail(
    strict=True,
    raises=AssertionError,
    reason="SV-034 fault 2: a request in the same words as one for the lamp is no part of a tale",
)
async def test_the_latest_tale_goes_on_and_not_the_one_before(
    loopback_tls: Tls, monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    both = "kapcsold le a lámpát és mesélj egy mesét"
    async with evening(loopback_tls, monkeypatch, tmp_path) as family:
        family.homes["h1"].lamp = "on"
        async with family.server(ONE):
            await family.say(ONE, "mesélj egy mesét a kis rókáról", *FOX)
            await family.say(ONE, both, home("turn_off"))  # The model forgets the tale.
            await family.say(ONE, both, "Volt egy béka.")
            said = await family.say(ONE, "folytasd", "Elugrott.")
        assert said.asked and "béka" in said.asked.note


@pytest.mark.xfail(
    strict=True,
    raises=AssertionError,
    reason="SV-034 fault 3: the report of a riddle is dropped if the model used a device as well",
)
async def test_an_answer_and_the_lamp_in_one_sentence(
    loopback_tls: Tls, monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    async with evening(loopback_tls, monkeypatch, tmp_path) as family:
        async with family.server(ONE):
            await family.say(ONE, "kérdezz egy találós kérdést", HAT)
            said = await family.say(ONE, "a sapka és kapcsold fel a lámpát", BED, home("turn_on"))
            assert said.text.startswith("Ügyes! Négy lába van"), "the next riddle was asked"
            said = await family.say(ONE, "ágy", BED)
        assert said.asked and "«ágy»" in said.asked.note


@pytest.mark.xfail(
    strict=True,
    raises=AssertionError,
    reason="SV-034 fault 4: what the robot says about the lamp becomes the end of the tale",
)
async def test_the_lamp_is_no_part_of_the_tale(
    loopback_tls: Tls, monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    async with evening(loopback_tls, monkeypatch, tmp_path) as family:
        async with family.server(ONE):
            said = await family.say(
                ONE, "mesélj egy mesét és kapcsold fel a lámpát", *FOX, home("turn_on")
            )
            assert said.text.endswith(ON)
            said = await family.say(ONE, "folytasd", "Hazament.")
        assert said.asked and "Egy este elindult.»" in said.asked.note
