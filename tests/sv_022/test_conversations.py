"""RES-3 across the end of a conversation. The offered turn decides whether it counts."""

import pytest

from mikrobi.sessions.resume.records import MAX_BYTES, MAX_TURNS, Exchange
from tests.sv_006.test_session import waiting
from tests.sv_022.rig import Rig, hello, text, turns

pytestmark = pytest.mark.asyncio
FAREWELL, SILENCE = True, False


@pytest.mark.parametrize(
    ("marks", "restored"),
    [
        ((), ([9], [9, 1], [9, 1, 2], [9, 1, 2, 3], [9, 1, 2, 3, 4])),
        (((3, FAREWELL),), ([9], [9, 1], [9, 1, 2], [], [4])),
        (((3, SILENCE),), ([9], [9, 1], [9, 1, 2], [3], [3, 4])),
        (((1, FAREWELL),), ([9], [], [2], [2, 3], [2, 3, 4])),
        (((1, SILENCE),), ([9], [1], [1, 2], [1, 2, 3], [1, 2, 3, 4])),
        (((2, FAREWELL), (4, SILENCE)), ([9], [9, 1], [], [3], [4])),
        (((2, SILENCE), (3, FAREWELL)), ([9], [9, 1], [2], [], [4])),
        (((3, SILENCE), (3, FAREWELL)), ([9], [9, 1], [9, 1, 2], [], [4])),
        (((2, FAREWELL), (3, FAREWELL)), ([9], [9, 1], [], [], [4])),
    ],
)
async def test_an_offer_below_the_end_of_a_conversation_does_not_know_of_it(
    marks: tuple[tuple[int, bool], ...], restored: tuple[list[int], ...]
) -> None:
    """RES-3 for every offer. Text 9 is what the session itself has resumed."""
    rig = Rig()
    async with rig.session() as first:
        await first.turn(1)
        assert first.owner.remember(1, text(9))
    async with rig.session(hello("s1", 1)) as old:
        for number in range(1, 5):
            if (number, SILENCE) in marks:
                assert old.owner.end_conversation(number, farewell=False)
            await old.turn(number)
            if (number, FAREWELL) in marks:
                assert old.owner.end_conversation(number, farewell=True)
                assert not old.owner.remember(number, text(number)), "a late report"
                assert not old.owner.end_conversation(number, farewell=False)
    assert not old.owner.end_conversation(5, farewell=True), "the session has ended"
    for offered, expected in enumerate(restored):
        async with rig.link() as new:
            assert await new.greet(hello("s2", offered)) == "context"
            assert turns(new.owner.context) == expected, offered


@pytest.mark.parametrize("farewell", [FAREWELL, SILENCE])
async def test_a_mark_keeps_the_text_that_its_turn_already_has(farewell: bool) -> None:
    rig = Rig()
    async with rig.session() as old:
        await old.turn(1)
        await old.turn(2)
        assert old.owner.end_conversation(2, farewell=farewell)
        assert not old.owner.end_conversation(1, farewell=farewell)
    async with rig.session(hello("s1", 2)) as new:
        assert turns(new.owner.context) == ([] if farewell else [2])


async def test_a_farewell_that_does_not_settle_ends_nothing() -> None:
    rig = Rig()
    async with rig.session() as old:
        await old.turn(1)
        old.session.start(2, waiting, "cancel")
        assert old.owner.remember(2, text(2)) and old.owner.end_conversation(2, farewell=True)
    async with rig.link() as late:
        assert await late.greet(hello("s1", 2)) == "expired"
    async with rig.session(hello("s1", 1)) as new:
        assert turns(new.owner.context) == [1]


async def test_an_ended_conversation_makes_room_for_the_present_one() -> None:
    rig = Rig()
    half = "x" * (MAX_BYTES // 2 - 7)
    async with rig.session() as old:
        for number, spoken in ((1, half), (2, ""), (3, half), (4, half), (5, "")):
            await old.turn(number)
            if number == 2:
                assert old.owner.end_conversation(2, farewell=True)
            else:
                assert old.owner.remember(number, Exchange(f"heard {number}", spoken))
        assert sum(kept.size for kept in old.owner._turns.values() if kept) <= MAX_BYTES + 7
    for offered, expected in ((1, []), (4, [3, 4]), (3, [3])):
        async with rig.link() as new:
            assert await new.greet(hello("s1", offered)) == "context"
            assert turns(new.owner.context) == expected


async def test_ends_without_any_text_are_bounded() -> None:
    rig = Rig()
    async with rig.session() as old:
        await old.turn(1)
        for number in range(2, 10 * MAX_TURNS):
            assert old.owner.end_conversation(number, farewell=bool(number % 2))
        assert len(old.owner._turns) == MAX_TURNS + 1 and len(old.owner._marks) == MAX_TURNS + 1
