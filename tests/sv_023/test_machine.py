"""Random histories of three devices against a model that knows every operation it started."""

from dataclasses import dataclass, replace

from hypothesis import settings
from hypothesis import strategies as st
from hypothesis.stateful import RuleBasedStateMachine, invariant, rule

from mikrobi.tools.registry.types import Code, Peer, Result, Ticket
from tests.sv_023.world import OWNER, TTL, World, peer

SCOPES = [OWNER, replace(OWNER, household="h2"), replace(OWNER, device="d2")]
DEVICE = st.integers(0, len(SCOPES) - 1)
PICK = st.integers(0, 5)  # Counted back from the newest operation.
SETTLED = {"ok": Code.OK, "failed": Code.FAILED, "unknown": Code.UNKNOWN, "busy": Code.FAILED}


@dataclass(eq=False)
class Op:
    id: str
    owner: int
    peer: Peer
    turn: list[bool]
    deadline: int
    target: "Op | None" = None
    probe: bool = False
    sent: bool = False
    result: Code | None = None
    uncertain: bool = False

    def settle(self, result: Code) -> None:
        self.result = Code.FAILED if self.probe and result is Code.UNKNOWN else result
        self.uncertain = self.result is Code.UNKNOWN


class Devices(RuleBasedStateMachine):
    def __init__(self) -> None:
        super().__init__()
        self.peers = [peer(scope, "s1") for scope in SCOPES]
        self.turns = [[True] for _ in SCOPES]
        self.world = World(*self.peers)
        self.ops: list[Op] = []
        self.runs = 0

    def settle_due(self) -> None:
        for op in self.ops:
            if op.result is None and self.world.now >= op.deadline + op.sent:
                op.settle(Code.UNKNOWN if op.sent else Code.FAILED)
            elif op.result is None and not op.sent and not op.turn[0]:
                op.settle(Code.FAILED)

    def pick(self, back: int) -> Op | None:
        return self.ops[-1 - back] if back < len(self.ops) else None

    def add(self, device: int, got: Ticket | Result, target: Op | None = None) -> None:
        assert isinstance(got, Ticket) and got.id not in {op.id for op in self.ops}
        turn, deadline = self.turns[device], self.world.now + TTL
        probe = target is not None
        self.ops.append(Op(got.id, device, self.peers[device], turn, deadline, target, probe))

    @rule(device=DEVICE)
    def reserve(self, device: int) -> None:
        turn = self.turns[device]
        got = self.world.try_reserve(by=self.peers[device], live=lambda: turn[0])
        mine = [op for op in self.ops if op.owner == device and not op.probe]
        if any(op.result is None or op.uncertain for op in mine):
            assert got == Result(Code.BUSY)
        else:
            self.add(device, got)

    @rule(device=DEVICE, back=PICK)
    def read_back(self, device: int, back: int) -> None:
        if (op := self.pick(back)) is None:
            return
        turn = self.turns[device]
        got = self.world.try_reserve(
            "status", by=self.peers[device], live=lambda: turn[0], readback_for=op.id
        )
        if op.owner == device and op.uncertain:
            self.add(device, got, op)
        else:
            assert got == Result(Code.INVALID)

    @rule(device=DEVICE, back=PICK, fate=st.sampled_from(["taken", "taken", "refused", "broken"]))
    def dispatch(self, device: int, back: int, fate: str) -> None:
        if (op := self.pick(back)) is None:
            return

        def on_send() -> bool:
            if fate == "broken":
                raise OSError
            return fate == "taken"

        self.world.on_send = on_send
        due = self.peers[device] is op.peer and not op.sent and op.result is None
        handed = self.world.registry.dispatch(self.peers[device], op.id)
        assert handed is (due and fate != "refused")
        if due:
            op.sent = True
            if fate != "taken":
                op.settle(Code.UNKNOWN if fate == "broken" else Code.FAILED)

    @rule(device=DEVICE, back=PICK, status=st.sampled_from([*SETTLED, "pending"]))
    def answer(self, device: int, back: int, status: str) -> None:
        if (op := self.pick(back)) is None:
            return
        due = self.peers[device] is op.peer and op.sent and op.result is None
        settles = due and status in SETTLED
        by = self.peers[device]
        assert self.world.answer(op.id, by=by, status=status, data={"level": 1}) is settles
        if settles:
            op.settle(SETTLED[status])
            if op.target and status == "ok":
                op.target.uncertain = False

    @rule(device=DEVICE, back=PICK)
    def cancel(self, device: int, back: int) -> None:
        if (op := self.pick(back)) is None:
            return
        self.world.registry.cancel(self.peers[device], op.id)
        if self.peers[device] is op.peer and not op.sent and op.result is None:
            op.settle(Code.FAILED)

    @rule(device=DEVICE, reconnect=st.booleans())
    def abort(self, device: int, reconnect: bool) -> None:
        self.turns[device][0] = False
        self.turns[device] = [True]
        if reconnect:
            old = self.peers[device]
            self.world.online.discard(old.admission)
            self.peers[device] = peer(SCOPES[device], old.sid + "x")
            self.world.online.add(self.peers[device].admission)

    @rule(ms=st.integers(1, TTL))
    def tick(self, ms: int) -> None:
        self.world.now += ms

    @rule()
    def restart(self) -> None:
        self.runs += 1
        self.world.registry.restart(f"n{self.runs}")
        self.settle_due()
        for op in self.ops:
            if op.result is None:
                op.settle(Code.UNKNOWN if op.sent else Code.FAILED)

    @invariant()
    def agrees(self) -> None:
        self.settle_due()
        calls = [(to, call["id"]) for to, call in self.world.sent]
        assert len(calls) == len({identifier for _, identifier in calls}), "sent twice"
        assert set(calls) == {(op.peer, op.id) for op in self.ops if op.sent}, "wrong device"
        for device, by in enumerate(self.peers):
            uncertain = {op.id: "status" for op in self.ops if op.uncertain and op.owner == device}
            assert self.world.registry.unresolved(by) == uncertain
            for op in self.ops:
                expected = op.result or Code.PENDING
                if op.owner != device or op.probe:
                    expected = Code.INVALID
                assert self.world.retry(op.id, by=by).status is expected


TestDevices = Devices.TestCase
TestDevices.settings = settings.get_profile("mikrobi")
