"""No provider, model or robot can keep a turn open. Every wait has a named end."""

import pytest

from mikrobi.dialogue.turn.turn import FIRST_AUDIO_US, PAUSE_US, REPLY_US
from mikrobi.language.hu.replies import FILLERS
from tests.sv_017.rig import MS, SECOND, Rig, conversation

pytestmark = pytest.mark.asyncio
NEVER = 10**12


async def ends_at(rig: Rig, us: int) -> None:
    """Not a microsecond before the end of the window, and then at once."""
    await rig.run(us - 1)
    assert not rig.ended and "timeouts" not in rig.session.trace.counters
    assert (await rig.run(1))[-1] == "cancel:timeout"
    assert rig.ended and rig.session.trace.counters["timeouts"] == 1


async def test_audio_that_cannot_be_played_yet_is_no_reply() -> None:
    """The first part is shorter than a packet, and the next one is far away."""
    async with conversation() as rig:
        rig.mouth.refusals = {FILLERS[0]: 1}
        rig.brain.steps = (25 * SECOND, "Itt a válasz.")
        rig.mouth.part, rig.mouth.gaps = 100, {"Itt": (1, 9 * SECOND)}
        await rig.ask("Mi újság?")
        await rig.run(26 * SECOND)
        rig.wire.progress(0)  # A report without a played sample changes nothing.
        await ends_at(rig, FIRST_AUDIO_US - 26 * SECOND)
        assert rig.robot.flow[-3:-1] == ["media_begin:answer", "cue:Itt a válasz."]
        assert rig.robot.played("answer") == [0]


async def test_a_played_sample_ends_the_wait_for_the_reply() -> None:
    async with conversation() as rig:
        rig.mouth.refusals = {FILLERS[0]: 1}
        rig.brain.steps = (29 * SECOND, "Itt a válasz.")
        rig.mouth.gaps = {"Itt": (1, 2 * SECOND)}
        await rig.ask("Mi újság?")
        assert (await rig.run(120 * SECOND))[-1] == "turn_end:ok:listen"


def silent_model(rig: Rig) -> int:
    rig.brain.steps = ("Egy. ", NEVER)
    return 200 * MS


def silent_model_after_a_mute_segment(rig: Rig) -> int:
    rig.brain.steps, rig.mouth.faults = ("Egy. Hm. ", NEVER), {"Hm.": "mute"}
    return 200 * MS


def silent_speech(rig: Rig) -> int:
    rig.brain.steps, rig.mouth.gaps = ("Egy kettő.",), {"Egy": (4, NEVER)}
    return 200 * MS


def silent_speech_in_a_partial_frame(rig: Rig) -> int:
    rig.brain.steps, rig.mouth.gaps = ("Egy kettő.",), {"Egy": (5, NEVER)}
    rig.mouth.part = 100  # 500 samples: one packet of 480 and a rest.
    return 20 * MS


def silent_request(rig: Rig) -> int:
    rig.brain.steps, rig.mouth.faults = ("Egy. Kettő.",), {"Kettő": "hang"}
    return 200 * MS


@pytest.mark.parametrize(
    "arrange",
    [
        silent_model,
        silent_model_after_a_mute_segment,
        silent_speech,
        silent_speech_in_a_partial_frame,
        silent_request,
    ],
)
async def test_a_reply_that_stops_coming_ends_the_turn(arrange: object) -> None:
    async with conversation() as rig:
        assert callable(arrange)
        played_us = arrange(rig)
        await rig.ask("Mi újság?")
        await ends_at(rig, played_us + PAUSE_US)


async def test_pauses_within_the_window_are_no_failure() -> None:
    async with conversation() as rig:
        rig.brain.steps = ("Egy. ", PAUSE_US, "Kettő. ", PAUSE_US, "Három.")
        await rig.ask("Számolj!")
        assert (await rig.run(60 * SECOND))[-1] == "turn_end:ok:listen"


async def test_trickling_reply_ends() -> None:
    async with conversation() as rig:
        rig.brain.steps = ("a" * 500 + ".",)
        rig.mouth.gaps = {"a": (1, 9 * SECOND)}
        await rig.ask("Mesélj!")
        await ends_at(rig, 10 * 60 * SECOND)  # PROTOCOL.md: "10 min per story stream".


async def test_reply_that_the_robot_never_plays_ends() -> None:
    """SV-016 ends it sooner. This holds for any Wire."""
    async with conversation() as rig:
        rig.robot.playing = False
        await rig.ask("Mi újság?")
        await ends_at(rig, FIRST_AUDIO_US)


async def test_reply_that_never_drains_ends() -> None:
    async with conversation() as rig:
        await rig.ask("Mi újság?")
        await rig.run(100 * MS)
        rig.robot.playing = False
        await ends_at(rig, REPLY_US - 100 * MS)


async def test_recognizer_that_never_finishes_ends() -> None:
    async with conversation() as rig:
        rig.ears.late_us = NEVER
        await rig.ask("Mi újság?")
        await ends_at(rig, FIRST_AUDIO_US)


async def test_greeting_without_sound_ends() -> None:
    async with conversation() as rig:
        rig.mouth.opening_us = NEVER
        rig.greet()
        await ends_at(rig, FIRST_AUDIO_US)
