"""Run the published admission vectors against the package, exactly as they are on disk."""

import json
from pathlib import Path
from typing import Any

import pytest

from mikrobi.identity.admission import (
    AccessControl,
    Admission,
    DemoListener,
    Denial,
    DeviceListener,
    Limits,
    Reason,
    hello_board_matches,
)
from mikrobi.identity.credentials import Credential, Digest
from mikrobi.identity.directory import Clocks, Device, Directory, Household
from mikrobi.identity.principals import (
    Board,
    DemoPrincipal,
    DevicePrincipal,
    RobotPrincipal,
    Scope,
    SimPrincipal,
)
from mikrobi.identity.quotas import Quota

VECTORS = Path(__file__).resolve().parents[2] / "contracts/v1/vectors"
HOST = "listener.test"  # The vectors leave the listener's own host out.
PRECONDITIONS = {"listener", "profiles", "origin", "now_ms", "credentials", "grants", "free_slots"}
CREDENTIAL = {"profile", "from_ms", "until_ms", "revoked", "bindings"}
REQUEST = {"method", "path", "headers", "challenge_passed"}
RULES = {
    Reason.ROUTE: "ADM-1",
    Reason.QUERY: "ADM-1",
    Reason.UPGRADE: "ADM-1",
    Reason.CREDENTIAL: "ADM-2",
    Reason.PROFILE: "ADM-3",
    Reason.ORIGIN: "ADM-4",
    Reason.CHALLENGE: "ADM-4",
    Reason.GRANT: "ADM-4",
    Reason.BINDING: "ADM-5",
    Reason.QUOTA: "ADM-5",
    Reason.CAPACITY: "ADM-5",
}


def load(theme: str) -> list[Any]:
    vectors = json.loads((VECTORS / f"{theme}.json").read_text())["vectors"]
    return [pytest.param(vector, id=vector["id"]) for vector in vectors]


class Replay:
    """One listener, set up from a vector's preconditions. Unknown members fail loudly."""

    def __init__(self, given: dict[str, Any]) -> None:
        assert given.keys() <= PRECONDITIONS, "teach this test the new precondition"
        slots, plenty = given.get("free_slots", 4), Quota(100, 1_000)
        self.now = 0
        clocks = Clocks(utc_ms=lambda: self.now, monotonic_ms=lambda: self.now)
        self.directory = Directory(clocks)
        self.access = AccessControl(self.directory, Limits(slots, slots, plenty, 10, 10_000))
        self.listener: DeviceListener | DemoListener
        if given["listener"] == "demo":
            self.listener = DemoListener(HOST, given["origin"])
            for name, grant in given["grants"].items():
                self._store_grant(name, grant)
        else:
            boards = frozenset(Board(profile) for profile in given["profiles"])
            self.listener = DeviceListener(HOST, boards)
            for token, credential in given["credentials"].items():
                self._enroll(token, credential, plenty)
        self.now = given["now_ms"]
        self.live: Admission | None = None

    def _store_grant(self, name: str, grant: dict[str, Any]) -> None:
        assert grant.keys() == {"used", "until_ms"} and not grant["used"]
        self.now = grant["until_ms"] - 10_000
        request = {"method": "POST", "path": "/mikrobi/v1/demo/session", "challenge_passed": True}
        assert isinstance(self.listener, DemoListener)
        request["headers"] = {"origin": self.listener.origin}
        assert self.send(request, name) == (204, "ADM-4")

    def _enroll(self, token: str, given: dict[str, Any], quota: Quota) -> None:
        """Each token belongs to a principal of its own, named after it."""
        assert given.keys() <= CREDENTIAL, "teach this test the new credential member"
        board = Board(given["profile"])
        self.directory.put_household(Household(token, frozenset(), quota))
        for number in range(given.get("bindings", 1)):
            self.directory.put_device(Device(f"{token}-{number}", token, token, board, quota))
        credential = Credential(Digest.of(token), 1, given["from_ms"], given["until_ms"])
        self.directory.enroll(token, board, credential)
        if given.get("revoked"):
            self.directory.revoke(token)

    def send(self, request: dict[str, Any], new_grant: str = "fresh") -> tuple[int, str]:
        assert request.keys() <= REQUEST, "teach this test the new request member"
        headers = [("host", HOST), *request["headers"].items()]
        method, path = request["method"], request["path"]
        got: Admission | Denial | None
        if "challenge_passed" in request:
            assert isinstance(self.listener, DemoListener)
            passed, grant = request["challenge_passed"], Digest.of(new_grant)
            got = self.access.open_demo_session(
                self.listener, method, path, headers, challenge_passed=passed, grant=grant
            )
        else:
            got = self.access.admit(self.listener, method, path, headers)
        if isinstance(got, Denial):
            assert bool(got.retry_after_s) == (got.status in (429, 503))
            return got.status, RULES[got.reason]
        if got is None:
            return 204, "ADM-4"
        assert self.access.commit(got)
        self.live = got
        return 101, "ADM-5"

    def revoke(self, token: str) -> dict[str, Any]:
        """The live admission is fenced. The session owner answers a fence with 1008."""
        assert self.live and self.access.is_current(self.live)
        principal = self.live.principal
        assert isinstance(principal, RobotPrincipal | SimPrincipal)
        self.directory.revoke(token)
        assert not self.access.is_current(self.live)
        assert not self.directory.holds(principal.scope), "a resume record would survive"
        return {"result": "close", "code": "policy", "close": 1008}


@pytest.mark.parametrize("vector", load("admission"))
def test_admission_vector(vector: dict[str, Any]) -> None:
    replay = Replay(vector["preconditions"])
    for request, expected in zip(vector["input"], vector["expected"], strict=True):
        if "revoke" in request:
            assert replay.revoke(request["revoke"]) == expected
            continue
        status, rule = replay.send(request)
        assert {"http": status} == expected
        assert rule in vector["rules"]


def test_hello_board_vectors() -> None:
    """NEG-6 decides about the board alone. The other hello rules belong to the adapter."""
    scope, checked = Scope("p", "d", "h", 1), 0
    principals: dict[str, DevicePrincipal | DemoPrincipal] = {
        "t25s": RobotPrincipal(scope, frozenset()),
        "sim": SimPrincipal(scope, frozenset()),
        "web": DemoPrincipal(),
    }
    for vector in (param.values[0] for param in load("hello")):
        if vector["direction"] != "D->S" or vector["preconditions"]["session"] != "negotiating":
            continue
        principal = principals[vector["preconditions"]["server"]["board"]]
        for step, expected in zip(vector["input"], vector["expected"], strict=True):
            hello = json.loads(step["text"]) if "text" in step else {}
            if hello.get("type") == "hello" and "board" in hello:
                refused = expected.get("code") == "policy"
                assert hello_board_matches(principal, hello) is not refused, vector["id"]
                checked += refused
    assert checked
