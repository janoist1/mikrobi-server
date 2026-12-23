"""The owner's own words for who the robot is, in the private folder of the server.

<data>/persona.txt    optional, UTF-8, a file of this user with mode 0600, no link

It replaces PERSONA of mikrobi.dialogue.prompt. The rules for speech and safety stay. It is read
once at the start, so a change needs a restart. A file that cannot be used stops the start with
the event persona_rejected and a fixed word, because the robot would be somebody else without it.
"""

from os import O_NOFOLLOW, O_NONBLOCK, O_RDONLY, fstat, geteuid
from os import open as os_open
from pathlib import Path
from stat import S_ISREG

from mikrobi.dialogue.prompt import PERSONA, PERSONA_BYTES
from mikrobi.dialogue.turn.history import json_bytes
from mikrobi.runtime.diagnostics import report

FILE = "persona.txt"


class PersonaError(Exception):
    """FILE, UNSAFE, TEXT or SIZE. It never quotes."""


def persona(data: Path | None) -> str:
    if data is None:
        return PERSONA
    try:
        return _read(data / FILE)
    except FileNotFoundError:
        return PERSONA
    except PersonaError as error:
        report("persona_rejected", error=str(error))
        raise


def _read(path: Path) -> str:
    try:
        descriptor = os_open(path, O_RDONLY | O_NOFOLLOW | O_NONBLOCK)
    except FileNotFoundError:
        raise
    except OSError:
        raise PersonaError("FILE") from None
    with open(descriptor, "rb") as file:
        info = fstat(descriptor)
        if not S_ISREG(info.st_mode) or info.st_uid != geteuid() or info.st_mode & 0o7777 != 0o600:
            raise PersonaError("UNSAFE")
        raw = file.read(PERSONA_BYTES + 1)
    if len(raw) > PERSONA_BYTES:
        raise PersonaError("SIZE")
    try:
        text = raw.decode("utf-8-sig").replace("\r\n", "\n").strip()
    except ValueError:
        raise PersonaError("TEXT") from None
    if not text or any(char < " " and char not in "\n\t" for char in text):
        raise PersonaError("TEXT")
    if json_bytes(text) > PERSONA_BYTES:  # A line break or a quote takes two.
        raise PersonaError("SIZE")
    return text
