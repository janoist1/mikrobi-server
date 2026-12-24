"""From the options and files of the add-on to what the server reads: the private folder.

    /data/options.json      written by the Supervisor, 0600 and of root
    /config/                the owner puts these files there, see docs/ops/supervisor.md
      server.toml  ca.crt  server.crt  server.key       as in tools/talk/folder.py
      persona.txt  home.toml                            optional
    /data/mikrobi/          0700, of USER, all that this server ever writes
      private/              made anew at each start from the above
      memory/               what was said, and persona.txt
      memory-doubles/       the same of the doubles
      spend.json            spend.py

The process starts as root, because only root can read the options. It reads, gives /data/mikrobi
to USER and becomes USER for good. Only then it writes, so root follows no link that the server
may have left there. The keys stay in memory.
"""

import json
import os
import re
from collections.abc import Mapping
from dataclasses import dataclass
from pathlib import Path
from shutil import rmtree
from stat import S_ISREG

from addon.supervisor import texts
from addon.v1 import homes
from addon.v1.persona import FILE as PERSONA
from mikrobi.identity.principals import Redacted
from tools.talk import live
from tools.talk.folder import FILES, HOUSEHOLD, MEMORY, REHEARSAL, Home, device_names, load

USER = 10_001
PORT = 8770  # Also in config.yaml. The robot's Host header has it, so both sides are the same.
FOLDER, PRIVATE = "mikrobi", "private"
OPTIONAL = (PERSONA, homes.FILE)
MAX_BYTES = 65_536
SETTINGS = {
    "speech_key": live.SPEECH[0],
    "speech_region": live.SPEECH[1],
    "gateway_url": live.GATEWAY[0],
    "gateway_model": live.GATEWAY[1],
    "gateway_key": live.GATEWAY[2],
}


class SetupError(Exception):
    """The reason, for the log. It names a file or an option and never quotes a value."""


@dataclass(frozen=True, slots=True, repr=False)
class Options(Redacted):
    live: live.Settings | None
    """None for the doubles."""
    limit_eur: float
    turns: int
    home_token: str
    readers: frozenset[str] = frozenset()
    """The users of Home Assistant who may see what the family said."""


@dataclass(frozen=True, slots=True, repr=False)
class Prepared(Redacted):
    options: Options
    home: Home
    root: Path
    private: Path
    data: Path


def _read(path: Path) -> bytes:
    """FileNotFoundError if there is none."""
    try:
        descriptor = os.open(path, os.O_RDONLY | os.O_NOFOLLOW | os.O_NONBLOCK)
    except FileNotFoundError:
        raise
    except OSError:
        raise SetupError(f"{path.name} cannot be read.") from None
    with open(descriptor, "rb") as file:
        if not S_ISREG(os.fstat(descriptor).st_mode):
            raise SetupError(f"{path.name} is not a regular file.")
        raw = file.read(MAX_BYTES + 1)
    if len(raw) > MAX_BYTES:
        raise SetupError(f"{path.name} is larger than {MAX_BYTES} bytes.")
    return raw


def options(raw: bytes) -> Options:
    """The Supervisor has checked the types by the schema of config.yaml."""
    try:
        found = json.loads(raw)
        kind, limit, turns = found["providers"], found["daily_limit_eur"], found["daily_turns"]
        token = found.get("home_token") or ""
        readers = str(found.get("page_users") or "").replace(",", " ").split()
        if not (
            kind in ("doubles", "live")
            and type(limit) in (int, float)
            and type(turns) is int
            and type(token) is str
        ):
            raise ValueError
    except (ValueError, KeyError, TypeError, AttributeError):
        raise SetupError("The options of the add-on are incomplete or wrong.") from None
    if not all(re.fullmatch(r"[\w-]{1,64}", reader, re.ASCII) for reader in readers):
        raise SetupError("The option page_users needs user IDs, separated by commas.")
    if kind == "doubles":
        return Options(None, limit, turns, token, frozenset(readers))
    source = {name: str(found.get(option) or "") for option, name in SETTINGS.items()}
    try:
        return Options(
            live.settings(source, container_http=True), limit, turns, token, frozenset(readers)
        )
    except live.SettingsError as error:
        named = {name: option for option, name in SETTINGS.items()}
        lines = [
            f"{what}: {', '.join(named[name] for name in names.split())}"
            for what, names in (
                ("Empty options", error.missing),
                ("At least one of these options is wrong", error.unusable),
            )
            if names
        ]
        raise SetupError("\n".join(lines)) from None


def shown(options: Options) -> dict[str, str]:
    """For the page. Of a secret it tells only whether there is one."""
    kept = {True: texts.GIVEN, False: texts.NOT_GIVEN}
    found = {texts.HOME_TOKEN: kept[bool(options.home_token)]}
    if options.live is not None:
        found = {
            texts.MODEL: options.live.gateway.model,
            texts.GATEWAY_KEY: kept[True],
            texts.SPEECH_KEY: kept[True],
        } | found
    return found | {texts.READERS: str(len(options.readers))}


def gather(config: Path) -> dict[str, bytes]:
    found = {}
    for name in (*FILES, *OPTIONAL):
        try:
            found[name] = _read(config / name)
        except FileNotFoundError:
            pass
    if missing := [name for name in FILES if name not in found]:
        raise SetupError(f"Missing in the add-on's configuration folder: {', '.join(missing)}")
    return found


def become_user(root: Path) -> None:
    """Post: not root, for good, and `root` with all in it belongs to this user."""
    root.mkdir(mode=0o700, exist_ok=True)
    if os.geteuid() != 0:
        return
    # A backup may come back as files of root.
    for folder, folders, files in os.walk(root):
        for name in (".", *folders, *files):
            os.chown(Path(folder, name), USER, USER, follow_symlinks=False)
    os.setgroups([])
    os.setgid(USER)
    os.setuid(USER)  # As root this also sets the saved ID, so there is no way back.


def _write(path: Path, data: bytes) -> None:
    path.unlink(missing_ok=True)
    descriptor = os.open(path, os.O_WRONLY | os.O_CREAT | os.O_EXCL | os.O_NOFOLLOW, 0o600)
    with open(descriptor, "wb") as file:
        file.write(data)


def settle(root: Path, files: Mapping[str, bytes], chosen: Options) -> tuple[Path, Path]:
    """The private folder and the one of the memory."""
    private, data = root / PRIVATE, root / (MEMORY if chosen.live else REHEARSAL)
    if private.exists():
        rmtree(private)
    private.mkdir(mode=0o700)
    data.mkdir(mode=0o700, exist_ok=True)
    for name, raw in files.items():
        _write((data if name == PERSONA else private) / name, raw)
    if PERSONA not in files:
        (data / PERSONA).unlink(missing_ok=True)
    if homes.FILE in files:
        _write(private / homes.TOKEN.format(HOUSEHOLD), chosen.home_token.encode())
    return private, data


def prepare(data: Path, config: Path, *, loopback: bool = False) -> Prepared:
    """SetupError or FolderError for what the owner has to change."""
    chosen, files, root = options(_read(data / "options.json")), gather(config), data / FOLDER
    if homes.FILE in files and not chosen.home_token:
        raise SetupError(f"{homes.FILE} also needs the option home_token.")
    become_user(root)
    private, memory = settle(root, files, chosen)
    home = load(private, loopback=loopback)
    if home.port != PORT and not loopback:
        raise SetupError(f"For this add-on the entry port in server.toml has to be {PORT}.")
    device_names(private)
    return Prepared(chosen, home, root, private, memory)
