"""SV-069. A record is dated from the last activity, never from a resume or the cut."""

import pytest

from tests.sv_022.rig import Rig, hello, turns

pytestmark = pytest.mark.asyncio
SECOND = 1_000_000


class Talk:
    """The activity of the conversations of one session, as the dialogue tells it."""

    def __init__(self, rig: Rig) -> None:
        self.clock = rig.clock
        self.at: int | None = None

    @property
    def idle_us(self) -> int | None:
        return None if self.at is None else self.clock.now - self.at


async def test_each_offer_gets_the_age_of_its_own_conversation() -> None:
    """Turn 2 follows a long silence and is a farewell too, so two conversations end in it."""
    rig = Rig()
    first, second, third = Talk(rig), Talk(rig), Talk(rig)
    live = [first]
    async with rig.session() as old:
        old.owner.follow(lambda: live[-1])
        await old.turn(1)
        first.at = rig.clock.now
        await rig.clock.advance(200 * SECOND)
        second.at = rig.clock.now
        live += [second, third]
        await old.turn(2)
        assert old.owner.end_conversation(2, farewell=True)
        await rig.clock.advance(10 * SECOND)
        await old.turn(3)
        third.at = rig.clock.now
        await rig.clock.advance(5 * SECOND)
    for offered, restored, idle in ((1, [1], 215), (2, [], 0), (3, [3], 5)):
        async with rig.link() as new:
            assert await new.greet(hello("s1", offered)) == "context"
            assert turns(new.owner.context) == restored
            if restored:
                assert new.owner.idle_us == idle * SECOND


async def test_an_unfinished_turn_dates_only_its_own_conversation() -> None:
    rig = Rig()
    first, second = Talk(rig), Talk(rig)
    live = [first]
    async with rig.session() as old:
        old.owner.follow(lambda: live[-1])
        await old.turn(1)
        first.at = rig.clock.now
        await rig.clock.advance(200 * SECOND)
        second.at = rig.clock.now
        live.append(second)
    async with rig.session(hello("s1", 1)) as new:
        assert turns(new.owner.context) == [1] and new.owner.idle_us == 200 * SECOND


async def test_a_session_without_an_activity_hands_on_what_it_inherited() -> None:
    """Also one that is lost before anybody follows it, and with text that no voice dated."""
    rig = Rig()
    async with rig.session() as old:
        await old.turn(1)
    for number in range(1, 4):
        await rig.clock.advance(50 * SECOND)
        async with rig.session(hello(f"s{number}", int(number == 1))) as new:
            assert turns(new.owner.context) == [1]
            assert new.owner.idle_us == number * 50 * SECOND


async def test_nothing_inherited_dates_nothing() -> None:
    """The first text of a new conversation is as old as its record."""
    rig = Rig()
    async with rig.session():
        await rig.clock.advance(50 * SECOND)
    await rig.clock.advance(50 * SECOND)
    async with rig.session(hello("s1")) as new:
        assert new.owner.context == () and new.owner.idle_us == 0
        await new.turn(1)
    async with rig.session(hello("s2", 1)) as last:
        assert turns(last.owner.context) == [1] and last.owner.idle_us == 0
