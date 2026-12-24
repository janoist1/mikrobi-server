"""Child side of the Azure Speech SDK adapter. Nothing here runs in the session process.

`serve` is the worker entry point. The SDK is imported only there, because its
import loads a native library. Names follow the 1.53.2 wheel. No diagnostics
logger is started, and the Python SDK documents no other telemetry switch.

The worker has an empty environment, so it always speaks the default language of the package
language. With a second pack the locale has to come in the BEGIN frame.
"""

import threading
from collections.abc import Callable
from importlib import import_module
from typing import Any, Protocol

from mikrobi.language import pack
from mikrobi.providers.asr import wire
from mikrobi.providers.asr.ports import BYTES_PER_MS, ENDED, FAILED, Event, Kind

SEGMENT_SILENCE_MS = 600
TICKS_PER_US = 10


class Pipe(Protocol):
    """The part of a connected blocking stream socket that this side uses."""

    def recv(self, size: int, /) -> bytes:
        """Return at most size bytes, or none at the end of the stream."""
        ...

    def sendall(self, data: bytes, /) -> None:
        """Write everything or raise OSError."""
        ...


class Sdk(Protocol):
    """The names used from azure.cognitiveservices.speech. It ships no type information."""

    SpeechConfig: Any
    SpeechRecognizer: Any
    PhraseListGrammar: Any
    PropertyId: Any
    ProfanityOption: Any
    ResultReason: Any
    CancellationReason: Any
    audio: Any


def load_sdk() -> Sdk:
    module: Any = import_module("azure.cognitiveservices.speech")
    sdk: Sdk = module
    return sdk


def build(sdk: Sdk, key: str, region: str, phrases: tuple[str, ...]) -> tuple[Any, Any]:
    """Construct a push stream and its recognizer. This opens no connection."""
    config = sdk.SpeechConfig(subscription=key, region=region)
    config.speech_recognition_language = pack.LOCALE
    config.set_profanity(sdk.ProfanityOption.Raw)
    names = sdk.PropertyId
    config.set_property(names.SpeechServiceConnection_EnableAudioLogging, "false")
    config.set_property(names.Speech_SegmentationSilenceTimeoutMs, str(SEGMENT_SILENCE_MS))
    layout = sdk.audio.AudioStreamFormat(
        samples_per_second=BYTES_PER_MS * 1_000 // 2, bits_per_sample=16, channels=1
    )
    stream = sdk.audio.PushAudioInputStream(layout)
    recognizer = sdk.SpeechRecognizer(config, audio_config=sdk.audio.AudioConfig(stream=stream))
    grammar = sdk.PhraseListGrammar.from_recognizer(recognizer)
    for phrase in phrases:
        grammar.addPhrase(phrase)
    return stream, recognizer


class _Stream:
    """One SDK recognizer. Its callbacks arrive on SDK threads.

    Inv: one terminal event, and nothing after it or after stop.
    """

    def __init__(self, sdk: Sdk, send: Callable[[Event], None], *args: Any) -> None:
        self._sdk = sdk
        self._send = send
        self._lock = threading.Lock()
        self._over = False
        self.audio, self._recognizer = build(sdk, *args)
        self._recognizer.recognizing.connect(lambda event: self._text(Kind.PARTIAL, event))
        self._recognizer.recognized.connect(lambda event: self._text(Kind.FINAL, event))
        self._recognizer.canceled.connect(self._canceled)
        self._recognizer.session_stopped.connect(lambda _: self._emit(ENDED))
        # The push stream takes audio while the service still connects, so do not wait here.
        starting = self._recognizer.start_continuous_recognition_async()
        threading.Thread(target=self._confirm, args=(starting,), daemon=True).start()

    def _confirm(self, starting: Any) -> None:
        try:
            starting.get()
        except Exception:
            self._emit(FAILED)

    def _emit(self, event: Event) -> None:
        with self._lock:
            if self._over:
                return
            self._over = event.kind in (Kind.ENDED, Kind.FAILED)
            self._send(event)

    def _text(self, kind: Kind, event: Any) -> None:
        result = event.result
        text = "" if result.reason == self._sdk.ResultReason.NoMatch else result.text or ""
        self._emit(Event(kind, text, (result.offset + result.duration) // TICKS_PER_US))

    def _canceled(self, event: Any) -> None:
        # The end of the stream also cancels, and session_stopped follows it.
        if event.cancellation_details.reason == self._sdk.CancellationReason.Error:
            self._emit(FAILED)

    def stop(self) -> None:
        """May hang in native code. The parent bounds that by killing this process."""
        with self._lock:
            self._over = True
        self._recognizer.stop_continuous_recognition_async().get()


def _read(pipe: Pipe, size: int) -> bytes:
    data = b""
    while len(data) < size and (part := pipe.recv(size - len(data))):
        data += part
    return data


def serve(pipe: Pipe, load: Callable[[], Sdk] = load_sdk) -> None:
    """Follow the parent's frames until it closes the link. Never report a reason."""
    sending = threading.Lock()

    def send(frame: bytes) -> None:
        with sending:
            pipe.sendall(frame)

    def report(event: Event) -> None:
        try:
            send(wire.pack_event(event))
        except OSError:
            pass  # The parent has gone. The main loop sees the same end.

    stream: _Stream | None = None
    try:
        sdk = load()
        while header := _read(pipe, wire.HEADER_BYTES):
            tag, size = wire.parse_header(header)
            body = _read(pipe, size)
            if len(body) != size:
                break
            if tag is wire.Tag.BEGIN:
                if stream is not None:
                    stream.stop()  # Never two recognizers at once.
                stream = _Stream(sdk, report, *wire.parse_begin(body))
            elif tag is wire.Tag.AUDIO and stream is not None:
                stream.audio.write(body)
                send(wire.pack(wire.Tag.TAKEN))
            elif tag is wire.Tag.END and stream is not None:
                stream.audio.close()
            else:
                raise ValueError("unexpected frame")
    except Exception:
        report(FAILED)
    if stream is not None:
        try:
            stream.stop()
        except Exception:
            pass  # The outcome is already reported. A clean exit must not fail the turn.
