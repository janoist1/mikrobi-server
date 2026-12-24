"""The whole server: a robot turns louder and tells its battery without a model."""

from collections.abc import Iterator
from pathlib import Path
from typing import Any

import pytest

from addon.speech.doubles import Step
from addon.v1.reads import Reads
from mikrobi.dialogue.prompt import Prompt
from mikrobi.identity.principals import Board
from mikrobi.language import pack
from tests.integration.v1.rig import SECOND, Lab, Tls, lab
from tests.integration.v1.robot import CAPS, Robot
from tests.integration.v1.test_talk import again, scripted, turn

pytestmark = pytest.mark.asyncio
LOUDER, BATTERY = "hangosabban", "hány százalékon az akkud"
TELL, GO_ON = "Mesélj egy mesét!", "Folytasd!"


async def equipped(room: Lab, *tools: str) -> Robot:
    robot = room.robot()
    await room.connect(robot)
    robot.tell("capabilities", revision=1, tools=[*tools])
    await room.rest()
    robot.log.clear()
    return robot


def captions(robot: Robot) -> list[str]:
    return [m["caption"] for m in robot.log if m["type"] == "cue"]


def calls(robot: Robot) -> list[tuple[str, Any]]:
    return [(m["name"], m["args"]) for m in robot.log if m["type"] == "call"]


async def test_the_volume_and_the_battery_by_voice(
    loopback_tls: Tls, monkeypatch: pytest.MonkeyPatch
) -> None:
    prompts: list[Prompt] = []
    said = scripted(prompts, LOUDER, BATTERY)
    async with lab(loopback_tls, monkeypatch, providers=said) as room:
        robot = await equipped(room, "status", "volume")
        robot.state |= {"battery": 80, "charging": False}
        assert await turn(room, robot) == "idle"
        assert calls(robot) == [("status", {}), ("volume", {"level": 60})]
        assert "turn" not in robot.last("call")
        # The new volume counts before the first word of the answer.
        assert robot.flow.index("reply_begin") > max(
            at for at, kind in enumerate(robot.flow) if kind == "call"
        )
        await turn(room, robot)
        assert captions(robot) == [
            "Rendben, hatvan százalék.",
            "Az akkum nyolcvan százalékon áll.",
        ]
        assert prompts == []


@pytest.mark.parametrize("tools", [None, (), ("status",)])
async def test_an_older_robot_gets_a_friendly_answer(
    tools: tuple[str, ...] | None, loopback_tls: Tls, monkeypatch: pytest.MonkeyPatch
) -> None:
    async with lab(loopback_tls, monkeypatch, providers=scripted([], LOUDER)) as room:
        if tools is None:  # alpha.1 to alpha.4 do not even offer the capability.
            robot = room.robot()
            robot.device.offer |= {"caps": [cap for cap in CAPS if cap != "tools"]}
            await room.connect(robot)
        else:
            robot = await equipped(room, *tools)
        await turn(room, robot)
        assert " ".join(captions(robot)) == pack.robot.HAND_VOLUME
        assert robot.last("turn_end")["outcome"] == "ok" and calls(robot) == []


async def test_a_robot_that_does_not_answer_holds_no_turn(
    loopback_tls: Tls, monkeypatch: pytest.MonkeyPatch
) -> None:
    said = scripted([], LOUDER, LOUDER, LOUDER)
    async with lab(loopback_tls, monkeypatch, providers=said) as room:
        robot = await equipped(room, "status", "volume")
        tell = robot.tell
        silent: set[str] = {"volume"}

        def deaf(kind: str, **fields: Any) -> None:
            if not (kind == "result" and robot.last("call")["name"] in silent):
                tell(kind, **fields)

        monkeypatch.setattr(robot, "tell", deaf)
        await turn(room, robot)  # It did it, and only the answer was lost.
        assert captions(robot) == ["Rendben, hatvan százalék."]
        silent |= {"status"}
        before = room.clock.now
        await turn(room, robot)
        assert captions(robot)[-1] == pack.robot.FAILED
        assert room.clock.now - before < 6 * SECOND
        silent.clear()
        await turn(room, robot)
        assert captions(robot)[-1] == "Rendben, nyolcvan százalék."


async def test_a_change_with_an_open_end_blocks_no_later_one(
    loopback_tls: Tls, monkeypatch: pytest.MonkeyPatch
) -> None:
    """The first read after it settles it (contracts/tools/base)."""
    async with lab(loopback_tls, monkeypatch, providers=scripted([], LOUDER)) as room:
        robot = await equipped(room, "status", "volume")
        desk = room.served(robot).desk
        assert desk is not None
        tell = robot.tell
        monkeypatch.setattr(robot, "tell", lambda *_, **__: None)
        desk.ask("volume", '{"level":20}', 1_000)
        await room.run(2 * SECOND)
        monkeypatch.setattr(robot, "tell", tell)
        await turn(room, robot)
        assert captions(robot) == ["Rendben, negyven százalék."]


@pytest.mark.parametrize("reconnects", [False, True])
async def test_a_tale_goes_on_at_the_new_volume(
    reconnects: bool, loopback_tls: Tls, monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    prompts: list[Prompt] = []
    said = scripted(prompts, TELL, LOUDER, GO_ON, reply=("Volt egy róka.",))
    async with lab(loopback_tls, monkeypatch, providers=said, data=tmp_path / "data") as room:
        robot = await equipped(room, "status", "volume")
        await turn(room, robot)
        await turn(room, robot)
        if reconnects:
            assert await again(room, robot) == "context"
        await turn(room, robot)
        assert len(prompts) == 2 and prompts[1].tale
        assert "«Volt egy róka.»" in prompts[1].note


@pytest.mark.parametrize("reconnects", [False, True])
@pytest.mark.parametrize("both", ["Folytasd hangosabban!", "Hangosabban, és folytasd a mesét!"])
async def test_one_sentence_turns_it_up_and_goes_on_with_the_tale(
    both: str,
    reconnects: bool,
    loopback_tls: Tls,
    monkeypatch: pytest.MonkeyPatch,
    tmp_path: Path,
) -> None:
    prompts: list[Prompt] = []
    said = scripted(prompts, TELL, both, both, reply=("Volt egy róka.",))
    async with lab(loopback_tls, monkeypatch, providers=said, data=tmp_path / "data") as room:
        robot = await equipped(room, "status", "volume")
        await turn(room, robot)
        if reconnects:
            assert await again(room, robot) == "context"
            robot.tell("capabilities", revision=1, tools=["status", "volume"])
            await room.rest()
        for level in (60, 80):  # The second one goes on with what the first one told.
            robot.log.clear()
            assert await turn(room, robot) == "idle"
            assert calls(robot) == [("status", {}), ("volume", {"level": level})]
            assert (
                captions(robot) == ["Volt egy róka."]
                and robot.last("reply_begin")["kind"] == "story"
            )
        assert len(prompts) == 3 and all(prompt.tale for prompt in prompts)
        assert "«Volt egy róka.»" in prompts[1].note
        assert "hangosabban" not in prompts[1].text.lower() + prompts[2].context.lower()


class Parts:
    """Another part of the tale for each prompt."""

    def __init__(self, *parts: str) -> None:
        self._left = iter(parts)

    def __iter__(self) -> Iterator[Step]:
        return iter((next(self._left),))


@pytest.mark.parametrize("keeps", [True, False])
@pytest.mark.parametrize("reconnects", [False, True])
@pytest.mark.parametrize("both", ["Folytasd hangosabban!", "Hangosabban, és folytasd a mesét!"])
async def test_the_part_after_a_volume_order_belongs_to_the_tale(
    both: str,
    reconnects: bool,
    keeps: bool,
    loopback_tls: Tls,
    monkeypatch: pytest.MonkeyPatch,
    tmp_path: Path,
) -> None:
    prompts: list[Prompt] = []
    parts = Parts("Volt egy róka.", "Elment az erdőbe.", "Talált egy medvét.")
    said = scripted(prompts, TELL, both, GO_ON, reply=parts)
    data = tmp_path / "data" if keeps else None
    async with lab(loopback_tls, monkeypatch, providers=said, data=data) as room:
        robot = await equipped(room, "status", "volume")
        await turn(room, robot)
        await turn(room, robot)
        if reconnects:
            assert await again(room, robot) == "context"
        await turn(room, robot)
        assert prompts[2].tale and "«Volt egy róka. Elment az erdőbe.»" in prompts[2].note


@pytest.mark.parametrize(
    "both,level,slower,heard",
    [
        ("Mesélj egy mesét halkabban!", 20, False, "Mesélj egy mesét!"),
        ("Folytasd lassabban és halkabban!", 20, True, "Folytasd lassabban!"),
        ("Mesélj lassabban és hangosabban!", 60, True, "Mesélj lassabban!"),
    ],
)
async def test_the_volume_the_tempo_and_the_tale_in_one_sentence(
    both: str,
    level: int,
    slower: bool,
    heard: str,
    loopback_tls: Tls,
    monkeypatch: pytest.MonkeyPatch,
    tmp_path: Path,
) -> None:
    prompts: list[Prompt] = []
    parts = Parts("Volt egy róka.", "Elment az erdőbe.", "Talált egy medvét.")
    said = scripted(prompts, TELL, both, GO_ON, reply=parts)
    async with lab(loopback_tls, monkeypatch, providers=said, data=tmp_path / "data") as room:
        robot = await equipped(room, "status", "volume")
        await turn(room, robot)
        robot.log.clear()
        await turn(room, robot)
        assert calls(robot) == [("status", {}), ("volume", {"level": level})]
        assert captions(robot) == ["Elment az erdőbe."]
        assert prompts[1].tale and prompts[1].text == heard
        served = room.served(robot).adapter
        assert served is not None
        style = served._talk.modes.tempo.style(tale=False)  # type: ignore[attr-defined]
        assert style.rate == (-10 if slower else 0)
        await turn(room, robot)
        told = "Elment az erdőbe." if heard == TELL else "Volt egy róka. Elment az erdőbe."
        assert f"«{told}»" in prompts[2].note


async def test_without_a_tale_the_volume_and_the_tempo_change(
    loopback_tls: Tls, monkeypatch: pytest.MonkeyPatch
) -> None:
    prompts: list[Prompt] = []
    said = scripted(prompts, "Beszélj lassabban és halkabban!")
    async with lab(loopback_tls, monkeypatch, providers=said) as room:
        robot = await equipped(room, "status", "volume")
        await turn(room, robot)
        assert " ".join(captions(robot)) == "Rendben, húsz százalék. Rendben, lassabban beszélek."
        assert prompts == []


async def test_without_a_tale_only_the_volume_changes(
    loopback_tls: Tls, monkeypatch: pytest.MonkeyPatch
) -> None:
    prompts: list[Prompt] = []
    said = scripted(prompts, "Folytasd hangosabban!", "Mondd még egyszer hangosabban!")
    async with lab(loopback_tls, monkeypatch, providers=said) as room:
        robot = await equipped(room, "status", "volume")
        await turn(room, robot)
        await turn(room, robot)
        assert captions(robot) == ["Rendben, hatvan százalék.", "Rendben, nyolcvan százalék."]
        assert prompts == []


async def test_a_tale_waits_if_the_volume_did_not_change(
    loopback_tls: Tls, monkeypatch: pytest.MonkeyPatch
) -> None:
    prompts: list[Prompt] = []
    said = scripted(prompts, TELL, "Folytasd hangosabban!", GO_ON, reply=("Volt egy róka.",))
    async with lab(loopback_tls, monkeypatch, providers=said) as room:
        robot = await equipped(room)
        await turn(room, robot)
        robot.log.clear()
        await turn(room, robot)
        assert " ".join(captions(robot)) == pack.robot.HAND_VOLUME and len(prompts) == 1
        await turn(room, robot)
        assert prompts[1].tale


async def test_a_lost_connection_ends_the_wait(
    loopback_tls: Tls, monkeypatch: pytest.MonkeyPatch
) -> None:
    """The lab finds a task or a timer that is left."""
    async with lab(loopback_tls, monkeypatch, providers=scripted([], LOUDER)) as room:
        robot = await equipped(room, "status", "volume")
        monkeypatch.setattr(robot, "tell", lambda *_, **__: None)
        await room.ask(robot, "manual")
        await room.until(lambda: calls(robot) != [])
        robot.cut()
        await room.until(lambda: not room.listener.connections)


async def test_each_kind_of_board_has_its_own_registry() -> None:
    """The household robot is a T25S. The registry of the sim denies it everything."""
    made = Reads(None, lambda _: True, (Board.SIM, Board.T25S))  # type: ignore[arg-type]
    assert made.registries.keys() == {Board.SIM, Board.T25S}
