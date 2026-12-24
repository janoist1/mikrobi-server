"""A new immutable input per turn. Scope and fence never enter provider messages.

The complete first message is the same for every turn of a server, so that a provider can cache
it: who the robot is, then the rules that hold for any persona. Append context as untrusted
data, then the server's note for this answer and the current utterance. Do not retain context between calls.
"""

from dataclasses import dataclass
from json import dumps

from mikrobi.identity.principals import Scope
from mikrobi.language import pack
from mikrobi.sessions.core.ports import Fence

PERSONA_BYTES = 3_072  # Of JSON. The owner's own text may replace the persona of the pack.


def json_bytes(text: str) -> int:
    """The size in the gateway's request, where quotes and line breaks are escaped.

    In a list of lines the two quotes stand for the escaped line break after each.
    """
    return len(dumps(text, ensure_ascii=False).encode())


@dataclass(frozen=True, slots=True, repr=False)
class Prompt:
    scope: Scope
    fence: Fence
    text: str
    context: str = ""
    persona: str = pack.prompt.PERSONA
    note: str = ""
    """The server's own words about this one answer."""
    tale: bool = False
    """The answer may be as long as a tale."""
    now: str = ""
    """The date and the time, today.py."""

    def messages(self) -> list[dict[str, str]]:
        messages = [{"role": "system", "content": f"{self.persona}\n\n{pack.prompt.RULES}"}]
        if self.context:
            messages.append({"role": "user", "content": pack.prompt.BACKGROUND + self.context})
        if note := " ".join(filter(None, (self.now, self.note))):
            messages.append({"role": "user", "content": pack.prompt.NOTE + note})
        messages.append({"role": "user", "content": self.text})
        return messages
