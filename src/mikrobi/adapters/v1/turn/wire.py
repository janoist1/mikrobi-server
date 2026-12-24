"""One turn on the wire: what the dialogue decides becomes ordered v1 controls and media."""

from asyncio import TaskGroup
from collections.abc import AsyncIterator, Callable
from dataclasses import dataclass
from json import dumps, loads
from typing import Any, Protocol

from mikrobi.adapters.v1.media.streams import Streams
from mikrobi.adapters.v1.media.tracks import Playback
from mikrobi.adapters.v1.media.wire import Header
from mikrobi.dialogue.turn.ports import Cancel, Close, Next, Outcome, Role
from mikrobi.media.output.stream import OutputStream, Packet
from mikrobi.sessions.core.ports import Clock, Fence, Frame, wait_until
from mikrobi.sessions.core.session import Session
from mikrobi.sessions.resume.records import Exchange

STRING_BYTES = 2048
# Only a backstop for one gap in the audio of a dialogue. SV-017 itself ends the turn after
# 10 s without PCM for the player, so this one acts only if that limit fails.
PAUSE_US = 35_000_000
# The transport may still drain media_end when the device already reports the end. The
# writer allows a drain 250 ms and has no notification for it.
RECHECK_US = 5_000

# A greeting answers nothing, and a filler is not part of the answer.
SPOKEN = (Role.ANSWER, Role.STORY)

# `emotion` is an open name. The device shows neutral eyes for one that it does not know.
EMOTIONS = {
    **dict.fromkeys("😀😃😄😁😊🙂☺", "happy"),
    **dict.fromkeys("😆😂🤣", "laughing"),
    **dict.fromkeys("😍🥰❤", "loving"),
    **dict.fromkeys("😢🙁☹😔", "sad"),
    **dict.fromkeys("😠😡", "angry"),
    **dict.fromkeys("😮😲😯", "surprised"),
    **dict.fromkeys("😴😪", "sleepy"),
    "😭": "crying",
    "🤔": "thinking",
    "😉": "winking",
    "😎": "cool",
}


class Records(Protocol):
    """What a session leaves behind, SV-022's Owner. health and timing raise ValueError."""

    def confirm(self) -> object:
        """Call it for every valid message of the device after its hello."""

    def remember(self, turn: int, exchange: Exchange) -> object:
        """Keep or correct the text of the latest turn. Ignored after its farewell."""

    def end_conversation(self, turn: int, *, farewell: bool) -> object:
        """A resume from this turn on gets no older text, after a farewell none of it either."""

    def health(self, uptime_ms: object, counters: object) -> object:
        """Check and record a `health`."""

    def timing(self, turn: object, retired: int, marks: object) -> object:
        """Check and record a `timing`. `retired` is the last turn that is over."""


def shorten(text: str) -> str:
    """At most 2,048 bytes of whole characters, and none that JSON has to escape at length."""
    plain = "".join(char if char >= " " else " " for char in text)
    return plain.encode(errors="ignore")[:STRING_BYTES].decode(errors="ignore")


@dataclass(frozen=True, slots=True, repr=False)
class Link:
    """What every turn of one open socket shares."""

    session: Session
    clock: Clock
    streams: Streams
    timers: TaskGroup
    """Outlives the session. Its tasks are cancelled without a join."""
    records: Records
    conversation: Callable[[], int]
    """SV-017's number. Text from before a change belongs to no later conversation."""
    sid: str
    caps: frozenset[str]

    def control(self, kind: str, /, **fields: object) -> str:
        message = {"type": kind, "v": 1, "sid": self.sid, **fields}
        return dumps(message, ensure_ascii=False, separators=(",", ":"))


class Reply:
    """One playback stream. `playback` exists once the socket has taken its media_begin."""

    def __init__(self, stream: int, role: Role, progress: Callable[[int], None]) -> None:
        self.stream = stream
        self.role = role
        self.progress = progress
        self.playback: Playback | None = None
        self.output: OutputStream | None = None
        self.token: Fence | None = None
        self.segments: list[str] = []
        self.own: int | None = None  # So many of them are not about a device.
        self.ends: list[int] = []  # Of their words. The one that plays has none yet.

    def exchange(self, heard: str, played: int) -> Exchange:
        """The segments of which the device has played the last word."""
        ends = zip(self.segments, self.ends, strict=False)
        said = [text for text, end in ends if end <= played]
        spoken = " ".join(said)
        return Exchange(heard, spoken, len(spoken) - len(" ".join(said[: self.own])))

    def words_end(self, sample: int) -> None:
        if len(self.ends) < len(self.segments):
            self.ends.append(sample)


class _Pull:
    """The dialogue's audio. It remembers since when the player waits for the next chunk."""

    def __init__(self, clock: Clock, audio: AsyncIterator[bytes]) -> None:
        self._clock = clock
        self._audio = audio
        self.since: int | None = None

    def __aiter__(self) -> "_Pull":
        return self

    async def __anext__(self) -> bytes:
        self.since = self._clock.now
        try:
            return await anext(self._audio)
        finally:
            self.since = None


class TurnWire:
    """The `Wire` port of SV-017 for one turn, and what the device may know of that turn.

    Inv: `replies`, `used`, `told` and `asked` change only when the socket takes a message,
    so they never contain what a fence has withdrawn.
    """

    def __init__(self, link: Link, number: int) -> None:
        self._link = link
        self._session = link.session
        self.number = number
        self.fence: Fence
        self.upload = 0
        self.used: set[int] = set()
        self.replies: list[Reply] = []
        self.told = False  # The end of this turn is out: turn_end or our cancel.
        self.asked = False  # Our cancel is out.
        self._opening: Reply | None = None
        self._heard = ""
        self._conversation = link.conversation()
        self.farewell = False  # This turn ends the conversation, not a silence before it.

    def frame(self, kind: str, /, **fields: object) -> str:
        return self._link.control(kind, turn=self.number, **fields)

    def _send(self, kind: str, /, **fields: object) -> None:
        if not self._session.send(self.fence, self.frame(kind, **fields)):
            raise RuntimeError("control not queued")

    # The port

    def close_upload(self, reason: Close) -> None:
        end = self._link.streams.stop_upload(self.upload, reason)
        if end is None:
            raise RuntimeError("no upload to close")
        counts = {"packets": end.packets, "samples": end.samples}
        self._send("listen_close", stream=self.upload, reason=reason, **counts)

    def transcript(self, text: str) -> None:
        self._heard = text
        self._send("transcript", text=shorten(text), final=True)
        self._remember(Exchange(text, ""))

    def answers(self, question: str) -> None:
        self._heard = question
        self._remember(Exchange(question, ""))

    def reply_begin(self, kind: Role) -> None:
        self._send("reply_begin", kind=kind)

    def cue(self, sample: int, emoji: str | None, caption: str) -> None:
        reply = self._opening
        assert reply is not None
        reply.words_end(sample)  # Of the one before, if nobody has told.
        reply.segments.append(caption)
        if "expressions" in self._link.caps:
            fields: dict[str, Any] = {"emotion": EMOTIONS.get(emoji or "", "neutral")}
            fields["caption"] = shorten(caption)
            self._send("cue", stream=reply.stream, sample=sample, **fields)

    def beside(self, *, whole: bool) -> None:
        reply = self._opening
        assert reply is not None
        if reply.own is None:
            reply.own = 0 if whole else len(reply.segments)

    def words_end(self, sample: int) -> None:
        assert self._opening is not None
        self._opening.words_end(sample)

    async def play(
        self, role: Role, audio: AsyncIterator[bytes], progress: Callable[[int], None]
    ) -> int:
        link, session = self._link, self._session
        # A withdrawn media_begin gives its ID back, so only the last committed one counts.
        self._opening = reply = Reply(link.streams.next_playback, role, progress)
        token = session.stream(self.fence, reply.stream)
        begin = self.frame("media_begin", stream=reply.stream, role=role)
        if not await session.send_control(token, begin):
            raise RuntimeError("stream not opened")
        reply.token = token

        def packet(p: Packet) -> bytes:
            header = Header(reply.stream, p.seq, p.sample, p.padded)
            return header.encode(p.payload, link.streams.down)

        def media_end(packets: int, samples: int) -> str:
            reply.words_end(samples)
            return self.frame("media_end", stream=reply.stream, packets=packets, samples=samples)

        reply.output = OutputStream(
            session,
            token,
            link.clock,
            link.streams.down,
            packet,
            media_end,
            self.cancel(Cancel.TIMEOUT),
            filler=role is Role.FILLER,
        )
        pull = _Pull(link.clock, audio)
        backstop = link.timers.create_task(self._limit_pause(pull))
        try:
            samples = await reply.output.play(pull)
        finally:
            backstop.cancel()
        while not session.retire(token):
            if not session.live(token):
                raise RuntimeError("playback stopped")
            await link.clock.delay(RECHECK_US)
        return samples

    def turn_end(self, outcome: Outcome, following: Next) -> str:
        self.farewell |= following is Next.SLEEP
        return self.frame("turn_end", outcome=outcome, next=following)

    def cancel(self, reason: Cancel) -> str:
        return self.frame("cancel", reason=reason)

    # Behind the port

    async def _limit_pause(self, pull: _Pull) -> None:
        clock = self._link.clock
        while self._session.live(self.fence):
            since = clock.now if pull.since is None else pull.since
            if clock.now >= since + PAUSE_US:
                self._session.trace.increment("timeouts")
                self._session.cancel(self.fence, self.cancel(Cancel.TIMEOUT))
            else:
                await wait_until(clock, since + PAUSE_US)

    def committed(self, frame: Frame) -> None:
        """The socket takes this frame of ours now. Only from here on the device can know it."""
        if isinstance(frame, bytes):
            self._link.streams.commit(frame)
            return
        message = loads(frame)
        if message.get("turn") != self.number:
            return
        match message["type"]:
            case "media_begin":
                reply = self._opening
                assert reply is not None
                reply.playback = self._link.streams.open_playback(reply.stream)
                self.replies.append(reply)
                self.used.add(reply.stream)
            case "media_end":
                counts = message["packets"], message["samples"]
                self._link.streams.end_playback(message["stream"], *counts)
            case "turn_end":
                self.told = True
                self._link.streams.fence()
                self._settled()
            case "cancel":
                self.told = self.asked = True
                self._link.streams.fence()
                self._settled()
            case "cancelled":
                self._settled()

    def report(self, reply: Reply, played: int) -> None:
        """A validated position. Also after the fence, from the report in `cancelled`."""
        reply.progress(played)
        if self._heard and reply.role in SPOKEN:
            exchange = reply.exchange(self._heard, played)
            if exchange.spoken:
                self._remember(exchange)

    def _settled(self) -> None:
        """From this step on the device can offer this turn, so what ended in it counts now."""
        if self._conversation != (number := self._link.conversation()):
            self._conversation = number
            self._link.records.end_conversation(self.number, farewell=self.farewell)

    def _remember(self, exchange: Exchange) -> None:
        self._link.records.remember(self.number, exchange)
