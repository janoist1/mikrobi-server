"""Who the robot is: the built-in persona, or the private one of the owner."""

import os
import re
from pathlib import Path
from typing import Any

import pytest

from addon.v1 import persona as module
from addon.v1.persona import FILE, PersonaError, persona
from mikrobi.adapters.v1.turn.wire import EMOTIONS
from mikrobi.dialogue.prompt import PERSONA_BYTES, Prompt
from mikrobi.identity.principals import Scope
from mikrobi.language.hu.prompt import PERSONA, RULES
from mikrobi.providers.tts.text import Segmenter
from mikrobi.sessions.core.ports import Fence
from tests.integration.v1.rig import Tls, lab
from tests.integration.v1.test_talk import scripted, turn

OWN = "Zizi vagy, egy kitalált robot.\nSzereted a hajókat."


def write(folder: Path, content: bytes, mode: int = 0o600) -> Path:
    folder.mkdir(mode=0o700, exist_ok=True)
    path = folder / FILE
    path.write_bytes(content)
    path.chmod(mode)
    return path


@pytest.fixture
def said(monkeypatch: pytest.MonkeyPatch) -> list[Any]:
    lines: list[Any] = []
    monkeypatch.setattr(module, "report", lambda event, **fields: lines.append((event, fields)))
    return lines


def test_without_a_file_the_robot_is_mikrobi(tmp_path: Path, said: list[Any]) -> None:
    assert persona(None) == persona(tmp_path) == persona(tmp_path / "missing") == PERSONA
    assert said == []


@pytest.mark.parametrize("before,after", [(b"", b""), (b"\xef\xbb\xbf\n", b"\n\n")])
def test_the_text_of_the_owner_replaces_it(tmp_path: Path, before: bytes, after: bytes) -> None:
    write(tmp_path, before + OWN.replace("\n", "\r\n").encode() + after)
    assert persona(tmp_path) == OWN


@pytest.mark.parametrize(
    "content,reason",
    [
        (b"a" * PERSONA_BYTES, "SIZE"),  # The two quotes of JSON are too much.
        (b"a\n" * (PERSONA_BYTES // 2 - 1), "SIZE"),
        (b"", "TEXT"),
        (b" \n", "TEXT"),
        (b"\xff", "TEXT"),
        (b"a\0b", "TEXT"),
    ],
)
def test_an_unusable_text_stops_the_start(
    tmp_path: Path, said: list[Any], content: bytes, reason: str
) -> None:
    write(tmp_path, content)
    with pytest.raises(PersonaError):
        persona(tmp_path)
    assert said == [("persona_rejected", {"error": reason})]


def test_the_longest_text_fits(tmp_path: Path) -> None:
    write(tmp_path, b"a" * (PERSONA_BYTES - 2))
    assert len(persona(tmp_path)) == PERSONA_BYTES - 2


@pytest.mark.parametrize("mode", [0o644, 0o640, 0o700])
def test_a_file_that_others_can_open_is_refused(tmp_path: Path, said: list[Any], mode: int) -> None:
    write(tmp_path, OWN.encode(), mode)
    with pytest.raises(PersonaError, match="UNSAFE"):
        persona(tmp_path)


def test_only_a_plain_file_is_read(tmp_path: Path, said: list[Any]) -> None:
    write(tmp_path, OWN.encode()).rename(tmp_path / "elsewhere")
    (tmp_path / FILE).symlink_to(tmp_path / "elsewhere")
    with pytest.raises(PersonaError, match="FILE"):
        persona(tmp_path)
    (tmp_path / FILE).unlink()
    os.mkfifo(tmp_path / FILE, 0o600)
    with pytest.raises(PersonaError, match="UNSAFE"):
        persona(tmp_path)


def test_the_first_message_is_the_same_for_every_turn() -> None:
    scope = Scope("p", "h", "d", 1)
    one = Prompt(scope, Fence(object(), 1), "Mi ez?").messages()
    two = Prompt(scope, Fence(object(), 2), "És az?", "Kérdés: Mi ez?").messages()
    assert one[0] == two[0] == {"role": "system", "content": f"{PERSONA}\n\n{RULES}"}
    assert two[1]["content"].startswith("Háttér: ") and "„Háttér:”" in RULES
    own = Prompt(scope, Fence(object(), 1), "Mi ez?", persona=OWN).messages()
    assert own[0]["content"] == f"{OWN}\n\n{RULES}", "the safety rules stay"


def test_the_persona_keeps_its_own_rules_for_speech() -> None:
    moods = re.search(r"közül: ([^.]+)\.", RULES)
    assert moods and set(moods[1].split()) <= set(EMOTIONS), "the eyes know every offered mood"
    text = f"{PERSONA}\n{RULES}".replace(moods[1], "")
    segmenter = Segmenter()
    segments = [*segmenter.feed(text), *segmenter.finish()]
    assert not any(segment.emoji for segment in segments)
    assert not set("*#`_") & set(text)


@pytest.mark.asyncio
async def test_the_whole_server_asks_with_the_text_of_the_owner(
    loopback_tls: Tls, monkeypatch: pytest.MonkeyPatch, tmp_path: Path, said: list[Any]
) -> None:
    prompts: list[Prompt] = []
    write(tmp_path / "data", OWN.encode())
    providers = scripted(prompts)
    async with lab(loopback_tls, monkeypatch, providers=providers, data=tmp_path / "data") as room:
        robot = room.robot()
        await room.connect(robot)
        await turn(room, robot)
    assert [prompt.persona for prompt in prompts] == [OWN]
    (tmp_path / "data" / FILE).chmod(0o644)
    with pytest.raises(PersonaError):
        async with lab(loopback_tls, monkeypatch, data=tmp_path / "data"):
            raise AssertionError
    assert said == [("persona_rejected", {"error": "UNSAFE"})]
