"""The page "Hallás" on the whole server, with robots that can be tuned."""

import asyncio
import re
from pathlib import Path

import pytest

from addon.supervisor.texts import KNOBS, TUNED, UNTIL
from mikrobi.tools.registry.registry import CAPACITY
from mikrobi.tools.robot.hearing import Tuned
from tests.integration.v1.rig import SECOND, Tls
from tests.integration.v1.test_talk import turn
from tests.pr_030.private import until
from tests.sv_026.ingress import Family, living
from tests.sv_033.ears import knob, listening

pytestmark = pytest.mark.asyncio


def revision(home: Family) -> str:
    found = re.search('name="revision" value="([0-9]+)"', home.parent.text)
    assert found is not None
    return found[1]


async def save(home: Family, name: str, value: object, **fields: str) -> str:
    """As the form of the last page does. What the page says afterwards."""
    form = {"robot": "h1d1", "revision": revision(home), "name": name, "value": str(value)}
    await home.parent.post("hearing", **form | fields)
    return home.parent.shown


async def test_the_page_shows_what_the_robot_says(
    loopback_tls: Tls, monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    async with living(loopback_tls, monkeypatch, tmp_path / "data") as home:
        ears = await listening(home.room)
        ears.knobs[0] |= {"value": 450, "wanted": 450}
        ears.knobs.append(knob("later", "percent", 1, 1, 9, 1))
        shown = await home.parent.get("hearing")
        assert "Most: 450%" in home.parent.shown and "Gyári: 300%." in home.parent.shown
        assert "Lehet: 100–1600%, 50 lépésenként." in home.parent.shown
        assert "Most: 200 ms" in home.parent.shown and "Most: 853 ezrelék" in home.parent.shown
        assert UNTIL in home.parent.shown and "later" not in shown
        for name in ("speech_gain", "hold", "wake_a"):
            assert all(text in home.parent.shown for text in KNOBS[name])
        assert KNOBS["wake_b"][0] not in home.parent.shown, "this robot has one phrase"
        # A browser would refuse the value of the image if it lies between two steps.
        steps = re.findall(r'min="(\d+)" max="(\d+)" step="(\w+)"', shown)
        assert steps == [("100", "1600", "50"), ("100", "1000", "50"), ("500", "990", "any")]
        assert ears.changes == []


async def test_a_change_is_shown_as_the_robot_confirms_it(
    loopback_tls: Tls, monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    async with living(loopback_tls, monkeypatch, tmp_path / "data") as home:
        ears = await listening(home.room)
        await home.parent.get("hearing")
        shown = await save(home, "speech_gain", 600)
        assert TUNED["saved"] in shown and "Most: 600%" in shown
        assert TUNED["saved"] in await save(home, "hold", 1000)
        assert TUNED["saved"] in await save(home, "wake_a", 500)
        assert ears.values == [600, 1000, 500]
        assert TUNED["saved"] in await save(home, "wake_a", 853)
        token, seen = home.parent.token, revision(home)
        await home.parent.post("hearing", token=token, robot="h1d1", revision=seen, factory="1")
        assert TUNED["saved"] in home.parent.shown and ears.values == [300, 200, 853]
        assert ears.changes[-1] == {"factory": True}


@pytest.mark.parametrize("value", [50, 1650, 301, "", "-300", "300.0", "٣٠٠", "1" * 11, "9" * 10])
async def test_a_value_that_is_not_allowed_never_reaches_the_robot(
    value: object, loopback_tls: Tls, monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    async with living(loopback_tls, monkeypatch, tmp_path / "data") as home:
        ears = await listening(home.room)
        await home.parent.get("hearing")
        assert TUNED["wrong"] in await save(home, "speech_gain", value)
        assert ears.changes == [] and ears.values[0] == 300


async def test_unknown_names_and_robots_are_missing(
    loopback_tls: Tls, monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    async with living(loopback_tls, monkeypatch, tmp_path / "data") as home:
        ears, other = await listening(home.room), await listening(home.room, 1)
        ears.knobs.append(knob("later", "percent", 1, 1, 9, 1))
        for name, robot in (("wake_b", "h1d1"), ("later", "h1d1"), ("hold", "h2d1")):
            await home.parent.get("hearing")
            await save(home, name, 5, robot=robot)
            assert home.parent.status == 404
        await home.parent.get("hearing?robot=h2d1")
        assert home.parent.status == 404, "a robot of the other household"
        await home.parent.get("conversations")
        await home.parent.post("hearing", factory="1")
        assert home.parent.status == 404
        assert ears.changes == other.changes == []


async def test_only_a_named_user_with_the_token_of_a_page_gets_here(
    loopback_tls: Tls, monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    async with living(loopback_tls, monkeypatch, tmp_path / "data") as home:
        ears = await listening(home.room)
        await home.parent.get("hearing")
        page = home.parent.text
        await save(home, "hold", 400, token="0" * 64)
        assert home.parent.status == 403
        home.parent.text, home.parent.headers = page, {"Sec-Fetch-Site": "cross-site"}
        await save(home, "hold", 400)
        assert home.parent.status == 403
        home.parent.text, home.parent.headers = page, {}
        await home.parent.get("hearing?robot=h1d1&name=hold&value=400&revision=7")
        assert ears.changes == [], "a GET changes nothing"
        home.state.readers = frozenset()
        await home.parent.get("hearing")
        assert home.parent.status == 403 and "Most:" not in home.parent.shown
        home.parent.text = page
        await save(home, "hold", 400)
        assert home.parent.status == 403 and ears.changes == []


async def test_an_old_page_overwrites_nothing(
    loopback_tls: Tls, monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    async with living(loopback_tls, monkeypatch, tmp_path / "data") as home:
        ears = await listening(home.room)
        await home.parent.get("hearing")
        old = home.parent.text
        await save(home, "hold", 400)
        home.parent.text = old
        shown = await save(home, "speech_gain", 600)
        assert TUNED["stale"] in shown and "Most: 400 ms" in shown
        assert ears.values == [300, 400, 853]


@pytest.mark.parametrize(
    ("status", "told"),
    [("invalid", "stale"), ("busy", "busy"), ("failed", "unsure"), ("unknown", "unsure")],
)
async def test_a_refusal_of_the_robot_has_its_reason(
    status: str,
    told: str,
    loopback_tls: Tls,
    monkeypatch: pytest.MonkeyPatch,
    tmp_path: Path,
) -> None:
    """Invalid: the value was good a moment ago, so the robot has changed after our read."""
    async with living(loopback_tls, monkeypatch, tmp_path / "data") as home:
        ears = await listening(home.room)
        await home.parent.get("hearing")
        ears.refuses = status
        shown = await save(home, "speech_gain", 600)
        assert TUNED[told] in shown and "Most: 300%" in shown


async def test_too_many_changes_are_told_as_such(
    loopback_tls: Tls, monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    """This server has no place for another change, so the robot is not even asked."""
    async with living(loopback_tls, monkeypatch, tmp_path / "data") as home:
        ears = await listening(home.room)
        desk = home.room.served(ears.robot).desk
        assert desk is not None
        for number in range(CAPACITY):
            assert isinstance(await desk.tune(ears.revision, ("hold", 300 + number % 2)), Tuned)
        await home.parent.get("hearing")
        assert TUNED["busy"] in await save(home, "hold", 400)
        assert len(ears.changes) == CAPACITY and ears.values[1] == 301


async def test_during_a_turn_the_page_tells_both_values(
    loopback_tls: Tls, monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    async with living(loopback_tls, monkeypatch, tmp_path / "data") as home:
        ears = await listening(home.room)
        ears.talks = True
        await home.parent.get("hearing")
        shown = await save(home, "hold", 400)
        assert TUNED["waits"] in shown
        assert "Most: 200 ms, a mostani válasz után: 400 ms" in shown
        ears.rest()
        await home.parent.get("hearing")
        assert "Most: 400 ms" in home.parent.shown and "után:" not in home.parent.shown


async def test_a_question_goes_on_while_somebody_tunes(
    loopback_tls: Tls, monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    async with living(loopback_tls, monkeypatch, tmp_path / "data") as home:
        ears = await listening(home.room)
        await home.parent.get("hearing")
        ears.robot.listen()
        await home.room.say(ears.robot, 400)
        assert TUNED["saved"] in await save(home, "hold", 400)
        await home.room.say(ears.robot)
        await home.room.say(ears.robot, 4_000, voiced=False)
        await home.room.finish(ears.robot)
        assert ears.robot.last("turn_end")["outcome"] == "ok"
        assert await turn(home.room, ears.robot) == "idle"


async def test_a_lost_answer_is_not_believed_and_blocks_nothing(
    loopback_tls: Tls, monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    async with living(loopback_tls, monkeypatch, tmp_path / "data") as home:
        ears = await listening(home.room)
        await home.parent.get("hearing")
        ears.silent = {"audio.set"}
        saving = asyncio.create_task(save(home, "hold", 400))
        await until(lambda: ears.changes != [])
        await home.room.run(3 * SECOND)
        shown = await saving
        assert TUNED["unsure"] in shown and "Most: 400 ms" in shown, "what the robot says now"
        ears.silent = set()
        assert TUNED["saved"] in await save(home, "hold", 450)

        # An open change of the hearing does not get in the way of the state, and the other way.
        desk = home.room.served(ears.robot).desk
        assert desk is not None
        ears.silent = {"audio.set", "volume"}
        desk.ask("audio.set", f'{{"revision":{ears.revision},"factory":true}}', 1_000)
        desk.ask("volume", '{"level":20}', 1_000)
        await home.room.run(2 * SECOND)
        assert (state := await desk.state()) is not None and state.level == 20
        ears.silent = set()
        assert await desk.set_volume(30) == 30
        await home.parent.get("hearing")
        assert TUNED["saved"] in await save(home, "hold", 500)


async def test_a_robot_that_says_nothing(
    loopback_tls: Tls, monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    async with living(loopback_tls, monkeypatch, tmp_path / "data") as home:
        ears = await listening(home.room)
        await home.parent.get("hearing")
        page = home.parent.text
        ears.silent = {"audio.get"}
        ears.robot.log.clear()
        asking = asyncio.create_task(home.parent.get("hearing"))
        await until(lambda: ears.robot.log != [])
        await home.room.run(3 * SECOND)
        await asking
        assert "nem válaszolt" in home.parent.shown and "Most:" not in home.parent.shown
        home.parent.text = page
        ears.robot.log.clear()
        saving = asyncio.create_task(save(home, "hold", 400))
        for _ in range(2):  # Before the change and after it.
            await until(lambda: ears.robot.log != [])
            ears.robot.log.clear()
            await home.room.run(3 * SECOND)
        assert TUNED["gone"] in await saving
        assert ears.values == [300, 200, 853]


async def test_an_absent_a_sleeping_and_an_old_robot(
    loopback_tls: Tls, monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    async with living(loopback_tls, monkeypatch, tmp_path / "data") as home:
        room, parent = home.room, home.parent
        await parent.get("hearing")
        assert "nem jelentkezett" in parent.shown and "Mentés" not in parent.shown
        old = room.robot()
        await room.connect(old)
        for tools in (["status", "volume"], ["audio.get"], ["audio.set", "status"]):
            old.tell("capabilities", revision=1, tools=tools)
            await room.rest()
            await parent.get("hearing")
            assert "még régi ehhez" in parent.shown and "Mentés" not in parent.shown
        old.cut()
        await room.until(lambda: not room.listener.connections)
        for reason, told in (("sleep", "most alszik"), ("shutdown", "most nem elérhető")):
            ears = await listening(room)
            await parent.get("hearing")
            page = parent.text
            ears.robot.tell("goodbye", reason=reason)
            await room.until(lambda: not room.listener.connections)
            parent.text = page
            shown = await save(home, "hold", 400)
            assert told in shown and TUNED["gone"] in shown and "Utoljára itt volt: 20" in shown
            assert ears.values[1] == 200


async def test_a_reconnected_robot_keeps_its_values_and_a_restarted_one_does_not(
    loopback_tls: Tls, monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    async with living(loopback_tls, monkeypatch, tmp_path / "data") as home:
        ears = await listening(home.room)
        await home.parent.get("hearing")
        await save(home, "hold", 400)
        page = home.parent.text
        ears.robot.cut()
        await home.room.until(lambda: not home.room.listener.connections)
        await home.room.connect(ears.robot)
        ears.robot.tell("capabilities", revision=1, tools=["audio.get", "audio.set", "status"])
        await home.room.rest()
        await home.parent.get("hearing")
        assert "Most: 400 ms" in home.parent.shown
        ears.robot.cut()
        await home.room.until(lambda: not home.room.listener.connections)
        await listening(home.room)
        home.parent.text = page
        shown = await save(home, "hold", 500)
        assert TUNED["stale"] in shown and "Most: 200 ms" in shown


async def test_each_robot_has_its_own_values(
    loopback_tls: Tls, monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    async with living(loopback_tls, monkeypatch, tmp_path / "data", devices=2) as home:
        first, second = await listening(home.room), await listening(home.room, 1)
        await home.parent.get("hearing?robot=h1d2")
        assert "Mikrobi 1" in home.parent.shown and "Mikrobi 2" in home.parent.shown
        await save(home, "hold", 400, robot="h1d2")
        assert (first.values[1], second.values[1]) == (200, 400)
        assert re.search('value="h1d2" selected', home.parent.text), "it stays with that robot"
        await home.parent.get("hearing")
        assert "Most: 200 ms" in home.parent.shown
