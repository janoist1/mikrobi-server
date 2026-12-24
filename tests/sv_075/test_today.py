"""The date and the time that the model is told, in the time zone of the household."""

from datetime import UTC, datetime
from zoneinfo import ZoneInfo

import pytest

from addon.v1.connection import HERE
from mikrobi.dialogue.prompt import PERSONA_BYTES, Prompt
from mikrobi.dialogue.prompt.today import today
from mikrobi.dialogue.turn.history import json_bytes
from mikrobi.dialogue.turn.turn import TEXT_BYTES
from mikrobi.providers.gateway import client
from tests.integration.v1.rig import Tls, lab
from tests.integration.v1.test_talk import scripted, turn
from tests.sv_017.rig import conversation
from tests.sv_071.test_play import say

XMAS = "Mennyit kell még aludni karácsonyig?"


def at(utc: str) -> datetime:
    return datetime.fromisoformat(utc).replace(tzinfo=UTC).astimezone(HERE)


@pytest.mark.parametrize(
    ("utc", "said"),
    [
        ("2026-12-23T22:59:59", "2026. december 23., szerda, 23 óra 59 perc"),
        ("2026-12-23T23:00:00", "2026. december 24., csütörtök, 0 óra 0 perc"),
        ("2026-12-31T23:00:00", "2027. január 1., péntek, 0 óra 0 perc"),
        ("2028-02-28T23:30:00", "2028. február 29., kedd, 0 óra 30 perc"),
        # The clocks go forward at 2 and back at 3.
        ("2027-03-28T00:59:00", "2027. március 28., vasárnap, 1 óra 59 perc"),
        ("2027-03-28T01:00:00", "2027. március 28., vasárnap, 3 óra 0 perc"),
        ("2027-10-31T00:59:00", "2027. október 31., vasárnap, 2 óra 59 perc"),
        ("2027-10-31T01:00:00", "2027. október 31., vasárnap, 2 óra 0 perc"),
        ("2027-07-01T22:00:00", "2027. július 2., péntek, 0 óra 0 perc"),
    ],
)
def test_the_time_is_the_one_on_the_wall(utc: str, said: str) -> None:
    assert HERE == ZoneInfo("Europe/Budapest")
    told = today(at(utc), "Hány óra van?")
    assert told.startswith(f"Most {said} van.") and "aludni" not in told


@pytest.mark.parametrize(
    ("utc", "said"),
    [
        ("2026-12-01T12:00:00", "még 23 éjszakát kell aludni"),
        ("2026-12-22T22:59:00", "még 2 éjszakát"),
        ("2026-12-22T23:00:00", "még 1 éjszakát"),
        ("2026-12-23T23:00:00", "Ma van szenteste."),
        ("2026-12-24T23:00:00", "Ma karácsony van."),
        ("2026-12-26T22:59:00", "Ma karácsony van."),
        ("2026-12-26T23:00:00", "még 362 éjszakát"),
        ("2027-12-27T12:00:00", "még 363 éjszakát"),  # A leap year follows.
        ("2027-03-27T12:00:00", "még 272 éjszakát"),  # Over both changes of the clock.
    ],
)
def test_the_nights_until_christmas(utc: str, said: str) -> None:
    assert said in today(at(utc), XMAS)


@pytest.mark.asyncio
async def test_each_question_gets_its_own_time_over_midnight(
    loopback_tls: Tls, monkeypatch: pytest.MonkeyPatch
) -> None:
    prompts: list[Prompt] = []
    said = scripted(prompts, "Milyen nap van ma?", XMAS)
    async with lab(loopback_tls, monkeypatch, providers=said) as room:
        robot = room.robot()
        await room.connect(robot)
        for utc, told in (
            ("2026-12-22T22:59:59", "2026. december 22., kedd, 23 óra 59 perc"),
            ("2026-12-22T23:00:01", "2026. december 23., szerda, 0 óra 0 perc"),
        ):
            now = int(at(utc).timestamp() * 1_000)
            object.__setattr__(room.listener.shared, "utc_ms", lambda now=now: now)
            await turn(room, robot)
            system, *_, note, question = prompts[-1].messages()
            assert note["content"].startswith(f"Jegyzet: Most {told}")
            assert question["content"] == prompts[-1].text and told not in system["content"]
        assert "még 1 éjszakát" in prompts[-1].now
        assert prompts[0].messages()[0] == prompts[1].messages()[0], "a provider can cache it"


@pytest.mark.asyncio
@pytest.mark.parametrize("letters", [100, 2_200, 2_290])
async def test_a_long_question_goes_before_the_time(letters: int) -> None:
    async with conversation() as rig:
        rig.talk.persona = "a" * (PERSONA_BYTES - 2)
        rig.talk.today = lambda question: today(at("2026-11-26T22:55:00"), XMAS)
        await say(rig, "Kérdezz egy találós kérdést!")
        assert rig.brain.prompts[0].now and rig.brain.prompts[0].note
        await say(rig, "ő" * letters)
        prompt = rig.brain.prompts[1]
        assert bool(prompt.now) is (letters < 2_250)
        assert sum(map(json_bytes, (prompt.now, prompt.context, prompt.text))) <= TEXT_BYTES + 2
        client._request("m" * 100, prompt, ())  # Raises when it is too long.
