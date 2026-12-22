"""The child side against a fake SDK, over a real socket pair and with real SDK threads."""

import socket
import sys
from collections.abc import Callable, Iterator
from contextlib import contextmanager
from threading import Thread

import pytest

from mikrobi.providers.asr import wire
from mikrobi.providers.asr.azure import build, load_sdk, serve
from mikrobi.providers.asr.ports import Event, Kind
from tests.sv_012 import fake_sdk
from tests.sv_012.fake_sdk import FakeSdk, SpeechRecognizer

KEY, REGION = "syntheticKey1", "westeurope"


class Parent:
    def __init__(self, end: socket.socket) -> None:
        self.end = end

    def begin(self, *phrases: str) -> None:
        self.end.sendall(wire.pack_begin(KEY, REGION, phrases))

    def write(self, pcm: bytes) -> None:
        self.end.sendall(wire.pack(wire.Tag.AUDIO, pcm))
        assert self.read() == (wire.Tag.TAKEN, b"")

    def finish(self) -> None:
        self.end.sendall(wire.pack(wire.Tag.END))

    def read(self) -> tuple[wire.Tag, bytes] | None:
        header = self.end.recv(wire.HEADER_BYTES, socket.MSG_WAITALL)
        if not header:
            return None
        tag, size = wire.parse_header(header)
        return tag, self.end.recv(size, socket.MSG_WAITALL) if size else b""

    def event(self) -> Event:
        frame = self.read()
        assert frame and frame[0] is wire.Tag.EVENT
        return wire.parse_event(frame[1])


@contextmanager
def child(load: Callable[[], object]) -> Iterator[Parent]:
    """Leaving the block closes the link and requires a clean exit of serve."""
    ours, theirs = socket.socketpair()
    ours.settimeout(10)
    errors: list[BaseException] = []

    def main() -> None:
        try:
            serve(theirs, load)  # type: ignore[arg-type]
        except BaseException as error:
            errors.append(error)
        finally:
            theirs.close()

    thread = Thread(target=main)
    thread.start()
    try:
        yield Parent(ours)
    finally:
        ours.close()
        thread.join(10)
    assert not thread.is_alive() and not errors


def test_construction_is_private_and_hungarian() -> None:
    sdk = FakeSdk()
    stream, recognizer = build(sdk, KEY, REGION, ("Mikrobi", "Kék Hold"))
    config = recognizer.config
    assert (config.subscription, config.region) == (KEY, REGION)
    assert config.speech_recognition_language == "hu-HU"
    assert config.profanity is fake_sdk.ProfanityOption.Raw
    assert config.properties == {
        fake_sdk.PropertyId.SpeechServiceConnection_EnableAudioLogging: "false",
        fake_sdk.PropertyId.Speech_SegmentationSilenceTimeoutMs: "600",
    }
    assert stream.format.layout == (16_000, 16, 1) and recognizer.stream is stream
    assert recognizer.phrases == ["Mikrobi", "Kék Hold"] and not recognizer.started


def test_import_is_lazy(monkeypatch: pytest.MonkeyPatch) -> None:
    assert not any(name.partition(".")[0] == "azure" for name in sys.modules)
    name = "azure.cognitiveservices.speech"
    sdk = FakeSdk()
    for module in ("azure", "azure.cognitiveservices", name):
        monkeypatch.setitem(sys.modules, module, sdk)
    assert load_sdk() is sdk


def test_results_and_end() -> None:
    sdk = FakeSdk()
    with child(lambda: sdk) as parent:
        parent.begin("Mikrobi")
        parent.write(b"ab" * 320)
        parent.write(b"cd" * 320)
        (recognizer,) = sdk.made
        assert recognizer.stream.data == b"ab" * 320 + b"cd" * 320
        assert recognizer.started == 1 and recognizer.phrases == ["Mikrobi"]
        recognizer.text("RecognizingSpeech", "szia", 10, 25)
        assert parent.event() == Event(Kind.PARTIAL, "szia", 35_000)
        recognizer.text("RecognizedSpeech", "Szia, őz!", 10, 30)
        assert parent.event() == Event(Kind.FINAL, "Szia, őz!", 40_000)
        recognizer.text("NoMatch", "zaj", 0, 0)
        assert parent.event() == Event(Kind.FINAL, "", 0)

        def stopped() -> None:
            recognizer.cancel("EndOfStream")
            recognizer.session_stopped.fire()

        recognizer.stream.on_close = stopped
        parent.finish()
        assert parent.event() == Event(Kind.ENDED)
        recognizer.text("RecognizedSpeech", "Késő.", 0, 0)
        recognizer.cancel("Error")
        parent.begin()
        parent.write(b"\0\0")
        assert recognizer.stopped == 1 and len(sdk.made) == 2
        recognizer.text("RecognizedSpeech", "Régi.", 0, 0)
        sdk.made[1].text("RecognizedSpeech", "Új.", 0, 0)
        assert parent.event().text == "Új."  # Nothing of the first attempt came in between.
    assert sdk.made[1].stopped == 1


def test_stopped_attempt_is_silent() -> None:
    sdk = FakeSdk()
    with child(lambda: sdk) as parent:
        parent.begin()
        parent.write(b"\0\0")
        parent.begin()
        parent.write(b"\0\0")
        sdk.made[0].text("RecognizedSpeech", "Régi.", 0, 0)
        sdk.made[0].session_stopped.fire()
        parent.write(b"\0\0")  # The next frame is this acknowledgement.


def test_only_owned_audio_is_acknowledged() -> None:
    sdk = FakeSdk()
    with child(lambda: sdk) as parent:
        parent.begin()
        parent.finish()  # The fake refuses audio after this.
        parent.end.sendall(wire.pack(wire.Tag.AUDIO, b"\0\0"))
        assert parent.event() == Event(Kind.FAILED) and parent.read() is None


def arm(name: str) -> Callable[[SpeechRecognizer], None]:
    return lambda recognizer: setattr(recognizer, name, RuntimeError("titok"))


def test_errors_carry_no_detail() -> None:
    def missing() -> object:
        raise ModuleNotFoundError("titok")

    with child(missing) as parent:
        assert parent.read() == (wire.Tag.EVENT, b'["failed", "", 0]') and parent.read() is None
    with child(lambda: FakeSdk(arm("start_error"))) as parent:
        parent.begin()
        assert parent.read() == (wire.Tag.EVENT, b'["failed", "", 0]')
    sdk = FakeSdk()
    with child(lambda: sdk) as parent:
        parent.begin()
        parent.write(b"\0\0")
        sdk.made[0].cancel("Error")
        assert parent.read() == (wire.Tag.EVENT, b'["failed", "", 0]')
        sdk.made[0].session_stopped.fire()
        parent.write(b"\0\0")  # No second terminal in between.


def test_parent_that_left_first_is_a_clean_exit() -> None:
    class Gone:
        def recv(self, size: int, /) -> bytes:
            return b"?" * size

        def sendall(self, data: bytes, /) -> None:
            raise BrokenPipeError

    serve(Gone(), FakeSdk)


def test_failed_stop_still_exits_cleanly() -> None:
    sdk = FakeSdk(arm("stop_error"))
    with child(lambda: sdk) as parent:
        parent.begin()
        parent.write(b"\0\0")
    assert sdk.made[0].stopped == 1


@pytest.mark.parametrize(
    "data",
    [
        wire.pack(wire.Tag.AUDIO, b"\0\0"),
        wire.pack(wire.Tag.END),
        wire.pack(wire.Tag.TAKEN),
        b"?\0\0\0\0",
        b"A\xff\xff\xff\xff",
        wire.pack(wire.Tag.BEGIN, b"[]"),
    ],
)
def test_malformed_frames_fail(data: bytes) -> None:
    sdk = FakeSdk()
    with child(lambda: sdk) as parent:
        parent.end.sendall(data)
        assert parent.event() == Event(Kind.FAILED) and parent.read() is None
    assert not sdk.made


def test_truncated_frame_is_an_exit_without_a_result() -> None:
    with child(FakeSdk) as parent:
        parent.end.sendall(wire.pack(wire.Tag.AUDIO, b"\0\0")[:-1])
        parent.end.shutdown(socket.SHUT_WR)
        assert parent.read() is None


@pytest.mark.parametrize("body", [b"{", b'["final", 1, 0]', b'["final", "", 1.5]', b'["x", "", 0]'])
def test_malformed_events_are_rejected(body: bytes) -> None:
    with pytest.raises(ValueError):
        wire.parse_event(body)
    with pytest.raises(ValueError):
        wire.pack(wire.Tag.AUDIO, bytes(wire.MAX_BODY + 1))
    with pytest.raises(ValueError):
        wire.parse_header(b"A\0")
