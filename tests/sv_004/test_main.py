"""Contract of the process entry point, driven in process with real signals."""

import asyncio
import builtins
import json
import logging
import os
import runpy
import signal
import sys
from pathlib import Path
from typing import Any

import pytest

from mikrobi.runtime import __main__ as entry
from mikrobi.runtime.config import RuntimeConfig, load
from mikrobi.runtime.diagnostics import report
from mikrobi.runtime.service import EXIT_CLEAN, EXIT_CONFIG

from .conftest import Events

SECRET = "synthetic-secret"


@pytest.fixture
def armed(monkeypatch: pytest.MonkeyPatch) -> list[tuple[float, bool]]:
    calls: list[tuple[float, bool]] = []
    monkeypatch.setattr(
        entry, "dump_traceback_later", lambda seconds, *, exit: calls.append((seconds, exit))
    )
    return calls


def states(seen: list[dict[str, Any]]) -> list[str]:
    return [event["state"] for event in seen if event["event"] == "state"]


@pytest.mark.parametrize("signum", [signal.SIGTERM, signal.SIGINT])
def test_signal_stops_a_ready_process(
    signum: signal.Signals,
    monkeypatch: pytest.MonkeyPatch,
    armed: list[tuple[float, bool]],
    events: Events,
    tmp_path: Path,
) -> None:
    config = tmp_path / "config.json"
    config.write_text('{"drain_seconds": 3}')

    def stop_when_ready(event: str, **fields: str | int) -> None:
        report(event, **fields)
        if fields.get("state") == "ready":
            os.kill(os.getpid(), signum)

    monkeypatch.setattr("mikrobi.runtime.service.report", stop_when_ready)
    assert entry.main([str(config)]) == EXIT_CLEAN
    assert states(events()) == ["ready", "draining", "stopped"]
    assert armed == [(5, True)]


def test_signal_while_loading_config_is_kept(
    monkeypatch: pytest.MonkeyPatch, armed: list[tuple[float, bool]], events: Events, tmp_path: Path
) -> None:
    config = tmp_path / "config.json"
    config.write_text("{}")

    def interrupted(path: str) -> RuntimeConfig:
        os.kill(os.getpid(), signal.SIGTERM)
        return load(path)

    monkeypatch.setattr(entry, "load", interrupted)
    assert entry.main([str(config)]) == EXIT_CLEAN
    assert states(events()) == ["draining", "stopped"]
    assert armed == [(7, True)]


def test_rejected_config_exits_before_the_loop(events: Events, tmp_path: Path) -> None:
    config = tmp_path / "config.json"
    config.write_text(json.dumps({"token": SECRET}))
    assert entry.main([str(config)]) == EXIT_CONFIG
    assert entry.main([SECRET, SECRET]) == EXIT_CONFIG
    seen = events()
    assert [event["event"] for event in seen] == ["config_rejected", "config_rejected"]
    assert SECRET not in str(seen)


def test_library_logs_lose_their_text(
    events: Events, capsys: pytest.CaptureFixture[str], tmp_path: Path
) -> None:
    assert entry.main([str(tmp_path / "missing.json")]) == EXIT_CONFIG
    events()

    async def unhandled() -> None:
        def broken() -> None:
            raise ValueError(SECRET)

        asyncio.get_running_loop().call_soon(broken)
        await asyncio.sleep(0)

    asyncio.run(unhandled())
    logging.getLogger("aiohttp.server").warning("payload %s", SECRET)
    captured = capsys.readouterr()
    assert captured.err == ""
    assert [json.loads(line) for line in captured.out.splitlines()] == [
        {"event": "library_log", "logger": "asyncio", "level": "ERROR", "error": "ValueError"},
        {
            "event": "library_log",
            "logger": "aiohttp.server",
            "level": "WARNING",
            "error": "none",
        },
    ]


def test_closed_log_pipe_does_not_raise(monkeypatch: pytest.MonkeyPatch) -> None:
    def closed(*_args: object, **_kwargs: object) -> None:
        raise BrokenPipeError

    monkeypatch.setattr(builtins, "print", closed)
    report("state", state="ready")


def test_cold_start_imports_only_this_package_and_aiohttp(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    for name in [name for name in sys.modules if name.split(".")[0] == "mikrobi"]:
        monkeypatch.delitem(sys.modules, name)
    imported: set[str] = set()
    original = builtins.__import__

    def recording(name: str, globals: Any = None, *args: Any, **kwargs: Any) -> Any:
        importer = (globals or {}).get("__spec__")
        if importer is not None and importer.name.split(".")[0] == "mikrobi":
            imported.add(name.split(".")[0])
        return original(name, globals, *args, **kwargs)

    monkeypatch.setattr(builtins, "__import__", recording)
    monkeypatch.setattr(sys, "argv", ["mikrobi.runtime", str(tmp_path / "missing.json")])
    with pytest.raises(SystemExit) as stopped:
        runpy.run_module("mikrobi.runtime", run_name="__main__")
    assert stopped.value.code == EXIT_CONFIG
    assert imported - sys.stdlib_module_names == {"aiohttp", "mikrobi"}
