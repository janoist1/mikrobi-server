"""SV-018 acceptance: complete turns with all their timings, on the real path."""

import json
from dataclasses import replace
from pathlib import Path as File

import pytest

from addon.speech.path import GREETING, Providers
from mikrobi.media.codec.opus import Encoder
from mikrobi.media.endpoint.decide import Policy
from mikrobi.media.input.vad import EnergyVad
from mikrobi.metrics.trace import SPEECH
from mikrobi.providers.asr.double import ScriptedRecognizer
from mikrobi.providers.asr.phrases import Source
from mikrobi.providers.asr.ports import Emit
from mikrobi.providers.tts.tone import tone
from tests.integration.speech.rig import (
    DIRECT,
    DOWN,
    MODEL,
    SPOKEN_MS,
    Path,
    missing,
    talking,
    words,
)
from tests.sv_017.rig import MS, SCOPE, SECOND
from tools.metrics.contract import load_registry, validate_record

pytestmark = pytest.mark.asyncio
METRICS = File(__file__).resolve().parents[3] / "contracts/metrics"
ANSWER = ("Ma napos idő lesz. ", "Vigyél sapkát!")
FLOW = [
    "transcript:Milyen idő lesz?",
    "reply_begin:answer",
    "media_begin:answer",
    "cue:Ma napos idő lesz.",
    "cue:Vigyél sapkát!",
    "media_end",
]


def packets(*texts: str) -> list[bytes]:
    """The Opus stream of these segments, encoded without the path."""
    pcm = b"".join(tone(char) for text in texts for char in text)
    size, encoder = 2 * DOWN.samples, Encoder(DOWN)
    return [
        encoder.encode(pcm[at : at + size].ljust(size, b"\0")) for at in range(0, len(pcm), size)
    ]


async def test_automatic_turns_complete_with_every_timing() -> None:
    async with talking() as rig:
        rig.answer = ANSWER
        for _ in range(3):
            await rig.ask("Milyen idő lesz?")
            assert await rig.run() == ["listen_close:endpoint", *FLOW, "turn_end:ok:listen"]
            assert missing(rig) == []
            marks = rig.markers()
            start, voice_end = marks["server_first_usable_pcm"], marks["server_last_voiced_sample"]
            assert start is not None and voice_end is not None
            assert 0 <= voice_end - start - SPOKEN_MS * MS <= 32 * MS, "VAD missed the voice"
        assert "timeouts" not in rig.session.trace.counters


async def test_manual_turn_completes_with_every_timing() -> None:
    async with talking() as rig:
        rig.answer = ANSWER
        await rig.ask("Milyen idő lesz?", mode="manual")
        assert await rig.run() == [*FLOW, "turn_end:ok:idle"]
        assert missing(rig) == []


async def test_manual_upload_waits_for_the_button() -> None:
    async with talking() as rig:
        rig.ears.text = "Milyen idő lesz?"
        rig.listen("manual")
        await rig.hear(SPOKEN_MS, voiced=True)
        await rig.hear(3_000)
        assert rig.robot.uploading and rig.robot.flow == []
        rig.stop()
        assert (await rig.run())[-1] == "turn_end:ok:idle"


async def test_the_injected_parts_are_the_ones_in_use() -> None:
    """Detector, phrase hints and endpoint policy, each fresh for every upload."""
    detectors: list[EnergyVad] = []
    hints: list[tuple[str, ...]] = []

    class Listening(ScriptedRecognizer):
        async def begin(self, phrases: tuple[str, ...], emit: Emit) -> None:
            hints.append(phrases)
            await super().begin(phrases, emit)

    def detector() -> EnergyVad:
        detectors.append(EnergyVad())
        return detectors[-1]

    def arrange(rig: Path, providers: Providers) -> Providers:
        return replace(
            providers,
            recognizer=lambda session, clock, fence: Listening(words("Milyen idő lesz?")),
            phrases=(Source(1, ("Holdvirág tér",), SCOPE), Source(2, ("Mikrobi",), None)),
            vad=detector,
            policy=Policy(complete_ms=1_280),
        )

    async with talking(arrange=arrange) as rig:
        for _ in range(2):
            await rig.ask("Milyen idő lesz?")
            await rig.run()
            marks = rig.markers()
            decided, voice_end = (
                marks["server_endpoint_decided"],
                marks["server_last_voiced_sample"],
            )
            assert decided is not None and voice_end is not None
            # The rig hands over a packet when its first sample is spoken, 20 ms early.
            assert 1_260 * MS <= decided - voice_end <= 1_280 * MS
    assert len(set(map(id, detectors))) == 2
    assert hints == [("Mikrobi", "Holdvirág tér")] * 2


async def test_the_robot_gets_exactly_the_synthesized_audio() -> None:
    async with talking() as rig:
        rig.answer = ("Ma napos idő lesz. ", "Vigyél esőkabátot is!")
        await rig.ask("Milyen idő lesz?")
        await rig.run()
        texts = ("Ma napos idő lesz.", "Vigyél esőkabátot is!")
        assert rig.robot.played("answer") == [len("".join(texts)) * 1200]
        assert len("".join(texts)) % 2, "the last packet should be padded"
        assert rig.robot.packets == {2: packets(*texts)}


async def test_a_late_answer_keeps_its_own_timings() -> None:
    """The filler comes first and leaves the markers of the answer alone."""
    async with talking() as rig:
        rig.answer = (4 * SECOND, *ANSWER)
        await rig.ask("Milyen idő lesz?")
        flow = await rig.run()
        assert flow.index("media_begin:filler") < flow.index("media_begin:answer")
        assert flow[-1] == "turn_end:ok:listen" and missing(rig) == []
        marks = rig.markers()
        assert marks["server_reply_dispatched"] == marks["server_asr_final"]
        sent, spoken = marks["server_reply_dispatched"], marks["server_socket_write"]
        assert sent is not None and spoken is not None and spoken - sent >= 4 * SECOND


@pytest.mark.parametrize(
    ("first", "pause"), [("Jó napot kívánok!", 2 * SECOND), ("Szép napot kívánok!!", 2 * SECOND)]
)
async def test_the_model_may_pause_between_sentences(first: str, pause: int) -> None:
    """The first sentence ends inside an Opus frame, the second one fills its last frame."""
    async with talking() as rig:
        rig.answer = (f"{first} I", len(first) * 50 * MS + pause, "tt a második mondat.")
        await rig.ask("Mi újság?")
        assert (await rig.run())[-1] == "turn_end:ok:listen"
        assert rig.robot.played("answer") == [len(first + "Itt a második mondat.") * 1200]


async def test_greeting_call_and_farewell_need_no_model() -> None:
    async with talking() as rig:
        rig.greet()
        assert (await rig.run())[-1] == "turn_end:ok:listen"
        assert missing(rig, GREETING) == []
        assert rig.markers().keys().isdisjoint({*SPEECH} - {*GREETING})
        for text, following in (("Robi?", "listen"), ("Köszi, menj aludni!", "sleep")):
            await rig.ask(text)
            assert (await rig.run())[-1] == f"turn_end:ok:{following}"
            assert missing(rig, DIRECT) == []
            assert all(rig.markers()[name] is None for name in MODEL)
        assert rig.prompts == []


async def test_turns_give_plain_comparison_records() -> None:
    """The trace joins the PR-002 metadata as it is. Words of the turn stay out."""
    async with talking() as rig:
        await rig.ask("Milyen idő lesz?")
        await rig.run()
        metadata = json.loads((METRICS / "examples/wake.json").read_text())["record"]
        for name in ("markers", "counters", "server_capture_samples"):
            metadata.pop(name, None)
        record = {**metadata, **rig.session.trace.snapshot()}
        validate_record(load_registry(METRICS / "metrics.v1.json"), record)
        assert record["markers"]["server"]["server_last_voiced_sample"] is not None
