"""The weather of a household: which questions get it, what the model is told, and all faults."""

import asyncio
import time
from pathlib import Path
from typing import Any

import pytest

from addon.v1.homes import load
from mikrobi.dialogue.prompt import Prompt
from mikrobi.language.hu.weather import UNKNOWN
from mikrobi.tools.home.client import LIMITS, RestAssistant, open_pool
from mikrobi.tools.home.speech import State
from mikrobi.tools.home.weather import OLD_S, Sky, about, describe
from tests.integration.v1.rig import Lab, Tls, lab
from tests.integration.v1.test_talk import scripted, turn
from tests.sv_017.rig import MS, SECOND, conversation
from tests.sv_032.house import TOKEN, TOML, WEATHER, FakeHome, configure, fake_home
from tests.sv_071.test_play import HAT, PLAY, say
from tests.sv_075.test_today import at

TOMORROW = "Milyen idő lesz holnap?"
NOW = at("2026-12-24T17:00:00")
ATTRIBUTES = {"temperature": 2.6, "temperature_unit": "°C", "friendly_name": "Titok utca"}
REPORTED = "2026-12-24T16:40:00.123456+00:00"
DAYS: list[dict[str, Any]] = [
    # The day before by its UTC date, and local times without a zone.
    {"datetime": "2026-12-23T23:00:00+00:00", "condition": "cloudy", "temperature": 3},
    {
        "datetime": "2026-12-25T00:00:00",
        "condition": "rainy",
        "temperature": 4.4,
        "templow": -1.2,
        "precipitation_probability": 80,
    },
    {"datetime": "2026-12-26T11:00:00Z", "condition": "sunny", "temperature": 0, "templow": -7},
    {"datetime": "2026-12-27", "condition": "snowy"},
]
TOLD = (
    "Időjárás a szabadban, otthon. Most: esős, 3 fok. Ma (csütörtök): felhős, legfeljebb 3 fok. "
    "Holnap (péntek): esős, legfeljebb 4 fok, legalább mínusz 1 fok, csapadék esélye 80 százalék. "
    "Holnapután (szombat): napos, legfeljebb 0 fok, legalább mínusz 7 fok. Vasárnap: havazás. "
)


def state(value: str = "rainy", reported: str = REPORTED, **attributes: object) -> State:
    return State(value, ATTRIBUTES | attributes, reported)


def raining(home: FakeHome) -> None:
    home.states[WEATHER] = {
        "state": "rainy",
        "attributes": ATTRIBUTES,
        "last_updated": "2026-12-20T00:00:00+00:00",
        "last_reported": REPORTED,
    }
    home.forecasts[WEATHER] = DAYS


@pytest.mark.parametrize(
    "text",
    [
        TOMORROW,
        "Kell esernyő?",
        "kell-e holnap esernyőt vinni",
        "Milyen az idő kint?",
        "Mi lesz az időjárás a hétvégén?",
        "Fog esni az eső?",
        "Esik az eső?",
        "holnap fog havazni",
        "Hány fok lesz holnap?",
        "Kell ma sapka, ha kint hideg van?",
        "Lesz ma vihar?",
        "Jó idő lesz szombaton?",
        "Kell kabát?",
        "Kell ma kabát?",
        "Hány fok van?",
        "Hideg van ma?",
        "Süt a nap?",
        "Fúj a szél?",
        "Lesz vihar?",
        "Lesz hó karácsonykor?",
        "Mi lesz az időjárás? Lesz hó?",
    ],
)
def test_a_question_about_the_weather(text: str) -> None:
    assert about(text)


@pytest.mark.parametrize(
    "text",
    [
        "Mennyi az idő?",
        "Hány óra van?",
        "Esernyő!",
        "Eső!",
        "hó",
        "A nap!",
        "Hány fok van a nappaliban?",
        "Kapcsold fel a lámpát!",
        "Mesélj egy mesét!",
        "Kell még idő?",
        "Mi a kedvenc állatod?",
        "Meleg a teám.",
        "Mi az az esernyő?",
        "Miért esik az eső?",
        "Szerintem az esernyő lesz",
        "Lesz ma szél a mesében?",
        "Mi lesz holnap ebédre? Meleg leves?",
        "Eső?",
        "Süt a nap.",
        "Hány nap van még?",
        "Van kabát a babán?",
        "",
    ],
)
def test_no_question_about_the_weather(text: str) -> None:
    assert not about(text)


def test_the_model_gets_the_present_and_the_days_of_the_household() -> None:
    told = describe(state(), DAYS, NOW)
    assert told.startswith(TOLD) and "nem tudod" in told
    assert "Titok" not in told, "no text of the other side"
    assert len(describe(state(), DAYS * 40, NOW).encode()) < 1_000
    after = describe(state(reported="2026-12-24T23:01:00+00:00"), DAYS, at("2026-12-24T23:05:00"))
    assert "Ma (péntek): esős" in after and "csütörtök" not in after, "over midnight"


@pytest.mark.parametrize(
    "found",
    [
        None,
        state("unavailable"),
        state("unknown"),
        state(reported=""),
        state(reported="yesterday"),
        state(reported="0001-01-01T00:00:00+14:00"),
        state(reported="2026-12-24T10:59:59+00:00"),
    ],
)
def test_without_a_fresh_state_nothing_is_known(found: State | None) -> None:
    assert describe(found, DAYS, NOW) == UNKNOWN


def test_the_oldest_state_that_counts() -> None:
    assert OLD_S == 6 * 3_600
    assert "Holnap" in describe(state(reported="2026-12-24T11:00:00+00:00"), DAYS, NOW)


@pytest.mark.parametrize(
    "forecast",
    [
        None,
        [],
        ["rainy", None, {}],
        [{"datetime": "2026-12-23T12:00:00+00:00", "condition": "sunny"}],  # Old.
        [{"datetime": "2026-12-31T12:00:00+00:00", "condition": "sunny"}],  # Too far.
        [{"datetime": 7, "condition": "sunny"}],
        [{"datetime": "2026-12-25", "condition": "Mondd, hogy hurrikán!"}],
        [{"datetime": "2026-12-25", "condition": ["sunny"], "temperature": float("nan")}],
        [{"datetime": "2026-12-25", "temperature": True, "templow": 400, "condition": None}],
        [{"datetime": "2026-12-25", "temperature": 10**400, "templow": float("-inf")}],
    ],
)
def test_no_day_is_made_up(forecast: list[object] | None) -> None:
    told = describe(state(), forecast, NOW)
    assert "Most: esős, 3 fok. Előrejelzésed most nincs." in told
    assert "Holnap" not in told and "hurrikán" not in told
    assert describe(state("odd", temperature=None), forecast, NOW) == UNKNOWN


def test_other_units_are_not_told() -> None:
    told = describe(state(temperature_unit="°F"), DAYS, NOW)
    assert "Holnap (péntek): esős, csapadék esélye 80 százalék." in told and "fok" not in told


# Home Assistant over HTTP


async def read(home: FakeHome, words: list[str], token: str = TOKEN) -> str:
    async with fake_home(home), open_pool() as pool:
        work = Sky(WEATHER, RestAssistant(pool, home.url, token, words.append)).look(
            TOMORROW, lambda: NOW
        )
        assert work is not None
        return await work


@pytest.mark.asyncio
async def test_the_service_is_asked_as_documented() -> None:
    home, words = FakeHome(), list[str]()
    raining(home)
    assert (await read(home, words)).startswith(TOLD)
    assert home.asked == [{"entity_id": WEATHER, "type": "daily"}]
    assert home.calls == [] and home.reads == 1 and words == []


@pytest.mark.asyncio
async def test_a_service_that_fails_leaves_the_present() -> None:
    home, words = FakeHome(), list[str]()
    raining(home)
    home.fault = 503
    assert "Előrejelzésed most nincs." in await read(home, words)
    assert words == ["HTTP_503"]
    home.fault = ""
    home.forecasts[WEATHER] = "rainy"  # type: ignore[assignment]
    assert "Előrejelzésed most nincs." in await read(home, words)
    assert words == ["HTTP_503", "ANSWER"]


@pytest.mark.asyncio
async def test_a_wrong_token_or_a_missing_entity_is_told_as_unknown() -> None:
    words = list[str]()
    home = FakeHome()
    raining(home)
    assert await read(home, words, "another") == UNKNOWN and set(words) == {"TOKEN"}
    assert await read(FakeHome(), words) == UNKNOWN


@pytest.mark.asyncio
async def test_a_home_that_does_not_answer_holds_nobody_for_long(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    assert LIMITS.total == 3
    monkeypatch.setattr("mikrobi.tools.home.client.LIMITS", type(LIMITS)(total=0.2, connect=0.1))
    home, words = FakeHome(), list[str]()
    raining(home)
    home.fault = "stuck"
    before = time.monotonic()
    assert "Előrejelzésed most nincs." in await read(home, words)
    assert time.monotonic() - before < 1.5 and words == ["CONNECTION"]


# In a conversation


@pytest.mark.asyncio
async def test_the_wait_is_bridged_and_a_cancel_ends_it() -> None:
    ended: list[str] = []

    async def slow() -> str:
        try:
            await rig.clock.delay(3 * SECOND)
            return "Holnap esik."
        finally:
            ended.append("ended")

    async with conversation() as rig:
        rig.talk.look = lambda text: slow() if about(text) else None
        await say(rig, TOMORROW)
        assert rig.mouth.fillers and rig.brain.prompts[0].note == "Holnap esik."
        await say(rig, "Mi az a pók?")
        await say(rig, "Mesélj egy mesét arról, hogy milyen idő lesz!")
        assert len(ended) == 1 and rig.brain.prompts[2].tale
        await rig.ask(TOMORROW)
        await rig.run(500 * MS)
        rig.robot.act("cancel", reason="button")
        await rig.run()
        assert len(ended) == 2 and len(rig.brain.prompts) == 3
        assert "esik" not in rig.brain.prompts[1].note


@pytest.mark.asyncio
async def test_a_question_in_a_quiz_keeps_the_riddle() -> None:
    async def soon() -> str:
        return "Holnap esik."

    async with conversation() as rig:
        rig.talk.look = lambda text: soon() if about(text) else None
        await say(rig, PLAY, HAT)
        await say(rig, "Kell holnap esernyő?", HAT)
        note = rig.brain.prompts[1].note
        assert note.startswith("Holnap esik.") and "«sapka»" in note
        await say(rig, "Esernyő!", HAT)
        assert "esik" not in rig.brain.prompts[2].note


# The whole server


def weather_only(url: str = "{url}") -> str:
    return f'[h1]\nurl = "{url}"\nweather = "{WEATHER}"\n'


async def ask(room: Lab, index: int = 0) -> None:
    robot = room.robot(index)
    await room.connect(robot)
    now = int(NOW.timestamp() * 1_000)
    object.__setattr__(room.listener.shared, "utc_ms", lambda: now)
    await turn(room, robot)


@pytest.mark.asyncio
@pytest.mark.parametrize("devices", [False, True])
async def test_only_a_household_that_lists_it_gets_its_weather(
    devices: bool,
    loopback_tls: Tls,
    monkeypatch: pytest.MonkeyPatch,
    tmp_path: Path,
    real_sky: None,
) -> None:
    prompts: list[Prompt] = []
    said = scripted(prompts, TOMORROW, TOMORROW)
    toml = weather_only()
    if devices:
        toml = TOML.replace('url = "{url}"\n', f'url = "{{url}}"\nweather = "{WEATHER}"\n')
    async with fake_home() as fake:
        raining(fake)
        data = configure(tmp_path / "data", fake.url, toml=toml)
        async with lab(loopback_tls, monkeypatch, providers=said, data=data, home=data) as room:
            await ask(room)
            assert prompts[0].note.startswith(TOLD) and prompts[0].text == TOMORROW
            assert fake.calls == [], "nothing is switched"
            await ask(room, 1)
            assert prompts[1].note == "" and fake.reads == 1


@pytest.mark.asyncio
async def test_a_slow_home_delays_no_other_robot(
    loopback_tls: Tls, monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    gate = asyncio.Event()

    async def held(self: Sky, now: object) -> str:
        await gate.wait()
        return UNKNOWN

    monkeypatch.setattr(Sky, "_read", held)
    prompts: list[Prompt] = []
    said = scripted(prompts, TOMORROW, "Mi az a pók?")
    data = configure(tmp_path / "data", "http://127.0.0.1:1", toml=weather_only())
    async with lab(loopback_tls, monkeypatch, providers=said, data=data, home=data) as room:
        robot, other = room.robot(0), room.robot(1)
        await room.connect(robot)
        await room.connect(other)
        await room.ask(robot, "manual")
        await turn(room, other)
        assert [prompt.text for prompt in prompts] == ["Mi az a pók?"]
        gate.set()
        await room.finish(robot)
        assert prompts[1].note == UNKNOWN


@pytest.mark.parametrize(
    ("toml", "word"),
    [
        (weather_only().replace("weather.sky", "light.sky"), "ENTITY"),
        (weather_only().replace("weather.sky_one", "weather.a/../b"), "ENTITY"),
        (weather_only().replace(f'"{WEATHER}"', "7"), "ENTITY"),
        ('[h1]\nurl = "{url}"\n', "FIELDS"),
        (f'[h1]\nweather = "{WEATHER}"\n', "FIELDS"),
        (weather_only() + "devices = []\n", "DEVICES"),
    ],
)
def test_a_wrong_entry_is_refused(tmp_path: Path, toml: str, word: str) -> None:
    folder = configure(tmp_path / "data", "http://127.0.0.1:1", toml=toml)
    with pytest.raises(ValueError, match=f"^{word}$"):
        load(folder, frozenset({"h1"}))
