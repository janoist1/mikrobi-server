"""One robot connection: request, upgrade, hello, session, end.

The order is the one that SV-019 and SV-022 document. Everything from the last admission
check to the guard of the new owner happens in one loop step:

    native()  ->  upgrade(write 101)  ->  owners.claim()  ->  owner.guard()
    ->  hello  ->  hello_ack committed  ->  owner.bind()  ->  session.open()  ->  Adapter

Postconditions
    Before the 101 a refusal costs nothing and touches no live session.
    After it the socket ends with a close code of the protocol: the peer's fault with the
    code of ERR-1, a replaced or revoked admission with 1008, our own fault with 1011.
    When run() returns, every task, timer, slot and provider hook of the connection is gone.
"""

from asyncio import Task, TaskGroup
from base64 import b64decode, b64encode
from binascii import Error as InvalidBase64
from collections.abc import Callable, Mapping
from contextlib import suppress
from dataclasses import dataclass, field
from datetime import datetime
from hashlib import sha1
from json import dumps, loads
from secrets import token_hex
from zoneinfo import ZoneInfo

from aiohttp.web import BaseRequest, Response, StreamResponse

from addon.v1.clock import Since
from addon.v1.families import Families
from addon.v1.homes import Homes
from addon.v1.house import ZONE
from addon.v1.link import Link, RawText
from addon.v1.memory import Kept
from addon.v1.providers import Chosen
from addon.v1.reads import Desk, Reads
from addon.v1.talk import open_talk
from mikrobi.adapters.v1.control import ControlError, parse_control
from mikrobi.adapters.v1.hello.admission import Handshake, native
from mikrobi.adapters.v1.hello.negotiation import REQUIRED, Selection, Server
from mikrobi.adapters.v1.turn.adapter import Adapter, Observed
from mikrobi.dialogue.turn.plan import Modes
from mikrobi.identity.admission import SUBPROTOCOL, AccessControl, Denial, DeviceListener, Headers
from mikrobi.identity.principals import DevicePrincipal
from mikrobi.media.input.stream import InputStream
from mikrobi.memory.asked.asked import Asked
from mikrobi.memory.history.memory import Memory
from mikrobi.sessions.core.ports import Clock, Frame
from mikrobi.sessions.core.session import Session
from mikrobi.sessions.resume.ownership import Owner, Owners
from mikrobi.storage.store import Place
from mikrobi.tools.robot.control import commands

SERVER = Server(REQUIRED | {"silence", "tools", "expressions", "resume"})
WEBSOCKET_GUID = b"258EAFA5-E914-47DA-95CA-C5AB0DC85B11"  # RFC 6455, section 1.3

# Read here, so that no turn waits for the file of the zone.
HERE = ZoneInfo(ZONE)


@dataclass(slots=True)
class Presence:
    """What stays known of a robot that has gone."""

    build: str
    seen_ms: int
    asleep: bool = False
    """It said so with its goodbye."""


def _sleeps(last: Frame) -> bool:
    try:
        message = parse_control(last)
    except ControlError:
        return False
    return message.get("type") == "goodbye" and message.get("reason") in ("idle", "sleep")


@dataclass(frozen=True, slots=True, repr=False)
class Shared:
    """What all connections of one listener use."""

    clock: Clock
    utc_ms: Callable[[], int]
    listener: DeviceListener
    access: AccessControl
    owners: Owners
    reads: Reads
    chosen: Chosen
    memories: Mapping[Place, Memory]
    """Of every robot, or empty if nothing is stored."""
    asked: Mapping[str, Asked]
    """Of every household."""
    persona: str
    families: Families
    homes: Homes
    modes: dict[Place, Modes] = field(default_factory=dict)
    """Of each robot that has connected. One robot has one live session (SV-022)."""
    presence: dict[Place, Presence] = field(default_factory=dict)
    """Of each robot that has connected."""
    new_sid: Callable[[], str] = field(default=lambda: token_hex(16))


class Taken(StreamResponse):
    """Tells aiohttp that the socket was taken over and is finished."""

    async def prepare(self, request: BaseRequest) -> None:
        return None

    async def write_eof(self, data: bytes = b"") -> None:
        return None

    @property
    def keep_alive(self) -> bool:
        return False


def refuse(status: int, retry_after_s: int | None = None) -> Response:
    headers = {"Retry-After": str(retry_after_s)} if retry_after_s is not None else {}
    if status == 426:
        headers |= {"Upgrade": "websocket", "Sec-WebSocket-Version": "13"}
    response = Response(status=status, headers=headers)
    response.force_close()
    return response


def _headers(request: BaseRequest) -> Headers:
    """Repeated fields stay repeated, and undecodable bytes stay unequal to anything."""
    return [
        (name.decode("latin-1"), value.decode(errors="surrogateescape"))
        for name, value in request.raw_headers
    ]


def _switch(request: BaseRequest) -> bytes | None:
    """The finished 101, or None if the request is no RFC 6455 handshake."""
    versions = request.headers.getall("Sec-WebSocket-Version", [])
    keys = request.headers.getall("Sec-WebSocket-Key", [])
    tokens = [
        t.strip().lower() for t in ",".join(request.headers.getall("Connection", [])).split(",")
    ]
    if versions != ["13"] or len(keys) != 1 or "upgrade" not in tokens or request.body_exists:
        return None
    try:
        if len(b64decode(keys[0], validate=True)) != 16:
            return None
    except (InvalidBase64, ValueError):
        return None
    accept = b64encode(sha1(keys[0].encode() + WEBSOCKET_GUID, usedforsecurity=False).digest())
    return (
        b"HTTP/1.1 101 Switching Protocols\r\nUpgrade: websocket\r\nConnection: Upgrade\r\n"
        b"Sec-WebSocket-Accept: " + accept + b"\r\n"
        b"Sec-WebSocket-Protocol: " + SUBPROTOCOL.encode() + b"\r\n\r\n"
    )


class Connection:
    """Made for one request. run() is its whole life."""

    def __init__(self, shared: Shared, request: BaseRequest) -> None:
        self._shared = shared
        self._request = request
        self._clock = Since(shared.clock)
        self.link = Link(request, self._clock)
        self.link.violated = self._violated
        self._abort = self.link.abort
        self._sid: str | None = None
        self._build = ""
        self.place: Place | None = None
        self.forget: Callable[[], None] = lambda: None
        """Drop the text of the conversation. What the store still has comes back."""
        self.session: Session | None = None
        self.adapter: Adapter | None = None
        self.desk: Desk | None = None

    async def run(self) -> StreamResponse:
        shared, request = self._shared, self._request
        async with native(
            shared.access,
            shared.listener,
            request.method,
            request.raw_path,
            _headers(request),
            secure=request.transport is not None
            and request.transport.get_extra_info("ssl_object") is not None,
            clock=self._clock,
            server=SERVER,
            new_sid=shared.new_sid,
            utc_ms=shared.utc_ms,
            finish=self._finish,
            lookup=shared.owners.lookup,
        ) as peer:
            if isinstance(peer, Denial):
                return refuse(peer.status, peer.retry_after_s)
            response = _switch(request)
            if response is None:
                return refuse(400)
            denial = self._upgrade(peer, response)
            if denial is not None:
                return refuse(denial.status, denial.retry_after_s)
            owner = self._claim(peer)
            if owner is not None:
                with owner:
                    # Transport loss is a normal end. Everything else is ours to report.
                    with suppress(EOFError, ConnectionError):
                        try:
                            await self._converse(peer, owner, Observed(owner.guard(self.link)))
                        except Exception:
                            # Before the exits around this one, which would call it normal.
                            self._abort(1011)
                            raise
        return Taken()

    def _upgrade(self, peer: Handshake, response: bytes) -> Denial | None:
        try:
            return peer.upgrade(lambda: self.link.start(response))
        except BaseException:
            # The older admission may already be void, and only check() ends its owner.
            self.link.abort(1011)
            self._shared.owners.check()
            raise

    def _claim(self, peer: Handshake) -> Owner | None:
        owner = None
        try:
            owner = self._shared.owners.claim(peer)
        finally:
            if owner is None:
                self.link.abort(1008)
        return owner

    async def _converse(self, peer: Handshake, owner: Owner, socket: Observed) -> None:
        self._abort = socket.abort
        hello = await socket.receive()
        if peer.receive(hello, raw_text=isinstance(hello, RawText)) is None:
            return
        self._build = str(loads(hello)["build"])
        failure: Exception | None = None
        async with TaskGroup() as jobs:
            alive: Task[None] | None = None
            try:
                profile = await self._acknowledge(peer, socket, jobs)
                if profile is not None:
                    owner.bind(peer.session)
                    alive = jobs.create_task(self.link.keepalive(lambda: self._abort(1011)))
                    await self._talk(peer, owner, socket, profile, jobs)
            except Exception as error:
                failure = error
            finally:
                if alive is not None:
                    alive.cancel()
        if failure is not None:
            raise failure

    async def _acknowledge(
        self, peer: Handshake, socket: Observed, jobs: TaskGroup
    ) -> Selection | None:
        """Return at the commitment. The drain goes on beside the session (hello interface 4).

        A lost line ends send_ack(), and with it this.
        """
        socket.taken = lambda _: self.link.wake()
        jobs.create_task(peer.send_ack(socket))
        while peer.check():
            if (profile := peer.opened) is not None:
                return profile
            if self.link.waiting:
                early = await socket.receive()
                peer.receive(early, raw_text=isinstance(early, RawText))
            else:
                await self.link.changed()
        return None

    async def _talk(
        self,
        peer: Handshake,
        owner: Owner,
        socket: Observed,
        profile: Selection,
        jobs: TaskGroup,
    ) -> None:
        shared, session = self._shared, peer.session
        caps = frozenset(profile.caps)
        principal = peer.admission.principal
        assert isinstance(principal, DevicePrincipal)
        scope, place = principal.scope, Place.of(principal.scope)
        self.place, memory = place, shared.memories.get(place)
        recall, own = (memory.recent, memory.own) if memory else (tuple, tuple)
        modes = shared.modes.setdefault(place, Modes(shared.asked[scope.household]))
        family, spoken = shared.families.of(scope.household), shared.families.spoken
        hand = shared.homes.hand(scope, profile.sid)

        def now() -> datetime:
            return datetime.fromtimestamp(shared.utc_ms() / 1_000, HERE)

        talk = open_talk(
            session,
            self._clock,
            jobs,
            scope,
            shared.chosen,
            owner,
            recall,
            shared.persona,
            modes,
            family,
            hand,
            own,
            robot=commands(lambda: self.desk),
            now=now,
            look=shared.homes.look(scope, now),
        )
        self.forget = talk.forget
        records = Kept(owner, memory, profile.sid, spoken) if memory else owner
        async with session.open():
            self.desk = shared.reads.open(session, peer.admission, profile.sid, caps)
            self._sid, self.session = profile.sid, session
            shared.presence[place] = presence = Presence(self._build, shared.utc_ms())
            frame: Frame = b""
            try:
                self.adapter = adapter = Adapter(
                    socket,
                    session,
                    self._clock,
                    profile,
                    jobs,
                    records,
                    talk,
                    self.desk.receive,
                    self._finish,
                    self._new_input,
                )
                # As Adapter.run, which cannot tell undecoded text from media.
                while session.check():
                    frame = await session.receive()
                    await adapter.receive(frame, raw_text=isinstance(frame, RawText))
            except EOFError:
                pass
            except Exception:
                session.close(1011)
                raise
            finally:
                shared.reads.close(self.desk)
                presence.seen_ms, presence.asleep = shared.utc_ms(), _sleeps(frame)

    def _new_input(self, frame_ms: int, max_payload: int) -> InputStream:
        return InputStream(frame_ms, max_payload, vad_factory=self._shared.chosen.providers.vad)

    @property
    def talking(self) -> bool:
        """A turn is running, from its first voice to the end of what the device plays."""
        return self.session is not None and self.session._active

    # Ends

    def _finish(self, message: str, code: int) -> None:
        self.link.last(message)
        self._abort(code)

    def _violated(self, error: ControlError) -> None:
        self._finish(self._control("error", code=error.code, fatal=True), error.close)

    def _control(self, kind: str, **fields: object) -> str:
        sid = {} if self._sid is None else {"sid": self._sid}
        return dumps({"type": kind, "v": 1, **sid, **fields}, separators=(",", ":"))

    async def goodbye(self) -> None:
        """SES-2. Before the acknowledgement there is no session to say goodbye in."""
        session = self.session
        if session is not None:
            await session.send_control(
                session.socket_fence, self._control("goodbye", reason="shutdown")
            )
            session.close()
        self._abort(1000)
