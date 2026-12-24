"""Who gets which page: direct, forged, foreign and not named access, and the token of a POST."""

from pathlib import Path
from typing import Any

import pytest
from aiohttp import ClientSession

from addon.supervisor.status import FORM, MAX_BYTES, USER, State, showing
from tests.integration.v1.rig import Tls
from tests.sv_026.ingress import LOOPBACK, PARENT, Parent, ingress, living, visiting

pytestmark = pytest.mark.asyncio
SECRET = "Van egy titkos kunyhónk"
READS = ("conversations", "memory", "hearing")


async def test_nobody_but_the_supervisor_gets_any_page() -> None:
    """172.30.32.2 is not the address of this test, whatever it says about itself."""
    forged = {USER: PARENT, "X-Forwarded-For": "172.30.32.2", "X-Ingress-Path": "/"}
    state = State(readers=frozenset({PARENT}))
    async with (
        showing(state, address=LOOPBACK, port=0) as port,
        ClientSession(f"http://{LOOPBACK}:{port}", headers=forged) as client,
    ):
        for path in ("/", "/conversations", "/memory", "/hearing", "/livez", "/none"):
            for method in ("GET", "POST"):
                async with client.request(method, path) as reply:
                    assert reply.status == 403 and "Mikrobi" not in await reply.text()


async def test_only_a_named_user_sees_what_was_said(
    loopback_tls: Tls, monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    async with living(loopback_tls, monkeypatch, tmp_path / "data") as home:
        home.say("a", SECRET)
        assert SECRET in await home.parent.get("conversations")
        home.state.readers = frozenset({"somebody-else"})
        for path in READS:
            text = await home.parent.get(path)
            assert home.parent.status == 403 and SECRET not in text
            assert PARENT in text, "so that the owner can name this user"
            # The ingress drops what a browser says about the user.
            home.parent.headers = {USER: "somebody-else"}
            await home.parent.get(path)
            assert home.parent.status == 403
            home.parent.headers = {}
        assert "Szerver" in await home.parent.get(), "the state has no private text"


@pytest.mark.parametrize("users", [[], [""], [PARENT, PARENT]])
async def test_an_ingress_that_names_no_single_user_opens_nothing(users: list[str]) -> None:
    state = State(readers=frozenset({PARENT}))
    async with (
        showing(state, address=LOOPBACK, port=0, peer=LOOPBACK) as port,
        ClientSession() as client,
    ):
        headers = [(USER, user) for user in users]
        async with client.get(f"http://{LOOPBACK}:{port}/memory", headers=headers) as reply:
            assert reply.status == 403 and "page_users" not in await reply.text()


async def test_at_first_nobody_is_named() -> None:
    async with visiting(State()) as parent:
        await parent.get("memory")
        assert parent.status == 403


async def test_a_post_needs_the_token_of_the_same_user(
    loopback_tls: Tls, monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    async with living(loopback_tls, monkeypatch, tmp_path / "data") as home:
        home.say("a", SECRET)
        parent, other = home.parent, "f" * 32
        home.state.readers |= {other}
        await parent.get("conversations")
        good = parent.text
        assert SECRET in await parent.post("conversations", words="kunyhónk")

        async def refused(status: int = 403, **fields: str) -> None:
            await parent.post("conversations", words="kunyhónk", **fields)
            assert parent.status == status and SECRET not in parent.text

        await refused(token="")
        await refused(token="0" * 64)
        await refused(token="ő\udcff".encode("utf-8", "replace").decode())
        parent.text, parent.headers = good, {"Sec-Fetch-Site": "cross-site"}
        await refused()
        parent.text, parent.headers = good, {"Sec-Fetch-Site": "same-origin"}
        assert SECRET in await parent.post("conversations", words="kunyhónk")
        # The page that another user got does not help either.
        async with ClientSession() as client:
            port = int(home.parent.base.split(":")[2].split("/")[0])
            assert port
            async with showing(home.state, address=LOOPBACK, port=0, peer=LOOPBACK) as direct:
                async with ingress(direct, other) as base:
                    theirs = Parent(client, base)
                    await theirs.get("conversations")
                    stolen = theirs.text
                async with ingress(direct) as base:
                    ours = Parent(client, base, text=stolen)
                    await ours.post("conversations", words="kunyhónk")
                    assert ours.status == 403


async def test_a_post_that_is_no_small_form_is_refused() -> None:
    state = State(readers=frozenset({PARENT}))
    async with (
        showing(state, address=LOOPBACK, port=0, peer=LOOPBACK) as port,
        ClientSession(f"http://{LOOPBACK}:{port}", headers={USER: PARENT}) as client,
    ):
        sent: list[tuple[int, dict[str, Any]]] = [
            (415, {"json": {"token": "x"}}),
            (413, {"data": {"token": "x" * MAX_BYTES}}),
            (400, {"data": b"token=x", "headers": {"Content-Type": f"{FORM}; charset=none"}}),
            (400, {"data": b"token=\xff", "headers": {"Content-Type": FORM}}),
        ]
        for status, body in sent:
            async with client.post("/conversations", **body) as reply:
                assert reply.status == status
        async with client.put("/conversations") as reply:
            assert reply.status == 405


async def test_while_the_server_starts_or_stops() -> None:
    async with visiting(State(readers=frozenset({PARENT}))) as parent:
        assert "indul vagy leáll" in await parent.get()
        await parent.get("memory")
        assert parent.status == 503
