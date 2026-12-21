"""Contract of the process entry point, driven in process with real signals."""

import asyncio
import builtins
import json
import logging
import os
import runpy
import signal
import sys
import threading
from collections.abc import Callable
from pathlib import Path
from typing import Any

import pytest

from mikrobi.runtime import __main__ as entry
from mikrobi.runtime import diagnostics
from mikrobi.runtime.config import ConfigError, RuntimeConfig, load
from mikrobi.runtime.diagnostics import error_name, report
from mikrobi.runtime.service import EXIT_CLEAN, EXIT_CONFIG, EXIT_FAILED, Service

from .conftest import Events

SECRET = "synthetic-secret"


@pytest.fixture
def armed(monkeypatch: pytest.MonkeyPatch) -> list[tuple[float, bool]]:
    calls: list[tuple[float, bool]] = []

    def record(seconds: float, *, file: int, exit: bool) -> None:
        # Any other sink could be a full pipe, which would block the exit.
        assert os.fstat(file).st_rdev == os.stat("/dev/null").st_rdev
        calls.append((seconds, exit))

    monkeypatch.setattr(entry, "dump_traceback_later", record)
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
    events: Events, capfd: pytest.CaptureFixture[str], tmp_path: Path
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
    logging.getLogger(SECRET).warning("named at run time")
    captured = capfd.readouterr()
    assert captured.err == ""
    assert [json.loads(line) for line in captured.out.splitlines()] == [
        {"event": "library_log", "logger": "asyncio", "level": 40, "error": "ValueError"},
        {
            "event": "library_log",
            "logger": "aiohttp.server",
            "level": 30,
            "error": "none",
        },
        {"event": "library_log", "logger": "other", "level": 30, "error": "none"},
    ]


def raise_in_thread() -> None:
    def broken() -> None:
        raise ValueError(SECRET)

    thread = threading.Thread(target=broken)
    thread.start()
    thread.join()


def raise_in_finalizer() -> None:
    class Broken:
        def __del__(self) -> None:
            raise ValueError(SECRET)

    Broken()


def log_to_an_own_handler() -> None:
    logger = logging.getLogger("synthetic.isolated")
    logger.propagate = False
    handler = logging.StreamHandler()
    logger.addHandler(handler)
    logger.warning(SECRET)
    logger.removeHandler(handler)
    logger.warning(SECRET)  # Now through logging.lastResort.


def write_like_a_native_library() -> None:
    for descriptor in (1, 2):
        os.write(descriptor, SECRET.encode())


UNCAUGHT = {"event": "uncaught", "error": "ValueError"}


@pytest.mark.parametrize(
    ("leak", "expected"),
    [
        (raise_in_thread, [UNCAUGHT]),
        (raise_in_finalizer, [UNCAUGHT]),
        # As weakref.finalize does for a callback that fails at exit.
        (lambda: sys.excepthook(ValueError, ValueError(SECRET), None), [UNCAUGHT]),
        (log_to_an_own_handler, []),
        (write_like_a_native_library, []),
    ],
)
def test_only_reports_leave_the_process(
    leak: Callable[[], None],
    expected: list[dict[str, Any]],
    capfd: pytest.CaptureFixture[str],
    monkeypatch: pytest.MonkeyPatch,
    tmp_path: Path,
) -> None:
    """The image smoke repeats this with real processes, also during interpreter shutdown."""
    assert entry.main([str(tmp_path / "missing.json")]) == EXIT_CONFIG
    capfd.readouterr()
    # pytest gives Python its own streams. A real process has them on descriptors 1 and 2.
    with (
        open(2, "w", closefd=False) as stderr,
        monkeypatch.context() as patch,
    ):
        patch.setattr(sys, "stderr", stderr)
        leak()
    captured = capfd.readouterr()
    assert captured.err == ""
    assert [json.loads(line) for line in captured.out.splitlines()] == expected


@pytest.mark.parametrize(("closed", "reports"), [((1,), 0), ((2,), 1), ((1, 2), 0)])
def test_a_closed_standard_descriptor_changes_no_status(
    closed: tuple[int, ...], reports: int, events: Events, tmp_path: Path
) -> None:
    for descriptor in closed:
        os.close(descriptor)
    assert entry.main([str(tmp_path / "missing.json")]) == EXIT_CONFIG
    assert diagnostics._output > 2
    assert len(events()) == reports


def test_containment_keeps_one_descriptor() -> None:
    diagnostics.contain_output()
    before = os.dup(0)
    os.close(before)
    diagnostics.contain_output()
    after = os.dup(0)
    os.close(after)
    assert before == after


def test_only_approved_exception_classes_are_named(monkeypatch: pytest.MonkeyPatch) -> None:
    assert error_name(ConfigError) == "ConfigError"
    assert error_name(OSError) == "OSError"
    assert error_name(json.JSONDecodeError) == "other"
    named = type(SECRET, (ValueError,), {"__module__": "mikrobi.runtime.service"})
    monkeypatch.setattr(f"mikrobi.runtime.service.{SECRET}", named, raising=False)
    assert error_name(named) == "other"
    assert error_name(type("ConfigError", (ValueError,), {})) == "other"
    try:
        ConfigError.__name__ = SECRET
        assert error_name(ConfigError) == "ConfigError"
    finally:
        ConfigError.__name__ = "ConfigError"


def test_run_time_exception_names_are_redacted_on_every_path(
    monkeypatch: pytest.MonkeyPatch, events: Events
) -> None:
    named = type(SECRET, (Exception,), {})

    class Broken(Service):
        async def run(self) -> int:
            await self._contain(self._fail)
            logging.getLogger("asyncio").error("text", exc_info=named(SECRET))
            raise named

        async def _fail(self) -> None:
            raise named

    monkeypatch.setattr(entry, "Service", Broken)
    assert entry.main([]) == EXIT_FAILED
    assert [event["error"] for event in events()] == ["other", "other", "other"]


def test_exit_in_a_nested_task_fails_the_process_redacted(
    monkeypatch: pytest.MonkeyPatch, capfd: pytest.CaptureFixture[str]
) -> None:
    """Such work breaks its contract. The process must not look like a clean stop."""

    async def broken() -> None:
        raise SystemExit(SECRET)

    async def work() -> None:
        async with asyncio.TaskGroup() as group:
            group.create_task(broken())

    class WithWork(Service):
        async def run(self) -> int:
            running = asyncio.create_task(super().run())
            await asyncio.sleep(0)
            self.admit(work)
            return await running

    monkeypatch.setattr(entry, "Service", WithWork)
    assert entry.main([]) == EXIT_FAILED
    captured = capfd.readouterr()
    assert captured.err == ""
    assert SECRET not in captured.out
    assert json.loads(captured.out.splitlines()[-1]) == {"event": "failed", "error": "SystemExit"}


def test_closed_log_pipe_leaves_nothing_to_flush(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    """Python flushes sys.stdout at exit. The smoke test checks the real exit statuses."""
    saved = os.dup(1)
    reader, writer = os.pipe()
    os.close(reader)
    try:
        os.dup2(writer, 1)
        with open(1, "w", closefd=False) as stdout:
            monkeypatch.setattr(sys, "stdout", stdout)
            assert entry.main([str(tmp_path / "missing.json")]) == EXIT_CONFIG
            stdout.flush()
    finally:
        os.dup2(saved, 1)
        os.close(saved)
        os.close(writer)


def test_escaping_exit_is_redacted(monkeypatch: pytest.MonkeyPatch, events: Events) -> None:
    async def broken(*_args: object) -> int:
        raise SystemExit(SECRET)

    monkeypatch.setattr(entry, "serve", broken)
    assert entry.main([]) == EXIT_FAILED
    assert events() == [{"event": "failed", "error": "SystemExit"}]


def test_cold_start_imports_only_this_package(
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
    assert imported - sys.stdlib_module_names == {"mikrobi"}
