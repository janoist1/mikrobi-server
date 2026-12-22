"""Prove the frozen PR-002 join independently of the session implementation."""

from threading import Event, Lock, Thread

import pytest

from mikrobi.metrics.trace import Trace
from mikrobi.sessions.core.ports import Fence
from tests.harness.clock import Clock, settle
from tests.sv_006.test_session import PACKET, Peer, make, waiting
from tools.compare.join import CORPUS, REGISTRY, ROOT, join
from tools.metrics.contract import derive_row, load_object, validate_record


@pytest.mark.asyncio
async def test_speech_stages_join() -> None:
    clock, peer = Clock(), Peer()
    session = make(peer, clock)
    stages = (
        "server_packet_received",
        "server_first_usable_pcm",
        "server_endpoint_decided",
        "server_asr_final",
        "server_reply_dispatched",
        "server_first_model_text",
        "server_first_speakable_segment",
        "server_synthesis_requested",
        "server_first_synthesis_pcm",
        "server_first_opus",
    )

    async def speak(f: Fence) -> str:
        for name in stages:
            assert session.mark(f, name)
            await clock.delay(5)
        stream = session.stream(f, 2)
        assert session.send(stream, PACKET)
        return "end"

    async with session.open():
        f = session.start(1, speak, "cancel")
        await clock.advance(50)
        assert peer.sent == [PACKET, "end"]
        assert not session.mark(f, "server_packet_received")
        trace = session.trace
        assert [trace.markers[name] for name in stages] == list(range(1, 51, 5))
        assert trace.markers["server_socket_write"] == 51
        assert trace.markers["server_output_drained"] == 51
        record = load_object(ROOT / "examples/wake.json")["record"]
        device = record | {"markers": {"device": record["markers"]["device"]}}
        server = record | trace.snapshot()
        assert join([device], [server], []).counts["server"]["paired"] == 1
        session.start(2, waiting, "cancel", applicable=("server_socket_write",))
        assert session.trace.markers == {"server_socket_write": None}


@pytest.mark.asyncio
async def test_dispatch_is_separate_from_remote_completion() -> None:
    clock, peer = Clock(), Peer()
    session = make(peer, clock)
    deadlines: list[int] = []
    async with session.open():
        f = session.start(1, waiting, "cancel", applicable=())
        assert session.on_cancel(f, "asr", deadlines.append)
        assert session.on_cancel(f, "tts", deadlines.append)
        await clock.advance(7)
        assert session.peer_cancel(f, "ack")
        assert deadlines == [1_000_007] * 2
        assert not session.on_cancel(f, "model", deadlines.append)
        await settle()
        assert peer.sent == ["ack"]
        trace = session.trace
        for suffix in ("received", "output_dropped", "turn_fenced", "local_work_stopped"):
            assert trace.markers["server_abort_" + suffix] == 8
        assert trace.markers["server_cancel_dispatch_complete"] == 8
        assert trace.markers["server_asr_cancel_dispatched"] == 8
        assert trace.markers["server_tts_cancel_completed"] is None
        record = load_object(ROOT / "examples/abort.json")["record"]
        validate_record(REGISTRY, record | trace.snapshot())


def test_allowlist_and_first_observation() -> None:
    clock = Clock()
    trace = Trace(clock)
    trace.mark("server_first_opus")
    clock.now += 20
    trace.mark("server_first_opus")
    assert trace.markers["server_first_opus"] == 1
    for invalid in (
        "device_app_entry",
        "synthetic",
        "server_last_voiced_sample",
        "server_cancel_dispatch_complete",
    ):
        with pytest.raises(ValueError, match="^invalid marker$"):
            trace.mark(invalid)
    for name, value in [
        ("drops", -1),
        ("drops", True),
        ("drops", 2**32),
        ("rss_bytes", 2**40 + 1),
        ("synthetic", 1),
    ]:
        with pytest.raises(ValueError, match="^invalid counter$"):
            trace.sample(name, value)
    trace.sample("rss_bytes", 2**40)
    trace.sample("event_loop_lag_us", 0)
    trace.sample("active_workers", 2)
    assert trace.counters["active_workers"] == 2
    assert "synthetic" not in repr(trace.snapshot())
    clock.now = 1
    with pytest.raises(ValueError):
        trace.mark("server_socket_write")


@pytest.mark.parametrize(("voice", "projected"), [(11, 63), (9, None), (12, None), (None, None)])
def test_capture_projection(voice: int | None, projected: int | None) -> None:
    clock = Clock()
    trace = Trace(clock)
    trace.mark("server_first_usable_pcm", sample=10)
    clock.now += 1
    trace.mark("server_first_usable_pcm", sample=11)
    clock.now += 99
    trace.mark("server_endpoint_decided", sample=voice)
    assert trace.markers["server_last_voiced_sample"] == projected
    record = load_object(ROOT / "examples/wake.json")["record"]
    validate_record(REGISTRY, record | trace.snapshot())


@pytest.mark.asyncio
async def test_stalled_send_is_not_a_write() -> None:
    clock, peer = Clock(), Peer()
    session = make(peer, clock)
    peer.ready.clear()
    async with session.open():
        f = session.start(1, waiting, "stop")
        s = session.stream(f, 2)
        assert session.mark(s, "server_first_opus")
        assert session.send(s, PACKET)
        await clock.advance(40_000)
        assert session.trace.markers["server_socket_write"] is None
        peer.ready.set()
        await settle()
        assert session.trace.markers["server_socket_write"] == 40_001


def test_invalid_projection_and_dispatch() -> None:
    trace = Trace(Clock())
    with pytest.raises(ValueError):
        trace.mark("server_first_usable_pcm", sample=-1)
    with pytest.raises(ValueError):
        trace.dispatch("asr", True)
    trace.mark("server_abort_received")
    with pytest.raises(ValueError):
        trace.dispatch("unknown", True)


@pytest.mark.asyncio
async def test_unfinished_endpoint_counts_as_missing() -> None:
    clock, peer = Clock(), Peer()
    session = make(peer, clock)
    async with session.open():
        first = session.start(1, waiting, "stop")
        assert session.peer_cancel(first, "ack")
        await settle()
        record = load_object(ROOT / "examples/abort.json")["record"] | session.trace.snapshot()
        row = derive_row(REGISTRY, "last_voice_to_endpoint", [record], corpus=CORPUS)
        assert (row["attempted"], row["valid"], row["missing"]) == (1, 0, 1)
        assert row["outcomes"]["cancelled"] == 1
        assert Trace(clock, ()).markers == {}


def test_output_drain_preserves_first_observation() -> None:
    clock = Clock()
    trace = Trace(clock)
    trace.media_written()
    clock.now += 20
    trace.media_written()
    trace.finish_output()
    assert trace.markers["server_output_drained"] == 21
    clock.now += 10
    trace.media_written()
    trace.finish_output()
    assert trace.markers["server_output_drained"] == 21


def test_snapshot_during_endpoint_projection(monkeypatch: pytest.MonkeyPatch) -> None:
    projecting, reader_ready = Event(), Event()
    mutex = Lock()
    record: dict[str, object] = {}

    class ObservedLock:
        def __enter__(self) -> None:
            if not mutex.acquire(blocking=False):
                reader_ready.set()
                mutex.acquire()

        def __exit__(self, *args: object) -> None:
            mutex.release()

    class PausedTrace(Trace):
        def _project(self, voiced: int | None, endpoint: int) -> None:
            projecting.set()
            # Resume once the reader has either blocked or returned a snapshot.
            reader_ready.wait()
            super()._project(voiced, endpoint)

    def observe() -> None:
        projecting.wait()
        try:
            record.update(trace.snapshot())
        finally:
            reader_ready.set()

    clock = Clock()
    trace = PausedTrace(clock)
    monkeypatch.setattr(trace, "_lock", ObservedLock())
    trace.mark("server_first_usable_pcm", sample=10)
    clock.now += 100
    reader = Thread(target=observe)
    reader.start()
    try:
        trace.mark("server_endpoint_decided", sample=11)
    finally:
        projecting.set()
        reader.join()
    assert record == trace.snapshot()
    assert record["server_capture_samples"] == {"anchor": 10, "last_voiced": 11}


def test_snapshot_copies_one_instant(monkeypatch: pytest.MonkeyPatch) -> None:
    clock = Clock()
    trace = Trace(clock)
    trace.mark("server_first_usable_pcm", sample=10)
    before = trace.snapshot()
    clock.now += 100
    mutex = Lock()

    class UpdateOnRelease:
        updated = False

        def __enter__(self) -> None:
            mutex.acquire()

        def __exit__(self, *args: object) -> None:
            mutex.release()
            if not self.updated:
                # Model the owner resuming as soon as the reader releases the lock.
                self.updated = True
                trace.mark("server_endpoint_decided", sample=11)
                trace.increment("stale_effects")

    monkeypatch.setattr(trace, "_lock", UpdateOnRelease())
    assert trace.snapshot() == before
    assert trace.counters["stale_effects"] == 1
    assert "server_capture_samples" in trace.snapshot()
