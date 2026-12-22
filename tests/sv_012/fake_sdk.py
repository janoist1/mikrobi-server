"""A stand-in for azure.cognitiveservices.speech 1.53.2, limited to the names that the wheel has.

Unknown names raise AttributeError, unknown arguments raise TypeError.
"""

from collections.abc import Callable
from enum import Enum
from threading import Event as Flag
from types import SimpleNamespace
from typing import Any


class PropertyId(Enum):
    SpeechServiceConnection_EnableAudioLogging = 3202
    Speech_SegmentationSilenceTimeoutMs = 9002


class ProfanityOption(Enum):
    Raw = 2


class ResultReason(Enum):
    NoMatch = 0
    RecognizingSpeech = 2
    RecognizedSpeech = 3


class CancellationReason(Enum):
    Error = 1
    EndOfStream = 2


class SpeechConfig:
    def __init__(self, subscription: str, region: str) -> None:
        self.subscription, self.region = subscription, region
        self.speech_recognition_language = "en-US"
        self.properties: dict[PropertyId, str] = {}
        self.profanity: ProfanityOption | None = None

    def set_property(self, property_id: PropertyId, value: str) -> None:
        assert isinstance(property_id, PropertyId) and isinstance(value, str)
        self.properties[property_id] = value

    def set_profanity(self, profanity_option: ProfanityOption) -> None:
        self.profanity = profanity_option


class AudioStreamFormat:
    def __init__(self, samples_per_second: int, bits_per_sample: int, channels: int) -> None:
        self.layout = samples_per_second, bits_per_sample, channels


class PushAudioInputStream:
    def __init__(self, stream_format: AudioStreamFormat) -> None:
        self.format = stream_format
        self.data = b""
        self.closed = False
        self.on_close: Callable[[], None] = lambda: None

    def write(self, buffer: bytes) -> None:
        assert not self.closed
        self.data += buffer

    def close(self) -> None:
        self.closed = True
        self.on_close()


class AudioConfig:
    def __init__(self, stream: PushAudioInputStream) -> None:
        self.stream = stream


class Signal:
    def __init__(self) -> None:
        self.callbacks: list[Callable[[Any], None]] = []

    def connect(self, callback: Callable[[Any], None]) -> None:
        self.callbacks.append(callback)

    def fire(self, event: Any = None) -> None:
        for callback in self.callbacks:
            callback(event)


class Future:
    def __init__(self, gate: Flag, error: Exception | None = None) -> None:
        self.gate, self.error = gate, error

    def get(self) -> None:
        assert self.gate.wait(10)
        if self.error:
            raise self.error


class SpeechRecognizer:
    def __init__(self, speech_config: SpeechConfig, audio_config: AudioConfig) -> None:
        self.config, self.stream = speech_config, audio_config.stream
        self.recognizing, self.recognized = Signal(), Signal()
        self.canceled, self.session_stopped = Signal(), Signal()
        self.started = self.stopped = 0
        self.start_error: Exception | None = None
        self.stop_error: Exception | None = None
        self.stop_gate = Flag()
        self.stop_gate.set()
        self.phrases: list[str] = []

    def start_continuous_recognition_async(self) -> Future:
        self.started += 1
        gate = Flag()
        gate.set()
        return Future(gate, self.start_error)

    def stop_continuous_recognition_async(self) -> Future:
        self.stopped += 1
        return Future(self.stop_gate, self.stop_error)

    def text(self, kind: str, text: str, offset_ms: int, duration_ms: int) -> None:
        """Offsets are 100 ns ticks. Interim and final results use separate signals."""
        reason = getattr(ResultReason, kind)
        result = SimpleNamespace(
            text=text, reason=reason, offset=offset_ms * 10_000, duration=duration_ms * 10_000
        )
        interim = reason is ResultReason.RecognizingSpeech
        (self.recognizing if interim else self.recognized).fire(SimpleNamespace(result=result))

    def cancel(self, kind: str) -> None:
        details = SimpleNamespace(reason=getattr(CancellationReason, kind), error_details="titok")
        self.canceled.fire(SimpleNamespace(cancellation_details=details))


class PhraseListGrammar:
    def __init__(self, recognizer: SpeechRecognizer) -> None:
        self.recognizer = recognizer

    @classmethod
    def from_recognizer(cls, recognizer: SpeechRecognizer) -> "PhraseListGrammar":
        return cls(recognizer)

    def addPhrase(self, phrase: str) -> None:
        self.recognizer.phrases.append(phrase)


class FakeSdk:
    """The module. `made` lists the recognizers, `prepare` can arm each before its use."""

    def __init__(self, prepare: Callable[[SpeechRecognizer], None] = lambda _: None) -> None:
        self.made: list[SpeechRecognizer] = []
        self.prepare = prepare
        self.PropertyId: Any = PropertyId
        self.ProfanityOption: Any = ProfanityOption
        self.ResultReason: Any = ResultReason
        self.CancellationReason: Any = CancellationReason
        self.SpeechConfig: Any = SpeechConfig
        self.SpeechRecognizer: Any = self._recognizer
        self.PhraseListGrammar: Any = PhraseListGrammar
        self.audio: Any = SimpleNamespace(
            AudioStreamFormat=AudioStreamFormat,
            PushAudioInputStream=PushAudioInputStream,
            AudioConfig=AudioConfig,
        )

    def _recognizer(
        self, speech_config: SpeechConfig, audio_config: AudioConfig
    ) -> SpeechRecognizer:
        recognizer = SpeechRecognizer(speech_config, audio_config)
        self.made.append(recognizer)
        self.prepare(recognizer)
        return recognizer
