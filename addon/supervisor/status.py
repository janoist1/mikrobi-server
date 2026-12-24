"""The pages behind the Supervisor's ingress, and the health that its watchdog asks for.

    GET  /               the state of the server and its robots: numbers and fixed words
    GET  /conversations  what was said on one day          POST: the turns with some words
    GET  /memory         what Mikrobi remembers
    POST /change         correct one fact or note
    POST /delete         what would be gone, and once that is confirmed its deletion
    GET  /hearing        how a robot listens               POST: one new value, or all of the image
    GET  /livez          the event loop answers
    GET  /readyz         200 while robots may connect, else 503

It has its own port, which config.yaml does not publish. Other add-ons could still reach it, so
only the address of the Supervisor gets an answer and everybody else 403. The robot's port knows
none of these routes.

Any user of Home Assistant can open an ingress, not only an administrator. The Supervisor names the
user in USER and drops that header if a browser sends it. So what the family said is only for those
whom an administrator has named in the option `page_users`, and at first for nobody.

A POST needs the token of a page that this process has made for the same user. No text of the
family gets into an address or a log.
"""

import hmac
from asyncio import CancelledError, Future, ensure_future
from collections.abc import AsyncIterator, Awaitable, Callable, Mapping
from contextlib import asynccontextmanager
from dataclasses import dataclass, field
from secrets import token_bytes
from time import monotonic

from aiohttp import web

from addon.supervisor import family, hearing, texts
from addon.supervisor.family import Fields, Missing, View, clock, named
from addon.supervisor.page import HEADERS, Html, described, framed, joined, tag
from addon.supervisor.spend import EURO, Day
from addon.v1.listener import Listener
from mikrobi.memory.context.family import Rejected
from mikrobi.runtime.diagnostics import tally
from mikrobi.storage.store import Place, StorageError
from mikrobi.tools.registry.methods import STATUS
from tools.talk.folder import HOUSEHOLD

PORT = 8099  # Also in config.yaml.
SUPERVISOR = "172.30.32.2"  # Fixed by Home Assistant, the same in every installation.
EVERYWHERE = "0.0.0.0"
USER = "X-Remote-User-Id"
FORM = "application/x-www-form-urlencoded"
MAX_BYTES = 16_384
WHEN = "%Y-%m-%d %H:%M"
type Handler = Callable[[web.Request], Awaitable[web.StreamResponse]]
type Work = Callable[[View, Fields], Awaitable[Html | str]]
"""The content of a page, or a plain text with the page to go to."""


@dataclass(slots=True)
class State:
    day: Day | None = None
    """None with the doubles, which cost nothing."""
    listener: Listener | None = None
    """None while robots cannot connect."""
    readers: frozenset[str] = frozenset()
    """The users of Home Assistant who may see what was said."""
    settings: Mapping[str, str] = field(default_factory=dict)
    """What may be shown of them, by its name on the page."""
    household: str = HOUSEHOLD


def _euro(value: int) -> str:
    return f"{value / EURO:.2f} EUR".replace(".", texts.DECIMAL)


def rows(state: State) -> dict[str, str]:
    day = state.day
    found = {texts.SERVER: texts.RUNS if state.listener else texts.STARTS_OR_STOPS}
    if day is None:
        return found | {texts.MODE: texts.REHEARSAL}
    account = day.account
    if day.broken:
        talking = texts.NOT_SAVED
    elif day.resting:
        talking = texts.MODEL_RESTS
    else:
        talking = texts.USED_UP if day.over else texts.YES
    return found | {
        texts.MAY_TALK: talking,
        texts.SPENT.format(day=account.day): f"{_euro(account.spent)} / {_euro(day.limit)}",
        texts.TURNS: f"{account.turns} / {day.max_turns}",
    }


async def robot(listener: Listener, place: Place) -> dict[str, str]:
    """A connected robot is asked for its state, which takes two seconds at most."""
    known = listener.shared.presence.get(place)
    if known is None:
        return {texts.STATE: texts.NEVER_SEEN}
    connection = listener.connected(place)
    if connection is None:
        return {
            texts.STATE: texts.ASLEEP if known.asleep else texts.AWAY,
            texts.LAST_SEEN: clock(known.seen_ms, WHEN),
            texts.BUILD: known.build,
        }
    desk = connection.desk
    now = await desk.state() if desk is not None and desk.can(STATUS.name) else None
    battery = texts.UNKNOWN
    if now is not None and now.battery is not None:
        battery = f"{now.battery}%" + (texts.CHARGING if now.charging else "")
    return {
        texts.STATE: texts.CONNECTED,
        texts.BUILD: known.build,
        texts.VOLUME: texts.UNKNOWN if now is None else f"{now.level}%",
        texts.BATTERY: battery,
    }


def faults(now_ms: int) -> Html:
    found = {
        texts.FAULTS[event]: texts.FAULT_COUNT.format(
            count=count, when=clock(now_ms - int((monotonic() - at) * 1_000), WHEN)
        )
        for event, (count, at) in sorted(tally.items(), key=lambda row: -row[1][1])
        if event in texts.FAULTS
    }
    return described(found) if found else tag("p", texts.NO_FAULTS)


async def overview(state: State) -> Html:
    parts = [described(rows(state))]
    if (listener := state.listener) is not None:
        places = tuple(p for p in listener.shared.memories if p.household == state.household)
        for place, name in named(places).items():
            parts += [tag("h2", name), described(await robot(listener, place))]
        parts += [tag("h2", texts.FAULTS_TITLE), faults(listener.shared.utc_ms())]
    if state.settings:
        parts += [tag("h2", texts.SETTINGS), described(dict(state.settings))]
    return joined(*parts, tag("p", tag("a", texts.REFRESH, href=".")))


def answer(here: str, *content: str, status: int = 200) -> web.Response:
    text = framed(here, *content)
    return web.Response(text=text, content_type="text/html", headers=HEADERS, status=status)


@asynccontextmanager
async def showing(
    state: State, *, address: str = EVERYWHERE, port: int = PORT, peer: str = SUPERVISOR
) -> AsyncIterator[int]:
    secret = token_bytes(32)

    @web.middleware
    async def guard(request: web.Request, handler: Handler) -> web.StreamResponse:
        found = request.transport and request.transport.get_extra_info("peername")
        if not found or found[0] != peer:
            raise web.HTTPForbidden
        return await handler(request)

    def private(here: str, work: Work) -> Handler:
        async def handler(request: web.Request) -> web.Response:
            users = request.headers.getall(USER, [])
            user = users[0] if len(users) == 1 else ""
            if user not in state.readers:
                return answer(here, *_locked(user), status=403)
            token = hmac.digest(secret, user.encode(errors="replace"), "sha256").hex()
            fields: Fields = request.query
            if request.method == "POST":
                if request.content_type != FORM:
                    raise web.HTTPUnsupportedMediaType
                try:
                    form = await request.post()
                except (LookupError, ValueError):  # No such charset, or bytes that are not of it.
                    return answer(here, _notice(texts.BAD_FORM), status=400)
                fields = {name: value for name, value in form.items() if isinstance(value, str)}
                sent = fields.get("token", "").encode(errors="replace")
                site = request.headers.get("Sec-Fetch-Site", "same-origin")
                if site != "same-origin" or not hmac.compare_digest(sent, token.encode()):
                    return answer(here, _notice(texts.EXPIRED), status=403)
            # Only now, because the server may have begun to stop while the form came.
            listener = state.listener
            view = listener and family.view(listener, state.household, token)
            if not view:
                return answer(here, _notice(texts.NOT_READY), status=503)
            try:
                made = await work(view, fields)
                if isinstance(made, Html):
                    return answer(here, made)
                return web.Response(status=303, headers={**HEADERS, "Location": made})
            except Rejected as error:
                return answer(here, _notice(texts.REJECTED[error.reason]), status=400)
            except Missing:
                return answer(here, _notice(texts.MISSING), status=404)
            except StorageError:
                return answer(here, _notice(texts.STORAGE_FAILED), status=500)

        return handler

    async def first(request: web.Request) -> web.Response:
        return answer(".", await overview(state))

    async def live(request: web.Request) -> web.Response:
        return web.json_response({"live": True})

    async def ready(request: web.Request) -> web.Response:
        is_ready = state.listener is not None
        return web.json_response({"ready": is_ready}, status=200 if is_ready else 503)

    app = web.Application(middlewares=[guard], client_max_size=MAX_BYTES)
    app.add_routes([web.get("/", first), web.get("/livez", live), web.get("/readyz", ready)])
    app.router.add_get("/conversations", private("conversations", family.conversations))
    app.router.add_post("/conversations", private("conversations", latest(family.search)))
    app.router.add_get("/memory", private("memory", family.memory))
    app.router.add_post("/change", private("memory", family.change))
    app.router.add_post("/delete", private("conversations", family.delete))
    app.router.add_get("/hearing", private("hearing", hearing.shown))
    app.router.add_post("/hearing", private("hearing", hearing.change))
    runner = web.AppRunner(app, access_log=None, shutdown_timeout=1)
    await runner.setup()
    try:
        await web.TCPSite(runner, address, port).start()
        yield runner.addresses[0][1]
    finally:
        await runner.cleanup()


def latest(work: Work) -> Work:
    """Of one user only the newest runs. A browser that has gone on does not stop an old one."""
    running: dict[str, Future[Html | str]] = {}

    async def one(view: View, fields: Fields) -> Html | str:
        user = view.token
        if older := running.get(user):
            older.cancel()
        task = running[user] = ensure_future(work(view, fields))
        try:
            return await task
        except CancelledError:
            if running.get(user) is task:
                raise  # Not by a newer one. The page itself stops.
            return _notice(texts.NEWER_SEARCH)
        finally:
            if running.get(user) is task:
                del running[user]

    return one


def _notice(text: str) -> Html:
    return tag("p", text, class_="notice")


def _locked(user: str) -> list[Html]:
    told = [_notice(texts.LOCKED)]
    if user:
        told += [
            tag("p", texts.YOUR_ID),
            tag("p", tag("code", user[:64])),
        ]
    return told
