"""The device half of the PR-005 reference model behind the socket double.

Every server frame has to pass the model's view of a legal conversation and
the device itself. The device plays each packet when it arrives.
"""

import json
from collections.abc import Callable
from typing import Any

from mikrobi.sessions.core.ports import Frame
from tests.pr_005.model import Do, Message, Receive
from tests.pr_005.roles import Device
from tests.pr_005.view import View
from tests.sv_006.test_session import Peer

CAPS = ["half_duplex", "cancel", "playout", "silence"]
SHOWN = ("reason", "text", "kind", "role", "caption", "outcome", "next")


class Robot(Peer):
    def __init__(self) -> None:
        super().__init__()
        self.device = Device()
        self.view = View()
        self.flow: list[str] = []
        """Server controls in wire order, as `type:value`."""
        self.stale: list[str] = []
        self.playing = True
        self.heard: Callable[[Message], None] = lambda m: None
        self.work = 0
        self.act("connect", resume=False)
        ack = {"type": "hello_ack", "sid": "s1", "minor": 0, "up": 20, "down": 20, "caps": CAPS}
        ack |= {"max_payload": 512, "resume_state": "fresh", "utc_ms": 0}
        assert self.device.step(Receive(ack)).verdict == "accept"
        self.view.sid, self.view.frame = "s1", dict(self.device.frame)

    async def send(
        self, frame: Frame, allowed: Callable[[], bool], committed: Callable[[], None]
    ) -> None:
        def taken() -> None:
            committed()
            self.take(json.loads(frame))

        await super().send(frame, allowed, taken)

    def take(self, m: Message) -> None:
        if m["type"] != "media":
            self.flow.append(":".join([m["type"], *(str(m[k]) for k in SHOWN if k in m)]))
        if not self.view.is_stale("S", m):
            self.view.check_emission("S", m)
            self.view.apply("S", m)
        step = self.device.step(Receive(m))
        if step.verdict == "discard":
            self.stale.append(m["type"])
            return
        assert step.verdict == "accept", (step, m)
        self._emit(step.effects)
        if m["type"] in {"media", "media_end"} and self.playing:
            self.render()

    def render(self, *, report: bool = True) -> None:
        """Play all that arrived. A padded packet waits for the end control."""
        while (stream := self.device.streams["down"]) and (
            stream.position > stream.played or stream.ended
        ):
            ids = {"turn": self.device.turn.id, "stream": stream.id}
            self.act("render", sid="s1", report=report, **ids)

    def act(self, action: str, **args: Any) -> None:
        step = self.device.step(Do(action, args))
        assert step.verdict == "accept", step
        self._emit(step.effects)

    def _emit(self, effects: tuple[Message, ...]) -> None:
        for effect in effects:
            if effect["effect"] == "send" and effect["message"]["type"] != "hello":
                self.view.check_emission("D", effect["message"])
                self.view.apply("D", effect["message"])
                self.heard(effect["message"])

    def open_upload(self, mode: str, pre: int = 0) -> int:
        if self.device.speaker == "tail":
            self.act("tail_clear")
        self.work += 1
        self.act("listen", mode=mode, pre=pre, work=self.work)
        return self.device.turn.id

    @property
    def uploading(self) -> bool:
        return self.device.streams["up"] is not None

    def played(self, role: str) -> list[int]:
        """Samples that the speaker got from each stream of this role in the last turn."""
        return [stream.played for stream in self.device.turn.outputs if stream.role == role]
