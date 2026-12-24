"""The owner's own words for who the robot is, in the private folder of the server.

<data>/persona.txt    optional, UTF-8, a file of this user with mode 0600, no link

It replaces the persona of the language pack. The rules for speech and safety stay. It is read
once at the start, so a change needs a restart. A file that cannot be used stops the start with
the event persona_rejected and a fixed word, because the robot would be somebody else without it.
"""

from pathlib import Path

from addon.v1.private import PrivateFileError, read_private
from mikrobi.dialogue.prompt import PERSONA_BYTES, json_bytes
from mikrobi.language import pack
from mikrobi.runtime.diagnostics import report

FILE = "persona.txt"


class PersonaError(Exception):
    """FILE, UNSAFE, TEXT or SIZE. It never quotes."""


def persona(data: Path | None) -> str:
    if data is None:
        return pack.prompt.PERSONA
    try:
        return _read(data / FILE)
    except FileNotFoundError:
        return pack.prompt.PERSONA
    except PersonaError as error:
        report("persona_rejected", error=str(error))
        raise


def _read(path: Path) -> str:
    try:
        raw = read_private(path, PERSONA_BYTES)
        text = raw.decode("utf-8-sig").replace("\r\n", "\n").strip()
    except PrivateFileError as error:
        raise PersonaError(str(error)) from None
    except UnicodeDecodeError:
        raise PersonaError("TEXT") from None
    if not text or any(char < " " and char not in "\n\t" for char in text):
        raise PersonaError("TEXT")
    if json_bytes(text) > PERSONA_BYTES:  # A line break or a quote takes two.
        raise PersonaError("SIZE")
    return text
