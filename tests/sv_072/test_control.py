"""What the robot is asked to do for each request, and what is said about it."""

import pytest

from mikrobi.dialogue.turn.ports import GoOn
from mikrobi.language import pack
from mikrobi.tools.robot.control import State, commands

pytestmark = pytest.mark.asyncio


class Hands:
    """A robot that keeps its volume between its own bounds."""

    def __init__(self, level: int = 50, **state: object) -> None:
        self.states: list[State | None] = []
        """What it says next, before it tells the truth."""
        self.now = State(level, **state)  # type: ignore[arg-type]
        self.tools = {"status", "volume"}
        self.asked: list[int] = []
        self.answers = self.obeys = True

    def can(self, name: str) -> bool:
        return name in self.tools

    async def state(self) -> State | None:
        return self.states.pop(0) if self.states else self.now

    async def set_volume(self, level: int) -> int | None:
        self.asked.append(level)
        if self.obeys:
            self.now = State(level)
        return level if self.answers else None


async def done(robot: Hands | None, text: str) -> str | GoOn:
    work = commands(lambda: robot)(text)
    assert work is not None
    return await work


async def said(robot: Hands | None, text: str) -> str:
    answer = await done(robot, text)
    if isinstance(answer, GoOn):  # A bare confirmation.
        assert answer.question == ""
        return answer.answer
    return answer


async def test_a_step_starts_from_what_the_robot_has_now() -> None:
    robot = Hands(50)
    assert await said(robot, "hangosabban") == "Rendben, hetven százalék."
    robot.now = State(30)  # By the button.
    assert await said(robot, "kicsit halkabban") == "Rendben, húsz százalék."
    assert await said(robot, "maximális hangerő") == "Rendben, száz százalék."
    assert await said(robot, "vedd le a hangerőt a felére") == "Rendben, ötven százalék."
    assert robot.asked == [70, 20, 100, 50]


@pytest.mark.parametrize(
    ("level", "text", "answer"),
    [
        (100, "hangosabban", pack.robot.TOP),
        (10, "halkabban", pack.robot.BOTTOM),
        (20, "legyen húsz százalék a hangerő", "Már most is húsz százalék."),
    ],
)
async def test_nothing_is_sent_if_nothing_changes(level: int, text: str, answer: str) -> None:
    robot = Hands(level)
    assert await said(robot, text) == answer
    assert robot.asked == []


async def test_a_lost_answer_is_read_back() -> None:
    robot = Hands(50)
    robot.answers = False
    assert await said(robot, "hangosabban") == "Rendben, hetven százalék."
    robot.obeys = False
    assert await said(robot, "hangosabban") == pack.robot.FAILED
    robot.states = [robot.now, None]
    assert await said(robot, "hangosabban") == pack.robot.FAILED
    robot.states = [None]
    asked = len(robot.asked)
    assert await said(robot, "hangosabban") == pack.robot.FAILED
    assert len(robot.asked) == asked, "a step from an unknown level"


async def test_the_battery_and_the_volume_are_told() -> None:
    assert await said(Hands(battery=35), "hány százalékon az akkud") == (
        "Az akkum harmincöt százalékon áll."
    )
    assert "a töltőn vagyok" in await said(Hands(battery=99, charging=True), "merülsz")
    robot = Hands(80)
    assert await said(robot, "mennyi az akkud") == pack.robot.UNMEASURED
    assert await said(robot, "mennyi a hangerő") == "A hangerőm nyolcvan százalék."
    robot.states = [None]
    assert await said(robot, "mennyi az akkud") == pack.robot.SILENT


async def test_other_sentences_go_to_the_model() -> None:
    assert commands(lambda: None)("halkabban beszélj a kutyáról") is None


async def test_a_robot_that_cannot_do_it_tells_how_it_is_done_by_hand() -> None:
    robot = Hands()
    robot.tools = {"status"}
    assert await said(robot, "hangosabban") == pack.robot.HAND_VOLUME
    for nobody in (None, robot):
        robot.tools = set()
        assert await said(nobody, "hangosabban") == pack.robot.HAND_VOLUME
        assert await said(nobody, "mennyi az akkud") == pack.robot.HAND_BATTERY
    assert robot.asked == []


async def test_half_and_nothing_are_levels() -> None:
    robot = Hands(80)
    assert await said(robot, "Fél hangerőt kérek!") == "Rendben, ötven százalék."
    assert await said(robot, "hangerő nulla") == "Rendben, tíz százalék."
    assert await said(robot, "hangerő 0") == pack.robot.BOTTOM


async def test_going_on_waits_for_the_volume() -> None:
    robot = Hands(50)
    tale = GoOn("Folytasd a mesét!", "Rendben, hetven százalék.")
    assert await done(robot, "hangosabban, és folytasd a mesét") == tale
    robot.now = State(100)
    assert await done(robot, "folytasd hangosabban") == GoOn("Folytasd!", pack.robot.TOP)
    robot.obeys = robot.answers = False
    assert await done(robot, "folytasd halkabban") == pack.robot.FAILED
    robot.tools = set()
    assert await done(robot, "folytasd halkabban") == pack.robot.HAND_VOLUME
