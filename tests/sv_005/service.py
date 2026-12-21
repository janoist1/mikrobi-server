"""A small service with synthetic identities and two clocks, for the explicit tests."""

from mikrobi.identity.admission import (
    AccessControl,
    Admission,
    DemoListener,
    Denial,
    DeviceListener,
    Limits,
)
from mikrobi.identity.credentials import Credential, Digest
from mikrobi.identity.directory import Clocks, Device, Directory, Household
from mikrobi.identity.principals import Board
from mikrobi.identity.quotas import Quota

HOST, ORIGIN = "robot.test", "https://demo.test"
SECRET = "synthetic-secret-token"
LISTENER = DeviceListener(HOST, frozenset(Board))
DEMO = DemoListener(HOST, ORIGIN)
UPGRADE = [("host", HOST), ("upgrade", "websocket"), ("sec-websocket-protocol", "mikrobi.v1")]
FOREVER = 10**9


class Service:
    """`robots` principals named robot-0 and so on, all in one household, plus a sim in another."""

    def __init__(self, robots: int = 1, slots: int = 8, device: int = 9, household: int = 9):
        self.now, self.utc = 1_000, 500_000
        clocks = Clocks(utc_ms=lambda: self.utc, monotonic_ms=lambda: self.now)
        self.directory = Directory(clocks)
        limits = Limits(slots, 2, Quota(4, 60_000), 8, 5_000)
        self.access = AccessControl(self.directory, limits)
        self.device_quota, self.home = Quota(device, 60_000), Quota(household, 60_000)
        self.directory.put_household(Household("north", frozenset({"north-tools"}), self.home))
        self.directory.put_household(Household("south", frozenset({"south-tools"}), self.home))
        for index in range(robots):
            self.enroll(f"robot-{index}", "north", Board.T25S)
        self.enroll("sim", "south", Board.SIM)

    def enroll(self, name: str, household: str, board: Board) -> None:
        self.directory.put_device(Device(name, household, name, board, self.device_quota))
        credential = Credential(Digest.of(f"{SECRET}-{name}"), 1, 0, FOREVER)
        self.directory.enroll(name, board, credential)

    def connect(self, name: str = "robot-0", *extra: tuple[str, str]) -> Admission | Denial:
        headers = [*UPGRADE, ("authorization", f"Bearer {SECRET}-{name}"), *extra]
        return self.access.admit(LISTENER, "GET", "/mikrobi/v1/", headers)

    def admitted(self, name: str = "robot-0") -> Admission:
        got = self.connect(name)
        assert isinstance(got, Admission) and self.access.commit(got)
        return got

    def rotate(self, secret: str, generation: int, overlap: int) -> None:
        """The new credential starts now."""
        credential = Credential(Digest.of(secret), generation, self.utc, FOREVER)
        self.directory.rotate("robot-0", credential, self.utc + overlap)

    def bearer(self, secret: str) -> int:
        headers = [*UPGRADE, ("authorization", f"Bearer {secret}")]
        got = self.access.admit(LISTENER, "GET", "/mikrobi/v1/", headers)
        return got.status if isinstance(got, Denial) else 101

    def grant(self, secret: str, listener: DemoListener = DEMO) -> Denial | None:
        return self.access.open_demo_session(
            listener,
            "POST",
            "/mikrobi/v1/demo/session",
            [("host", listener.authority), ("origin", listener.origin)],
            challenge_passed=True,
            grant=Digest.of(secret),
        )

    def visit(self, *headers: tuple[str, str]) -> Admission | Denial:
        return self.access.admit(DEMO, "GET", "/mikrobi/v1/demo/", [*UPGRADE, *headers])
