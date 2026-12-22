"""SV-018 acceptance: complete turns with all their timings, on the real path."""

import json
from collections.abc import Iterator
from dataclasses import replace
from pathlib import Path as File

import pytest

from addon.speech.path import Providers
from mikrobi.media.codec.opus import Decoder, Encoder
from mikrobi.media.endpoint.decide import Policy
from mikrobi.media.input.vad import EnergyVad
from mikrobi.metrics.trace import SPEECH
from mikrobi.providers.asr.double import ScriptedRecognizer
from mikrobi.providers.asr.phrases import Source
from mikrobi.providers.asr.ports import Emit
from mikrobi.providers.tts.tone import tone
from tests.integration.speech.rig import (
    DOWN,
    MODEL,
    OUTPUT,
    SPOKEN_MS,
    UP,
    UPLOAD,
    VOICE,
    Path,
    missing,
    talking,
    words,
)
from tests.sv_017.rig import MS, SCOPE, SECOND
from tools.metrics.contract import (
    JsonObject,
    derive_row,
    load_object,
    load_registry,
    validate_record,
)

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
            # A tolerance of this test, no limit of a contract. The voice ends inside the
            # window 576-608 ms. The decoder delays it by 6.5 ms and rings until about 621 ms,
            # so the window 608-640 has an RMS of 0.009 against the 0.01 of the detector, and
            # another build of libopus may exceed it. The next window has 0.001.
            assert 0 <= voice_end - start - SPOKEN_MS * MS <= 2 * 32 * MS, "VAD missed the voice"
        assert "timeouts" not in rig.session.trace.counters


async def test_manual_turn_completes_with_every_timing() -> None:
    async with talking() as rig:
        rig.answer = ANSWER
        await rig.ask("Milyen idő lesz?", mode="manual")
        assert await rig.run() == [*FLOW, "turn_end:ok:idle"]
        assert missing(rig) == []
        assert rig.markers()["server_last_voiced_sample"] is not None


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

    async with talking(arrange) as rig:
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


@pytest.mark.parametrize("mode", ["auto", "manual"])
async def test_the_recognizer_gets_exactly_the_uploaded_audio(mode: str) -> None:
    heard = bytearray()

    class Listening(ScriptedRecognizer):
        async def write(self, pcm: bytes) -> None:
            heard.extend(pcm)
            await super().write(pcm)

    def arrange(rig: Path, providers: Providers) -> Providers:
        return replace(providers, recognizer=lambda *_: Listening(words("Milyen idő lesz?")))

    async with talking(arrange) as rig:
        await rig.ask("Milyen idő lesz?", mode=mode)
        await rig.run()
        assert rig.wire.packets == len(rig.uploaded) >= SPOKEN_MS // 20
        decoder = Decoder(UP)
        assert heard == b"".join(decoder.decode(packet) for packet in rig.uploaded)
        assert any(heard[:640]) and any(heard[-1_280:]) == (mode == "manual")
        decoder.close()


async def test_new_input_takes_the_negotiated_limit() -> None:
    packet = Encoder(UP).encode(VOICE)
    assert not packet[0] & 3, "one frame"
    # RFC 6716, 3.2.5: the same frame with 254 + 246 bytes of padding.
    padded = bytes((packet[0] | 3, 0x41, 255, 246)) + packet[1:] + bytes(500)
    async with talking() as rig:
        stream = rig.speech.new_input(20, len(padded))
        assert len(stream.packet(padded).pcm) == len(VOICE)
        stream.close()
        with pytest.raises(ValueError):
            rig.speech.new_input(20, len(padded) - 1).packet(padded)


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


async def test_only_the_stages_that_a_turn_has_are_exported() -> None:
    """metrics-v1.0: null means applicable but not observed, so it would count as lost."""
    registry = load_registry(METRICS / "metrics.v1.json")
    corpus = load_object(METRICS / "corpus.v1.json")
    scenarios = (
        ("Milyen idő lesz?", "ordinary", "turn_end:ok:listen", (*UPLOAD, *MODEL, *OUTPUT)),
        ("Robi?", "direct", "turn_end:ok:listen", (*UPLOAD, *OUTPUT)),
        ("", "other", "turn_end:empty:listen", UPLOAD),
        ("Köszi, menj aludni!", "direct", "turn_end:ok:sleep", (*UPLOAD, *OUTPUT)),
    )
    records: list[JsonObject] = []
    async with talking() as rig:
        for text, kind, ending, stages in scenarios:
            rig.scripts = [words(text)]
            await rig.ask(text)
            assert (await rig.run())[-1] == ending
            assert missing(rig, stages) == []
            assert rig.markers().keys() & {*SPEECH} == {*stages}
            records.append(record(rig, attempt=len(records) + 1, reply_class=kind))
            validate_record(registry, records[-1])
        assert len(rig.prompts) == 1
    # The scorer refuses an interval that a record does not have, so nothing gets lost silently.
    for interval, turns in (
        ("endpoint_to_asr_final", 4),
        ("dispatch_to_model_text", 1),
        ("segment_to_synthesis", 1),
        ("socket_write_to_drain", 3),
    ):
        start = load_object(METRICS / "intervals.v1.json")["intervals"][interval]["start"]
        having = [record for record in records if start in record["markers"]["server"]]
        row = derive_row(registry, interval, having, corpus=corpus)
        assert (row["attempted"], row["valid"], row["missing"]) == (turns, turns, 0), interval


async def test_a_greeting_has_output_stages_only() -> None:
    async with talking() as rig:
        rig.greet()
        assert (await rig.run())[-1] == "turn_end:ok:listen"
        assert missing(rig, OUTPUT) == []
        assert rig.markers().keys() & {*SPEECH} == {*OUTPUT}


async def test_a_stage_that_was_due_and_never_came_stays_null() -> None:
    def refuse() -> Iterator[str]:
        raise LookupError
        yield ""

    async with talking() as rig:
        rig.answer = refuse()
        await rig.ask("Milyen idő lesz?")
        assert (await rig.run(0))[-1] == "cancel:timeout"
        lost = (*MODEL[1:], *OUTPUT)
        assert {name: rig.markers()[name] for name in lost} == dict.fromkeys(lost)


def record(rig: Path, **fields: object) -> JsonObject:
    """The trace joins the PR-002 metadata as it is. Words of the turn stay out."""
    metadata = json.loads((METRICS / "examples/wake.json").read_text())["record"]
    for name in ("markers", "counters", "server_capture_samples"):
        metadata.pop(name, None)
    return {**metadata, **fields, **rig.session.trace.snapshot()}
