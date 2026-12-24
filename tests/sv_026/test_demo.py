"""The page for a look with invented data starts, and each of its pages opens."""

import re
import shutil
from pathlib import Path

import pytest
from aiohttp import ClientSession

from tests.sv_026 import demo
from tests.sv_026.ingress import Parent


@pytest.mark.asyncio
async def test_the_demo_opens(
    monkeypatch: pytest.MonkeyPatch, loopback_files: tuple[Path, Path]
) -> None:
    def certify(root: Path) -> None:  # Tests start no openssl.
        for source, name in zip(loopback_files, ("ca.crt", "server.key"), strict=True):
            shutil.copy(source, root / name)

    monkeypatch.setattr(demo, "certify", certify)
    async with demo.shown() as address, ClientSession() as client:
        parent = Parent(client, address)
        await parent.get()
        assert "kapcsolódva Változat alpha-7 Hangerő 40% Akkumulátor 82%" in parent.shown
        assert "alszik" in parent.shown and "Beszélgethet igen" in parent.shown
        await parent.get("conversations")
        assert "<script" not in parent.text and "Mi az a Hold?" in parent.shown
        assert len(re.findall(r"<option value=\"\d", parent.text)) == 6
        await parent.get("hearing")
        assert parent.text.count("<article>") == 3 and "Most: 300%" in parent.shown
        await parent.get("memory")
        assert parent.text.count("<article>") == 3 + 2 * 5 * 2
