"""Which sentences are about the robot itself, and what it says then."""

import pytest

from mikrobi.language import pack
from mikrobi.tools.robot import speech
from mikrobi.tools.robot.speech import Battery, Level, Volume, find, goes_on
from tests.sv_072.sentences import ASIDE, BATTERIES, HALF, LEVELS, OTHERS, VOLUMES


@pytest.mark.parametrize(("said", "wanted"), VOLUMES)
def test_an_order_about_the_volume(said: str, wanted: Volume) -> None:
    assert find(said) == wanted


@pytest.mark.parametrize(
    ("said", "then"),
    [
        ("folytasd, de ne ilyen hangosan", "Folytasd!"),
        ("halkabban mert alszik a baba és folytasd a mesét", "Folytasd a mesét!"),
        ("hangosabban, mert tovább megyünk", ""),
        ("halkabban", ""),
    ],
)
def test_what_goes_on_beside_an_order(said: str, then: str) -> None:
    assert find(said) is not None and goes_on(said) == then


@pytest.mark.parametrize(("said", "rest"), [(said, rest) for said, _, rest in ASIDE])
def test_what_is_left_of_a_request_for_a_tale_or_a_tempo(said: str, rest: str) -> None:
    assert goes_on(said) == rest


@pytest.mark.parametrize("said", BATTERIES)
def test_a_question_about_the_battery(said: str) -> None:
    assert isinstance(find(said), Battery)


@pytest.mark.parametrize("said", LEVELS)
def test_a_question_about_the_volume(said: str) -> None:
    assert isinstance(find(said), Level)


@pytest.mark.parametrize("said", OTHERS)
def test_everything_else_is_for_the_model(said: str) -> None:
    assert find(said) is None


@pytest.mark.parametrize(
    ("order", "level", "target"),
    [
        (Volume(by=20), 50, 70),
        (Volume(by=20), 90, 100),
        (Volume(by=-20), 20, 10),
        (Volume(to=0), 50, 10),
        (Volume(to=100), 10, 100),
        (HALF, 75, 37),
        (HALF, 10, 10),
    ],
)
def test_the_volume_stays_between_the_bounds_of_the_button(
    order: Volume, level: int, target: int
) -> None:
    assert order.target(level) == target


def test_the_answers_are_short_and_speak_the_numbers() -> None:
    assert pack.robot.changed(25) == "Rendben, huszonöt százalék."
    assert speech.same(100) == pack.robot.TOP and speech.same(10) == pack.robot.BOTTOM
    assert speech.same(50) == "Már most is ötven százalék."
    assert pack.robot.charge(0, False) == "Az akkum nulla százalékon áll."
    assert pack.robot.charge(100, True) == "Az akkum száz százalékon áll, és a töltőn vagyok."
