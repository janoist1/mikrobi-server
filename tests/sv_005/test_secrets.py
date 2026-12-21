"""Credential comparison, redaction and serialization."""

import logging
import pickle
from dataclasses import asdict
from hmac import compare_digest

import pytest

from mikrobi.identity import credentials
from mikrobi.identity.admission import (
    Denial,
    Reason,
)
from mikrobi.identity.credentials import Credential, Digest
from mikrobi.identity.directory import Device, Household
from mikrobi.identity.principals import Board, RobotPrincipal, Scope
from tests.sv_005.service import DEMO, FOREVER, HOST, LISTENER, ORIGIN, SECRET, Service


def test_all_credential_failures_look_alike() -> None:
    service = Service(robots=3)
    unknown = service.connect("nobody")
    service.directory.revoke("robot-1")
    fresh = Credential(Digest.of("n"), 2, 0, FOREVER)
    service.directory.rotate("robot-2", fresh, overlap_until_ms=service.utc)
    assert unknown == service.connect("robot-1") == service.connect("robot-2")
    assert unknown == Denial(Reason.CREDENTIAL)


def test_every_digest_is_compared_in_constant_time(monkeypatch: pytest.MonkeyPatch) -> None:
    """No early exit: the first, the last and an unknown credential cost the same comparisons."""
    service, compared = Service(robots=3), 0
    second = Credential(Digest.of("second"), 2, 0, FOREVER)
    service.directory.rotate("robot-0", second, FOREVER)

    def spy(left: bytes, right: bytes) -> bool:
        nonlocal compared
        assert len(left) == len(right) == 32
        compared += 1
        return compare_digest(left, right)

    monkeypatch.setattr(credentials, "compare_digest", spy)
    for name in ("robot-0", "sim", "nobody"):
        compared = 0
        service.connect(name)
        assert compared == 5
    for name in ("g1", "g2", "g3"):
        service.grant(name)
    for name, stored in (("g1", 3), ("g3", 2), ("none", 1)):
        compared = 0
        service.visit(("origin", ORIGIN), ("cookie", f"mikrobi_demo={name}"))
        assert compared == stored


def test_no_text_form_shows_a_secret_an_identity_or_a_policy(
    caplog: pytest.LogCaptureFixture,
) -> None:
    service = Service()
    digest = Digest.of(f"{SECRET}-robot-0")
    session, other = service.admitted(), service.admitted("sim")
    identity = service.directory.authenticate(digest)
    assert identity and isinstance(session.principal, RobotPrincipal)
    household = Household("north", frozenset({"north-tools"}), service.home)
    device = Device("robot-0", "north", "robot-0", Board.T25S, service.device_quota)
    shown: list[object] = [digest, Credential(digest, 1, 0, FOREVER), session, other, identity]
    shown += [session.principal, other.principal, session.principal.scope, household, device]
    shown += [service.access, service.directory, LISTENER, DEMO, service.connect("wrong")]
    shown += [*vars(service.directory).values(), *vars(service.access).values()]
    texts = []
    for value in shown:
        if isinstance(value, dict):
            value = list(value.values())  # The keys are plain identifiers, no record.
        texts += [repr(value), str(value), f"{value}", format([value])]
        logging.getLogger("synthetic").warning("%s %r", value, value)
    with pytest.raises(ValueError) as error:
        service.directory.rotate("robot-0", Credential(digest, 2, 0, FOREVER), 0)
    texts += [caplog.text, str(error.value), repr(error.value)]
    raw = digest._value
    private = [SECRET, raw.hex(), repr(raw), "robot-0", "sim", "north", "south", "tools"]
    private += [HOST, ORIGIN]
    for text in texts:
        assert not [name for name in private if name in text]
    assert any("redacted" in text for text in texts)


def test_a_digest_refuses_serialization_but_asdict_still_carries_it() -> None:
    """Redaction covers text. A dictionary export is no sanitized copy."""
    digest = Digest.of(SECRET)
    credential = Credential(digest, 1, 0, FOREVER)
    exported = asdict(credential)
    assert exported["digest"] is digest
    assert "redacted" in repr(exported) and digest._value.hex() not in repr(exported)
    for value in (digest, credential, exported):
        for protocol in range(pickle.HIGHEST_PROTOCOL + 1):
            with pytest.raises(TypeError):
                pickle.dumps(value, protocol)


def test_scope_can_be_stored_and_compared() -> None:
    """What a resume record needs: a plain value without any secret."""
    scope = Scope("p", "d", "h", 3)
    assert pickle.loads(pickle.dumps(scope)) == scope != Scope("p", "d", "h", 4)
    assert len({scope, Scope("p", "d", "h", 3)}) == 1
