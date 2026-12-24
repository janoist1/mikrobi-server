"""The private folder of the real robot's trial server (PR-030).

    server.toml                  the file that the firmware was built with, see `load`
    ca.crt                       the authority that the robot trusts, its `anchor`
    server.crt  server.key       what this server shows, issued by it for `host`
    events-<time>.jsonl          written by home.py, one for each run
    home.toml  home-h1.token     only for devices in Home Assistant, see docs/ops/home-assistant.md
    memory/                      what was said with the live providers (addon/v1/memory.py)
    memory/persona.txt           optional, who the robot is (addon/v1/persona.py)
    memory-doubles/              the same of the fixed answers, so that they never mix

The entries of server.toml are those of tools/build/server.py in the firmware repository. That
build is what has to agree with this server, so an entry that it refuses is refused here too.
`bearer` is needed here, and a port below 1024 is refused: macOS keeps those for root.

An error names a file or an entry and never quotes a value. What the user reads is Hungarian.
"""

import re
import ssl
import subprocess
import tomllib
from contextlib import suppress
from dataclasses import dataclass
from ipaddress import IPv4Address, IPv4Network, ip_address
from os import geteuid
from pathlib import Path
from stat import S_ISDIR, S_ISREG
from typing import Any

from addon.v1 import homes
from addon.v1.persona import FILE as PERSONA
from mikrobi.identity.principals import Redacted
from mikrobi.storage.store import FILE

SETTINGS, ANCHOR, CERTIFICATE, KEY = "server.toml", "ca.crt", "server.crt", "server.key"
FILES = (SETTINGS, ANCHOR, CERTIFICATE, KEY)
EVENTS = "events-{}.jsonl"
MEMORY, REHEARSAL = "memory", "memory-doubles"
HOUSEHOLD = "h1"  # The one that home_server.py makes.
DEVICES = (homes.FILE, homes.TOKEN.format(HOUSEHOLD))
FIELDS = {
    **{"host": str, "address": str, "port": int},
    **{"time_source": str, "anchor": str, "bearer": str},
}
NAME = re.compile(r"(?=.{1,253}\Z)[A-Za-z0-9-]{1,63}(\.[A-Za-z0-9-]{1,63})*")
BEARER = re.compile(r"(?=.{1,512}\Z)[A-Za-z0-9._~+/-]+=*")
HOME_NETWORKS = tuple(map(IPv4Network, ("10.0.0.0/8", "172.16.0.0/12", "192.168.0.0/16")))
LOOPBACK = IPv4Network("127.0.0.0/8")


class FolderError(ValueError):
    """The reason in Hungarian, for the user."""


@dataclass(frozen=True, slots=True, repr=False)
class Home(Redacted):
    host: str
    address: str
    port: int
    bearer: str
    tls: ssl.SSLContext


def load(folder: Path, *, loopback: bool = False) -> Home:
    """Everything is checked before anything is used. `loopback` is for tests only."""
    folder = folder.resolve()
    _private(folder)
    entries = _entries(folder / SETTINGS, loopback)
    if (folder / entries["anchor"]).resolve() != folder / ANCHOR:
        raise FolderError(f"A {SETTINGS} „anchor” bejegyzésének a mellette lévő {ANCHOR} kell.")
    tls = _identity(folder, entries["host"])
    return Home(entries["host"], entries["address"], entries["port"], entries["bearer"], tls)


def _private(folder: Path) -> None:
    for path in (folder, *(folder / name for name in FILES)):
        what = "A privát mappa" if path == folder else f"A(z) {path.name}"
        try:
            found = path.lstat()
        except OSError:
            raise FolderError(f"{what} nincs meg.") from None
        if not (S_ISDIR if path == folder else S_ISREG)(found.st_mode):
            raise FolderError(f"{what} nem {'mappa' if path == folder else 'sima fájl'}.")
        if found.st_uid != geteuid():
            raise FolderError(f"{what} másik felhasználóé.")
        if found.st_mode & 0o077:
            mode = "700" if path == folder else "600"
            raise FolderError(f"{what} mások számára is elérhető. Ez kell neki: chmod {mode}")


def require_unpublished(folder: Path) -> None:
    """A work tree is fine only if git ignores each file, so also none that it tracks already."""
    from tests.integration.interop.firmware import environment  # Not in the add-on image.

    folder = folder.resolve()
    if not any((parent / ".git").exists() for parent in (folder, *folder.parents)):
        return
    stored = [f"{name}/{file}" for name in (MEMORY, REHEARSAL) for file in (FILE, PERSONA)]
    names = [*FILES, *DEVICES, EVENTS.format("0"), *stored]
    try:
        done = subprocess.run(
            ["git", "check-ignore", "--", *names],
            cwd=folder,
            env=environment(),
            capture_output=True,
            text=True,
        )
    except OSError:
        raise FolderError("Hiányzik ez a program: git.") from None
    if set(names) - set(done.stdout.splitlines()):
        raise FolderError(
            "A privát mappa egy git repóban van, és a git nem hagyja figyelmen kívül minden "
            "fájlját. Tedd a repón kívülre."
        )


def device_names(folder: Path) -> tuple[str, ...]:
    """What the robot may switch or read in Home Assistant with the live providers."""
    try:
        found = homes.load(folder.resolve(), frozenset({HOUSEHOLD}))
    except ValueError as error:
        raise FolderError(
            f"A {' vagy a '.join(DEVICES)} nem használható ({error}). "
            "A docs/ops/home-assistant.md írja le őket."
        ) from None
    names = [device.name for allowed in found.values() for device in allowed.known]
    return (*names, *("az időjárás" for allowed in found.values() if allowed.weather))


def _address(text: str) -> bool:
    with suppress(ValueError):
        ip_address(text)
        return "%" not in text
    return False


def _reachable(text: str, loopback: bool) -> bool:
    """One literal address of a home network."""
    with suppress(ValueError):
        return any(
            IPv4Address(text) in network
            for network in (*HOME_NETWORKS, *((LOOPBACK,) if loopback else ()))
        )
    return False


def _entries(path: Path, loopback: bool) -> dict[str, Any]:
    try:
        entries = tomllib.loads(path.read_text())
    except (OSError, ValueError):
        raise FolderError(f"A {SETTINGS} nem olvasható, vagy nem érvényes TOML.") from None
    if missing := FIELDS.keys() - entries.keys():
        raise FolderError(f"A {SETTINGS} fájlból hiányzik: {', '.join(sorted(missing))}")
    if entries.keys() - FIELDS.keys():
        raise FolderError(f"A {SETTINGS} fájlban ismeretlen bejegyzés is van.")
    wrong = [name for name, kind in FIELDS.items() if type(entries[name]) is not kind]
    if not wrong:
        host, source = entries["host"], entries["time_source"]
        checks = {
            "host": NAME.fullmatch(host) and not _address(host),
            "port": 1024 <= entries["port"] < 65_536,
            "time_source": NAME.fullmatch(source) or _address(source),
            "bearer": BEARER.fullmatch(entries["bearer"]),
        }
        wrong = [name for name, good in checks.items() if not good]
    if wrong:
        raise FolderError(f"A {SETTINGS} fájlban hibás: {', '.join(wrong)}")
    if not _reachable(entries["address"], loopback):
        raise FolderError(
            f"A {SETTINGS} „address” bejegyzése nem egy otthoni hálózat IPv4-címe. "
            "Nyilvános vagy minden hálózatra szóló címen ez a szerver nem indul el."
        )
    return entries


def _identity(folder: Path, host: str) -> ssl.SSLContext:
    """What the server shows, tried on a client that trusts only the anchor, as the robot does."""
    server = ssl.SSLContext(ssl.PROTOCOL_TLS_SERVER)
    server.minimum_version = ssl.TLSVersion.TLSv1_2
    try:
        # With a password given, an encrypted key fails and does not ask at the terminal.
        server.load_cert_chain(folder / CERTIFICATE, folder / KEY, password="")
    except (OSError, ValueError):
        raise FolderError(f"A {CERTIFICATE} és a {KEY} nem használható együtt.") from None
    client = ssl.SSLContext(ssl.PROTOCOL_TLS_CLIENT)
    try:
        anchor = (folder / ANCHOR).read_bytes()
        pem = b"-----BEGIN" in anchor
        client.load_verify_locations(cadata=anchor.decode("ascii") if pem else anchor)
    except (OSError, ValueError):
        raise FolderError(f"A {ANCHOR} nem olvasható tanúsítvány.") from None
    up, down = ssl.MemoryBIO(), ssl.MemoryBIO()
    ends = (
        client.wrap_bio(down, up, server_hostname=host),
        server.wrap_bio(up, down, server_side=True),
    )
    try:
        for _ in range(3):
            for end in ends:
                with suppress(ssl.SSLWantReadError):
                    end.do_handshake()
        for end in ends:
            end.do_handshake()
    except ssl.SSLError:
        raise FolderError(
            f"A robot nem fogadná el a {CERTIFICATE} tanúsítványt. A {ANCHOR} kiadójától kell "
            "lennie, a „host” névre, és ma is érvényesnek."
        ) from None
    return server
