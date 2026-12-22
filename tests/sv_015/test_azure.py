"""PCM, requests, refusals and windows of the Azure client. No socket."""

from collections.abc import AsyncIterator

import pytest
import pytest_asyncio
from aiohttp import DummyCookieJar

from mikrobi.providers.tts import azure
from mikrobi.providers.tts.azure import (
    READ_US,
    RESPONSE_US,
    WAIT_US,
    AzureSynthesizer,
    Config,
    open_azure,
)
from mikrobi.providers.tts.effect import State, Timbre, robot
from mikrobi.providers.tts.ports import SpeechError
from mikrobi.providers.tts.text import Segment, Style
from tests.harness.clock import Clock, settle
from tests.sv_015.wire import CONFIG, HELLO, VOICE, Failures, Net, Run, Wire, idle

pytestmark = pytest.mark.asyncio
PCM = bytes(range(1, 252)) * 40  # 5,020 samples
SECOND = Segment(1, "Jó.", True)


class Rig:
    def __init__(self, patch: pytest.MonkeyPatch, tts: AzureSynthesizer, clock: Clock) -> None:
        self.patch, self.tts, self.clock = patch, tts, clock
        self.run = Run(clock)
        self.failures = Failures(patch)

    def wires(self, *wires: Wire | None) -> Net:
        return Net(self.patch, *wires)


@pytest_asyncio.fixture
async def rig(monkeypatch: pytest.MonkeyPatch) -> AsyncIterator[Rig]:
    clock = Clock()
    async with open_azure(CONFIG, VOICE, clock) as tts:
        rig = Rig(monkeypatch, tts, clock)
        try:
            async with rig.run.session.open():
                yield rig
            await settle()
            assert idle(tts) and not clock.pending
        finally:
            Net.drop()


@pytest.mark.parametrize("sizes", [[10040], [1] * 9 + [10031], [3, 4095, 1, 5941], [4801, 5239]])
async def test_any_chunking_keeps_every_sample(rig: Rig, sizes: list[int]) -> None:
    wire = Wire()
    rig.wires(wire)
    rig.run.begin(rig.tts)
    await settle()
    wire.headers()
    at = 0
    for size in sizes:
        wire.body(PCM[at : at + size])
        at += size
        await rig.clock.advance(1)
    wire.body(end=True)
    await settle()
    *parts, last = rig.run.parts
    assert rig.run.pcm == PCM and rig.run.peer.sent == ["end"]
    assert last.final and last.sample == 5020 and not last.pcm
    assert all(p.pcm and len(p.pcm) % 2 == 0 and not p.final for p in parts)
    assert [p.sample for p in rig.run.parts] == [
        sum(len(q.pcm) // 2 for q in parts[:i]) for i in range(len(rig.run.parts))
    ]
    assert {p.segment for p in rig.run.parts} == {0}


async def test_request_and_markers(rig: Rig) -> None:
    wire = Wire()
    rig.wires(wire)
    wire.on_write = lambda: setattr(rig.clock, "now", 70)
    rig.run.begin(rig.tts)
    await settle()
    (request,) = wire.requests
    head, _, body = request.decode().partition("\r\n\r\n")
    lines = head.split("\r\n")
    assert lines[0] == "POST /cognitiveservices/v1 HTTP/1.1"
    assert {
        "Host: westtest.tts.speech.microsoft.com",
        f"Ocp-Apim-Subscription-Key: {CONFIG.key}",
        "Content-Type: application/ssml+xml",
        "X-Microsoft-OutputFormat: raw-24khz-16bit-mono-pcm",
        "User-Agent: mikrobi",
    } <= set(lines)
    assert body.startswith("<speak ") and VOICE.name in body and "Szia." in body
    assert isinstance(rig.tts._http.cookie_jar, DummyCookieJar) and not rig.tts._http.trust_env
    await rig.clock.advance(30)
    wire.headers()
    wire.body(b"\1")  # Half a sample is not audio yet.
    await rig.clock.advance(100)
    assert rig.run.marks()["requested"] == 71 and rig.run.marks()["pcm"] is None
    wire.body(b"\2", end=True)
    await settle()
    assert rig.run.marks()["pcm"] == 201


async def test_segments_reuse_one_connection(rig: Rig) -> None:
    wire = Wire()
    net = rig.wires(wire)
    rig.run.begin(rig.tts, HELLO, SECOND)
    await settle()
    wire.reply(b"\1\2")
    await settle()
    wire.reply(b"\3\4")
    await settle()
    assert net.opened == 1 and len(wire.requests) == 2 and not wire.aborts
    assert [(p.segment, p.sample, p.final) for p in rig.run.parts] == [
        (0, 0, False),
        (0, 1, True),
        (1, 0, False),
        (1, 1, True),
    ]


async def test_effect_spans_odd_chunks(monkeypatch: pytest.MonkeyPatch) -> None:
    clock, run, wire = Clock(), Run(Clock()), Wire()
    timbre = Timbre(8, 0.65, 0.7, gain=1.5)
    Net(monkeypatch, wire)
    async with open_azure(CONFIG, VOICE, clock, timbre=timbre) as tts, run.session.open():
        run.begin(tts, HELLO, SECOND)
        for _ in range(2):  # The second segment starts with a fresh state.
            await settle()
            wire.reply(PCM[:333], PCM[333:334], PCM[334:])
        await settle()
        assert run.pcm == robot(PCM, timbre, State())[0] * 2


async def test_empty_synthesis_completes_at_zero(rig: Rig) -> None:
    wire = Wire()
    rig.wires(wire)
    rig.run.begin(rig.tts)
    await settle()
    wire.reply()
    await settle()
    (only,) = rig.run.parts
    assert only.final and only.sample == 0 and rig.run.marks()["pcm"] is None


async def test_iteration_ends_and_expires(rig: Rig) -> None:
    wire = Wire()
    rig.wires(wire)
    seen: list[object] = []

    async def work(fence: object) -> str:
        async with rig.tts.speak(rig.run.session, rig.run.fence, HELLO) as audio:
            seen.append(await anext(audio))
        with pytest.raises(SpeechError, match="^speech expired$"):
            await anext(audio)
        return "end"

    rig.run.fence = rig.run.session.start(1, work, "cancel")
    await settle()
    wire.headers()
    wire.body(PCM)
    await settle()
    # Leaving early drops the unread rest and the connection, not the turn.
    assert len(seen) == 1 and wire.aborts == 1 and rig.run.peer.sent == ["end"]


async def failed(rig: Rig, message: str) -> None:
    await settle()
    assert rig.failures.reason == message
    assert rig.run.peer.sent == ["cancel"] and not any(p.final for p in rig.run.parts)
    assert idle(rig.tts)


@pytest.mark.parametrize(
    ("status", "kind"),
    [("401 No", "audio/basic"), ("302 Found", "audio/basic"), ("200 OK", "text/html")],
)
async def test_rejected_response(rig: Rig, status: str, kind: str) -> None:
    wire = Wire()
    net = rig.wires(wire)
    rig.run.begin(rig.tts)
    await settle()
    wire.headers(status, kind, "Location: https://other.invalid/\r\n")
    wire.body(CONFIG.key.encode())
    await failed(rig, "speech rejected")
    assert net.opened == 1 and wire.aborts == 1


@pytest.mark.parametrize("damage", ["odd", "drop", "reset"])
async def test_incomplete_body_never_completes(rig: Rig, damage: str) -> None:
    wire = Wire()
    net = rig.wires(wire)
    rig.run.begin(rig.tts)
    await settle()
    wire.headers()
    wire.body(b"\1\2\3")
    await settle()
    assert rig.run.pcm == b"\1\2"
    if damage == "odd":
        wire.body(end=True)
    else:
        wire.drop(OSError(CONFIG.key) if damage == "reset" else None)
    await failed(rig, "speech incomplete")
    assert net.opened == 1  # Words already spoken are never repeated.
    assert wire.lost == (damage != "odd")  # A complete response leaves a healthy connection.


async def test_garbage_head_is_not_quoted(rig: Rig) -> None:
    wire = Wire()
    net = rig.wires(wire)
    rig.run.begin(rig.tts)
    await settle()
    wire.protocol.data_received(f"{CONFIG.key}\r\n\r\n".encode())
    await failed(rig, "speech request failed")
    assert net.opened == 1 and wire.aborts == 1


async def test_garbage_ends_with_the_read_window(rig: Rig) -> None:
    """aiohttp then closes gracefully without telling the reader. The peer may stay silent."""
    wire = Wire()
    rig.wires(wire)
    rig.run.begin(rig.tts)
    await settle()
    wire.headers()
    wire.protocol.data_received(b"nonsense\r\n")
    await rig.clock.advance(READ_US - 1)
    assert wire.closing and not wire.lost
    await rig.clock.advance(1)
    assert wire.aborts == 1 and wire.lost and rig.run.peer.sent == ["cancel"]


@pytest.mark.parametrize(
    "head",
    [
        "",
        "Connection: close\r\n",
        "Transfer-Encoding: chunked\r\nContent-Encoding: gzip\r\n",
    ],
)
async def test_body_without_a_marked_end_is_rejected(rig: Rig, head: str) -> None:
    """A cut would look like the end, and compressed bytes would play as noise."""
    wire = Wire()
    rig.wires(wire)
    rig.run.begin(rig.tts)
    await settle()
    wire.head(head)
    if "chunked" in head:
        wire.body(b"\1\2", end=True)
    else:
        wire.protocol.data_received(b"\1\2\3\4")
        wire.drop()
    await failed(rig, "speech rejected")
    assert not rig.run.parts


@pytest.mark.parametrize("sent", [4, 6])
async def test_content_length_marks_the_end(rig: Rig, sent: int) -> None:
    wire = Wire()
    rig.wires(wire)
    rig.run.begin(rig.tts)
    await settle()
    wire.head("Content-Length: 6\r\nContent-Encoding: identity\r\n")
    wire.protocol.data_received(bytes(sent))
    await settle()
    if sent == 6:
        assert rig.run.parts[-1].final and rig.run.parts[-1].sample == 3
    else:
        wire.drop()
        await failed(rig, "speech incomplete")


async def test_oversized_audio_is_stopped(rig: Rig) -> None:
    rig.patch.setattr(azure, "MAX_SAMPLES", 2400)
    wire = Wire()
    rig.wires(wire)
    rig.run.begin(rig.tts)
    await settle()
    wire.headers()
    wire.body(bytes(4800))
    await settle()
    assert rig.failures.reason is None
    wire.body(bytes(4800))
    await settle()
    wire.body(bytes(2))
    await failed(rig, "speech incomplete")
    assert wire.aborts == 1


async def test_slow_reader_pauses_the_socket(rig: Rig) -> None:
    wire = Wire()
    rig.wires(wire)
    rig.run.gate.clear()
    rig.run.begin(rig.tts)
    await settle()
    wire.headers()
    for _ in range(8):
        wire.body(bytes(4800))
    await settle()
    assert len(rig.run.parts) == 1 and wire.paused
    # Playback may take longer than every window. Only waits for the provider count.
    await rig.clock.advance(WAIT_US * 2)
    rig.run.gate.set()
    wire.body(end=True)
    await settle()
    assert rig.run.parts[-1].sample == 8 * 2400 and not wire.paused


# Windows


async def test_response_window_is_granted_in_full(rig: Rig) -> None:
    one, two = Wire(), Wire()
    rig.wires(one, two)
    rig.run.begin(rig.tts, HELLO, SECOND)
    await rig.clock.advance(RESPONSE_US - 1)
    one.reply(b"\1\2")
    await settle()
    assert len(rig.run.parts) == 2 and not rig.run.peer.sent
    await rig.clock.advance(RESPONSE_US - 1)
    assert not rig.run.peer.sent
    await rig.clock.advance(1)
    assert rig.run.peer.sent == ["cancel"] and one.aborts == 1
    assert rig.run.session.trace.counters["timeouts"] == 1
    assert rig.run.marks()["abort"] == rig.run.marks()["dispatched"] == rig.clock.now + 1


async def test_read_window_replaces_the_longer_one(rig: Rig) -> None:
    wire = Wire()
    rig.wires(wire)
    rig.run.begin(rig.tts)
    await settle()
    wire.headers()
    for _ in range(3):
        await rig.clock.advance(READ_US - 1)
        wire.body(b"\1\2")
    await rig.clock.advance(READ_US - 1)
    assert len(rig.run.parts) == 3 and not rig.run.peer.sent
    await rig.clock.advance(1)
    assert rig.run.peer.sent == ["cancel"] and wire.aborts == 1
    assert rig.run.session.trace.counters["timeouts"] == 1


async def test_trickle_is_bounded(rig: Rig) -> None:
    wire = Wire()
    rig.wires(wire)
    rig.run.begin(rig.tts)
    await settle()
    wire.headers()
    for _ in range(9):
        await rig.clock.advance(3_300_000)
        wire.body(b"\1")
    await rig.clock.advance(WAIT_US - 9 * 3_300_000 - 1)
    assert not rig.run.peer.sent
    await rig.clock.advance(1)
    assert rig.run.peer.sent == ["cancel"]


@pytest.mark.parametrize("headers", [False, True])
async def test_answer_in_the_timer_pass_wins(rig: Rig, headers: bool) -> None:
    wire = Wire()
    rig.wires(wire)
    rig.run.begin(rig.tts)
    await settle()
    if headers:
        wire.headers()
        await settle()
    limit = READ_US if headers else RESPONSE_US
    await rig.clock.advance(limit - 1)
    rig.clock.now = limit
    # Wake the timer first, then deliver in the same loop step.
    for _, _, waiter in rig.clock._waiting:
        if not waiter.done():
            waiter.set_result(None)
    if headers:
        wire.body(b"\1\2", end=True)
    else:
        wire.reply(b"\1\2")
    await settle()
    assert rig.run.peer.sent == ["end"] and rig.run.parts[-1].final


# Admission


async def test_refusals_leave_the_turn_alone(rig: Rig) -> None:
    net = rig.wires()
    other = Run(rig.clock)
    errors: list[str] = []

    async def work(fence: object) -> str:
        session = rig.run.session
        stream = session.stream(rig.run.fence, 2)
        assert session.retire(stream)
        for owner, token, text in (
            (session, stream, "Szia."),
            (other.session, rig.run.fence, "Szia."),
            (session, rig.run.fence, ""),
            (session, rig.run.fence, "a" * 501),
        ):
            with pytest.raises(SpeechError) as caught:
                async with rig.tts.speak(owner, token, Segment(0, text, True)):
                    pass
            errors.append(str(caught.value))
        assert session.live(rig.run.fence)
        return "end"

    rig.run.fence = rig.run.session.start(1, work, "cancel")
    await settle()
    assert errors == ["speech unavailable"] * 2 + ["invalid speech segment"] * 2
    assert rig.run.peer.sent == ["end"] and net.opened == 0


async def test_slots_are_bounded(rig: Rig) -> None:
    rig.wires(None, None, None, None)
    runs = [rig.run, Run(rig.clock), Run(rig.clock)]
    refused: list[int] = []

    async def attempt(run: Run, index: int) -> None:
        try:
            async with rig.tts.speak(run.session, run.fence, HELLO):
                raise AssertionError
        except SpeechError as error:
            assert str(error) == "speech busy"
            refused.append(index)

    async with runs[1].session.open(), runs[2].session.open():
        for index, run in enumerate(runs):

            async def work(fence: object, run: Run = run, index: int = index) -> str:
                for _ in range(3):
                    assert run.session.spawn(run.fence, lambda _: attempt(run, index))
                return "end"

            run.fence = run.session.start(1, work, "cancel")
            await settle()
        assert refused == [0, 1, 2, 2, 2] and rig.tts.usage == 4
        # One robot's abort returns only its own slots.
        assert rig.run.session.peer_cancel(rig.run.fence, "ack")
        await settle()
        assert rig.tts.usage == 2


async def test_filler_leaves_answer_timing_alone(rig: Rig) -> None:
    wire = Wire()
    rig.wires(wire)
    rig.run.begin(rig.tts, filler=True)
    await settle()
    wire.reply(b"\1\2")
    await settle()
    marks = rig.run.marks()
    assert rig.run.pcm and marks["requested"] is None and marks["pcm"] is None


@pytest.mark.parametrize(
    ("region", "key"),
    [("", "k"), ("a.b", "k"), ("a/", "k"), ("é", "k"), ("a", ""), ("a", "k\r\nX: y"), ("a", "é")],
)
async def test_configuration_cannot_redirect_or_inject(region: str, key: str) -> None:
    with pytest.raises(ValueError, match="^invalid speech configuration$"):
        Config(region, key)


async def test_values_stay_out_of_text() -> None:
    config = Config("region", "secret")
    segment = Segment(0, "titok", True)
    shown = f"{config} {config!r} {VOICE!r} {segment!r} {Style()!r}"
    assert not any(value in shown for value in ("region", "secret", "titok", VOICE.name))
