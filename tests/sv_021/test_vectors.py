"""Every vector that a device sends into an open session, through the real adapter.

The vectors name both sides' messages. The device's go in as they are on disk. The server's
are decisions of the turn, and the adapter must put exactly those bytes on the wire.
"""

import json
from pathlib import Path
from typing import Any

import pytest

from mikrobi.adapters.v1.turn.shape import Message
from mikrobi.dialogue.turn.ports import Close, Role
from mikrobi.media.codec.opus import Encoder
from tests.harness.clock import settle
from tests.sv_020.owner import outcome
from tests.sv_021.rig import SAMPLES, Room, connected

pytestmark = pytest.mark.asyncio
ROOT = Path("contracts/v1/vectors")
CASES = [
    case
    for path in sorted(ROOT.glob("*.json"))
    for case in json.loads(path.read_bytes())["vectors"]
    if case["direction"] == "D->S" and case["preconditions"].get("session") == "open"
]


def decode(frame: Any) -> Message:
    """A sent frame in the words of the vectors."""
    if not isinstance(frame, bytes):
        assert isinstance(frame, dict)
        return frame
    stream, seq, sample = (int.from_bytes(frame[i : i + 4]) for i in (4, 8, 12))
    fields = {"stream": stream, "seq": seq, "sample": sample, "final": bool(frame[1])}
    return {"type": "media", **fields, "payload": frame[16:].hex()}


class Replay:
    def __init__(self, room: Room, case: Message) -> None:
        self.room, self.case = room, case
        self.unseen: list[Message] = []  # Sent, but not yet named by the vector.
        self.results: list[object] = []
        for name in ("receive", "listen_close"):
            self._observe(name)

    def _observe(self, name: str) -> None:
        original = getattr(self.room.streams, name)

        def observed(*args: object) -> object:
            self.results.append(original(*args))
            return self.results[-1]

        object.__setattr__(self.room.streams, name, observed)

    # Preconditions

    async def prepare(self, state: Message) -> None:
        room, opened = self.room, state["opened"]
        turn: Message | None = state.get("turn")
        live: Any = state.get("stream")
        for number in range(1, opened["turn"] + (turn is None)):
            await room.wake(number)
            room.act.end(room.act.wire.frame("turn_end", outcome="ok", next="idle"))
            await settle()
        up = opened["up"] - (2 if live and live["id"] % 2 else 0)
        room.streams._up_id = room.adapter._uploads = up if up > 0 else -1
        room.streams._down_id = opened["down"] - (2 if live and live["id"] % 2 == 0 else 0)
        if turn and turn["phase"] == "capture":
            await room.listen(turn["id"], live["id"])
            track = room.streams._upload
            # The setter that the contract allows for isolated arithmetic probes.
            track.packets, track.samples = live["packets"], live["samples"]
        elif turn:
            await self._play(turn["id"], opened["up"])
        room.fresh()

    async def _play(self, number: int, upload: int) -> None:
        room = self.room
        if upload:
            room.streams._up_id = room.adapter._uploads = upload - 2
            await room.listen(number, upload)
            counts = {"packets": 0, "samples": 0}
            await room.tell("listen_close", turn=number, stream=upload, reason="stop", **counts)
        else:
            await room.wake(number)
        await room.speak(1, end=False, role=Role.ANSWER if upload else Role.GREETING)

    # Steps

    def _take(self) -> None:
        fresh = [decode(frame) for frame in self.room.fresh()]
        # What blocks the line in block() is not part of the vector.
        self.unseen += [m for m in fresh if m.get("code") != "busy"]

    async def device(self, step: Message) -> Message:
        room = self.room
        raw: Any = bytes.fromhex(step["hex"]) if "hex" in step else step["text"]
        over = room.closed is not None or not room.session.check()
        discarded, before = room.adapter.discarded, len(self.results)
        await room.adapter.receive(raw, raw_text=step.get("frame") == "text")
        await settle()
        self._take()
        if room.link.errors and not over:
            code, close = room.closed or ("", 0)
            assert len(room.link.errors) == 1 and not self.unseen
            return {"result": "close", "code": code, "close": close}
        if over or room.adapter.discarded > discarded:
            assert room.adapter.discarded - discarded == (not over) and not self.unseen
            return {"result": "discard"}
        kind = "media" if "hex" in step else json.loads(step["text"])["type"]
        sent, self.unseen = self.unseen, []
        if sent and sent[0]["type"] == "cancel":
            assert len(sent) == 1
            return {"result": "cancel_turn", "reason": sent[0]["reason"]}
        if len(self.results) > before:
            return outcome(lambda: self.results[-1], raw if isinstance(raw, bytes) else b"")
        if kind == "cancel":
            return {"result": "accept", "replies": sent}
        assert not sent
        return {"result": "accept"}

    async def server(self, step: Message) -> Message:
        """Make the decision behind this message, then look for exactly this message."""
        room = self.room
        raw = bytes.fromhex(step["hex"]) if "hex" in step else b""
        wanted = decode(raw) if raw else json.loads(step["text"])
        self._decide(wanted)
        await settle()
        if wanted["type"] == "turn_end":  # The player's watch ends within its 5 ms step.
            await room.clock.advance(5_000)
        self._take()
        if not self.unseen:
            return {"result": "queued"}
        sent = self.unseen.pop(0)
        for free in ("v", "sid"):
            wanted.pop(free, None)
        assert sent == wanted
        assert room.closed is None
        return {"result": "sent"}

    def _decide(self, m: Message) -> None:
        wire = self.room.wire
        match m["type"]:
            case "listen_close":
                wire.close_upload(Close(m["reason"]))
                return
            case "cancel":
                frame = wire.frame("cancel", reason=m["reason"])
                assert self.room.session.cancel(wire.fence, frame)
                return
        act = self.room.act
        match m["type"]:
            case "transcript":
                act.do(lambda: wire.transcript(m["text"]))
            case "reply_begin":
                act.do(lambda: wire.reply_begin(Role(m["kind"])))
            case "media_begin":
                act.play(Role(m["role"]))
            case "media":
                act.say(b"\1\0" * self._valid(m), end=m["final"])
            case "media_end":
                act.say()
            case "turn_end":
                act.end(wire.frame("turn_end", outcome=m["outcome"], next=m["next"]))

    def _valid(self, media: Message) -> int:
        if not media["final"]:
            return SAMPLES
        controls = [json.loads(s["text"]) for s in self.case["input"] if "text" in s]
        ends = [m for m in controls if m["type"] == "media_end"]
        if not ends:  # Our end follows at once. Here it stays behind the drain of this packet.
            self.room.peer.drained.clear()
            return 1
        return int(ends[0]["samples"]) - int(media["sample"])

    async def event(self, name: str) -> Message:
        """The line is full: another frame waits for its drain, and nothing else gets out."""
        room = self.room
        if name == "block":
            room.peer.drained.clear()
            busy = room.text("error", code="busy", fatal=False)
            assert room.session.send(room.session.socket_fence, busy)
        else:
            room.peer.drained.set()
        await settle()
        self._take()
        messages, self.unseen = self.unseen, []
        return {"result": "committed", "messages": messages}


@pytest.mark.parametrize("case", CASES, ids=lambda case: case["id"])
async def test_vector(case: Message, monkeypatch: pytest.MonkeyPatch) -> None:
    # The published packets are synthetic. Everything around the payload is the adapter's.
    monkeypatch.setattr(Encoder, "encode", lambda self, pcm: bytes.fromhex("d8010203"))
    given = case["preconditions"]
    profile = given["negotiated"]
    assert (profile["down"], profile["max_payload"]) == (20, 512)
    async with connected(up=profile["up"], caps=tuple(profile["caps"])) as room:
        assert room.sid == "s1"
        replay = Replay(room, case)
        if "state" in given:
            await replay.prepare(given["state"])
        for index, (step, expected) in enumerate(zip(case["input"], case["expected"], strict=True)):
            if "event" in step:
                result = await replay.event(step["event"])
            elif step["from"] == "D":
                result = await replay.device(step)
            else:
                result = await replay.server(step)
            assert result == expected, (index, step)
        room.peer.drained.set()


async def test_no_vector_is_missing() -> None:
    ids = {case["id"] for case in CASES}
    assert len(CASES) == len(ids) == 165
    assert {"queued-media-at-cancel", "timing-of-active-turn", "text-at-limit"} <= ids
