"""Frozen v1.0 hello binding and NEG-2 through NEG-6 selection."""

from collections.abc import Callable
from dataclasses import dataclass
from json import dumps

from mikrobi.adapters.v1.control import ControlError, identifier, parse_control, uint
from mikrobi.identity.admission import hello_board_matches
from mikrobi.identity.principals import DemoPrincipal, DevicePrincipal, Redacted, Scope
from mikrobi.sessions.core.ports import Frame

SCHEMA_DIGEST = "5da8255984d1b8958cba6cad7c2756659f00225efa37668fb795c3a41858f7f0"
VECTOR_DIGEST = "0dece249a408a9c69dda073cdedbc7f13d728fbb31d221aa88bdc3f816c6b983"
REQUIRED = frozenset({"half_duplex", "cancel", "playout"})
OPTIONAL = frozenset(
    {"silence", "tools", "vision", "bag", "schedule", "tuning", "expressions", "jobs", "resume"}
)
DURATIONS = frozenset({20, 60})


@dataclass(frozen=True, slots=True, repr=False)
class Server(Redacted):
    """Local implementation limits. No optional feature or untested duration by default."""

    caps: frozenset[str] = REQUIRED
    minor: int = 0
    durations: frozenset[int] = DURATIONS
    max_payload: int = 512

    def __post_init__(self) -> None:
        if (
            type(self.caps) is not frozenset
            or type(self.minor) is not int
            or not 0 <= self.minor <= 0xFFFFFFFF
            or type(self.max_payload) is not int
            or not 512 <= self.max_payload <= 1275
            or type(self.durations) is not frozenset
            or not DURATIONS <= self.durations <= {20, 40, 60}
            or any(type(ms) is not int for ms in self.durations)
        ):
            raise ValueError("invalid hello limits")


@dataclass(frozen=True, slots=True, repr=False)
class Resume(Redacted):
    sid: str
    turn: int
    jobs: tuple[tuple[str, int], ...]


type Lookup = Callable[[Scope, Resume], bool]


@dataclass(frozen=True, slots=True, repr=False)
class Selection(Redacted):
    """Per-socket limits. Only a committed acknowledgement makes them live."""

    sid: str
    minor: int
    up: int
    down: int
    max_payload: int
    caps: tuple[str, ...]
    resume_state: str
    utc_ms: int

    def wire(self) -> str:
        return dumps(
            dict(
                type="hello_ack",
                v=1,
                sid=self.sid,
                minor=self.minor,
                up=self.up,
                down=self.down,
                max_payload=self.max_payload,
                caps=self.caps,
                resume_state=self.resume_state,
                utc_ms=self.utc_ms,
            ),
            separators=(",", ":"),
        )


def _resume(value: object) -> Resume:
    if not isinstance(value, dict):
        raise ControlError()
    jobs = value.get("jobs")
    if not isinstance(jobs, list) or len(jobs) > 16:
        raise ControlError()
    revisions: dict[str, int] = {}
    for job in jobs:
        if not isinstance(job, dict):
            raise ControlError()
        name = identifier(job.get("id"))
        if name in revisions:
            raise ControlError()
        revisions[name] = uint(job.get("revision"))
    return Resume(identifier(value.get("sid")), uint(value.get("turn")), tuple(revisions.items()))


def _frame(value: object, server: Server) -> int:
    if not isinstance(value, list) or not 1 <= len(value) <= 3:
        raise ControlError()
    if any(type(ms) is not int or ms not in (20, 40, 60) for ms in value):
        raise ControlError()
    if len(set(value)) != len(value):
        raise ControlError()
    for ms in value:
        if ms in server.durations:
            return int(ms)
    raise ControlError("unsupported_profile")


def _caps(
    value: object, server: Server, principal: DevicePrincipal | DemoPrincipal
) -> tuple[str, ...]:
    if not isinstance(value, list):
        raise ControlError()
    offered = tuple(identifier(item) for item in value)
    if len(set(offered)) != len(offered):
        raise ControlError()
    # Mandatory voice controls are intrinsic to every admitted profile.
    authorized = REQUIRED
    if not isinstance(principal, DemoPrincipal):
        authorized |= OPTIONAL & principal.features
    shared = server.caps & authorized
    selected = tuple(name for name in offered if name in shared)
    if not REQUIRED.issubset(selected):
        raise ControlError("unsupported_profile")
    return selected


def _session_id(new_sid: Callable[[], str], offer: Resume | None) -> str:
    sid = new_sid()
    if offer and sid == offer.sid:
        sid = new_sid()
        if sid == offer.sid:
            raise ControlError("overload", 1013)
    return identifier(sid)


def negotiate(
    principal: DevicePrincipal | DemoPrincipal,
    frame: Frame,
    server: Server,
    new_sid: Callable[[], str],
    utc_ms: Callable[[], int],
    lookup: Lookup | None = None,
    *,
    raw_text: bool = False,
) -> Selection:
    """Pre: current admission, first message only. Bytes default to binary.

    Post: validate the entire offer before requesting an ID or a scoped lookup.
    No allocation of media, session resources or provider work.
    """
    if isinstance(frame, bytes) and not raw_text:
        raise ControlError()
    msg = parse_control(frame)
    if msg.get("type") != "hello" or type(msg.get("v")) is not int:
        raise ControlError()
    if msg["v"] != 1:
        raise ControlError("unsupported_profile")
    if not isinstance(msg.get("board"), str):
        raise ControlError()
    if not hello_board_matches(principal, msg):
        raise ControlError("policy", 1008)
    identifier(msg.get("build"))
    minor = min(uint(msg.get("minor")), server.minor)
    payload = msg.get("max_payload")
    if type(payload) is not int:
        raise ControlError()
    if not 512 <= payload <= 1275:
        raise ControlError("unsupported_profile")
    up, down = _frame(msg.get("up"), server), _frame(msg.get("down"), server)
    caps = _caps(msg.get("caps"), server, principal)
    offer = _resume(msg["resume"]) if "resume" in msg else None
    sid = _session_id(new_sid, offer)
    utc = uint(utc_ms(), 2**53 - 1)
    state = "fresh"
    if offer and "resume" in caps and not isinstance(principal, DemoPrincipal):
        state = "context" if lookup and lookup(principal.scope, offer) is True else "expired"
    return Selection(sid, minor, up, down, min(payload, server.max_payload), caps, state, utc)
