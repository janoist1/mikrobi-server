"""Check the built image from inside. Prints versions, counts and statuses only.

Run by build.sh. The child modes in WORK start a service with misbehaving work, which the
shipped entry point cannot do yet.
"""

import asyncio
import contextlib
import faulthandler
import json
import logging
import os
import platform
import re
import subprocess
import sys
import tempfile
import time
import tomllib
import urllib.error
import urllib.request
import warnings
import weakref
from collections.abc import Callable, Coroutine, Iterable
from hashlib import sha256
from importlib import import_module, metadata
from importlib.util import find_spec
from pathlib import Path
from typing import Any

HEALTH_PORT = 8099
HEALTH_CONFIG = {"health_port": HEALTH_PORT}
SECRET = "synthetic-secret"
ADMITTED = '"event": "admitted"'
STATE_LISTEN = "0A"
OPUS_NOTICE = Path("/usr/share/doc/libopus0/copyright")
NOTICES = Path("/app/notices")
APPROVALS = Path("/dependencies.toml")  # Mounted by build.sh.
STDLIB = Path(os.__file__).parent
ENTRY = [sys.executable, "-I", "-m", "mikrobi.runtime"]


def require(condition: bool, check: str) -> None:
    if not condition:
        raise SystemExit(f"FAIL {check}")


def stray_files(package: Path) -> list[Path]:
    """Everything in the package that is neither a source file nor its bytecode."""
    return [
        path
        for path in package.rglob("*")
        if not (path.is_dir() and not path.is_symlink())
        and path.suffix != ".py"
        and not (path.suffix == ".pyc" and path.parent.name == "__pycache__")
    ]


def check_notices(directory: Path, approvals: dict[str, Any]) -> int:
    """The directory holds exactly the recorded notices of bundled code, unchanged."""
    recorded = {
        Path(record["notice"]).name: record["sha256"]
        for entry in approvals.values()
        for record in entry.get("bundled", {}).values()
    }
    found = {path.name: sha256(path.read_bytes()).hexdigest() for path in directory.iterdir()}
    require(bool(recorded) and found == recorded, f"bundled notices {sorted(found)}")
    return len(found)


def check_wheel_notices(wheels: Iterable[metadata.Distribution], approvals: dict[str, Any]) -> int:
    """Every notice approved for a wheel on Linux is installed unchanged."""
    checked = 0
    for wheel in wheels:
        name = re.sub(r"[-_.]+", "-", wheel.name.lower())
        require(name in approvals, f"package without approval: {name}")
        folder = next(f.parent for f in wheel.files or [] if f.match("*.dist-info/METADATA"))
        notices = {
            key.removeprefix("linux:"): digests
            for key, digests in approvals[name]["notices"].items()
            if ":" not in key or key.startswith("linux:")
        }
        require(bool(notices), f"{name}: no notice for Linux")
        for notice, digests in notices.items():
            inside = notice.startswith(("LICENSE", "licenses/"))
            file = Path(str(wheel.locate_file(folder / notice if inside else notice)))
            require(
                file.is_file() and sha256(file.read_bytes()).hexdigest() in digests,
                f"{name}: missing or changed notice {notice}",
            )
            checked += 1
    return checked


def unowned_files(packages: Path) -> list[Path]:
    """Installed files that no distribution records, such as a package that lost its metadata."""
    owned = {
        Path(str(wheel.locate_file(file))).resolve()
        for wheel in metadata.distributions(path=[str(packages)])
        for file in wheel.files or []
    }
    # uv adds the two _virtualenv files to every environment that it creates.
    return [
        path
        for path in packages.resolve().rglob("*")
        if path.is_file()
        and path not in owned
        and path.suffix != ".pyc"
        and path.name not in {"_virtualenv.py", "_virtualenv.pth"}
    ]


def check_platform() -> dict[str, Any]:
    found = {
        "machine": platform.machine(),
        "python": platform.python_version(),
        "uid": os.getuid(),
    }
    require(found == {"machine": "aarch64", "python": "3.12.12", "uid": 10001}, f"platform {found}")
    return found


def check_packages() -> dict[str, Any]:
    names = {dist.metadata["Name"].lower() for dist in metadata.distributions()}
    approvals = tomllib.loads(APPROVALS.read_text())["packages"]
    wheels = [dist for dist in metadata.distributions() if dist.name != "mikrobi"]
    unowned = unowned_files(Path(import_module("numpy").__file__ or "").parents[1])
    require(not unowned, f"{len(unowned)} installed files belong to no package")
    wheel_notices = check_wheel_notices(wheels, approvals)
    require(OPUS_NOTICE.is_file(), "libopus notice")
    notices = check_notices(NOTICES, approvals)
    require(not names & {"pytest", "mypy", "ruff", "uv-build"}, "development packages present")
    stray = stray_files(Path(import_module("mikrobi").__file__ or "").parent)
    require(not stray, f"{len(stray)} files in the package are not Python")
    return {"packages": len(names), "wheel_notices": wheel_notices, "bundled_notices": notices}


def check_speech_sdk() -> str:
    """The SDK is approved for tests and our own server, but not for distribution in an image.

    SV-047 decides that. tests/sv_012/test_sdk.py has the import smoke, so absence is no pass here.
    """
    require(find_spec("azure") is None, "speech SDK is in the image")
    return "excluded"


def check_native() -> dict[str, Any]:
    numpy, onnxruntime = import_module("numpy"), import_module("onnxruntime")
    opus, info = import_module("opuslib_next"), import_module("opuslib_next.api.info")
    require("CPUExecutionProvider" in onnxruntime.get_available_providers(), "onnxruntime CPU")

    rate, frame = 24_000, 480  # 20 ms
    tone = (8000 * numpy.sin(2 * numpy.pi * 440 * numpy.arange(10 * frame) / rate)).astype("<i2")
    encoder, decoder = opus.Encoder(rate, 1, "audio"), opus.Decoder(rate, 1)
    packets = [encoder.encode(part.tobytes(), frame) for part in tone.reshape(10, frame)]
    pcm = b"".join(decoder.decode(packet, frame) for packet in packets)
    decoded = numpy.frombuffer(pcm, "<i2")
    level = float(numpy.std(decoded[5 * frame :]) / numpy.std(tone))
    require(decoded.size == tone.size and 0.8 < level < 1.2, f"opus round trip level {level:.2f}")
    return {
        "numpy": numpy.__version__,
        "onnxruntime": onnxruntime.__version__,
        "libopus": info.get_version_string().decode(),
        "opus_bytes": sum(map(len, packets)),
        "opus_samples": int(decoded.size),
    }


def check_telemetry() -> dict[str, Any]:
    """Importing onnxruntime creates a device ID and an upload queue unless the image forbids it.

    The second import removes the switch, to prove that the check can fail.
    """
    created = []
    for switch in ("image", "removed"):
        with tempfile.TemporaryDirectory(dir="/dev/shm") as home:
            env = {**os.environ, "HOME": home}
            if switch == "removed":
                del env["ORT_DISABLE_TELEMETRY"]
            command = [sys.executable, "-I", "-c", "import onnxruntime"]
            subprocess.run(command, env=env, stderr=subprocess.DEVNULL, timeout=30, check=True)
            created.append(sum(path.is_file() for path in Path(home).rglob("*")))
    require(created[0] == 0 and created[1] > 0, f"onnxruntime telemetry files {created}")
    return {"files": created[0], "files_without_switch": created[1]}


def check_cold_start() -> dict[str, Any]:
    """Every file loaded at startup belongs to the standard library or a locked package."""
    code = """if True:
        import json, sys, mikrobi.runtime.__main__
        files = {name: getattr(module, "__file__", None) for name, module in sys.modules.items()}
        print(json.dumps({name: file for name, file in files.items() if file}))
    """
    output = subprocess.check_output([sys.executable, "-I", "-c", code], timeout=30)
    packages = {
        name.partition(".")[0]
        for name, file in json.loads(output).items()
        if not Path(file).is_relative_to(STDLIB) or "site-packages" in file
    }
    # uv adds _virtualenv to every environment that it creates.
    unknown = packages - metadata.packages_distributions().keys() - {"_virtualenv"}
    require(not unknown and "mikrobi" in packages, f"unknown startup modules {sorted(unknown)}")
    return {"third_party_modules": len(packages), "unknown": 0}


def listeners() -> list[str]:
    """Local addresses, in the kernel's hex form, of listening TCP and all UDP sockets."""
    found = []
    for table in ("tcp", "tcp6", "udp", "udp6"):
        for line in Path("/proc/net", table).read_text().splitlines()[1:]:
            _, local, _, state = line.split()[:4]
            if table.startswith("udp") or state == STATE_LISTEN:
                found.append(local)
    return found


def written(config: dict[str, Any]) -> str:
    path = Path("/dev/shm/smoke-config.json")
    path.write_text(json.dumps(config))
    return str(path)


def start(command: list[str], marker: str = '"state": "ready"') -> subprocess.Popen[str]:
    """Return once the process has printed the marker."""
    process = subprocess.Popen(command, stdout=subprocess.PIPE, stderr=subprocess.STDOUT, text=True)
    assert process.stdout is not None
    for line in process.stdout:
        if marker in line:
            return process
    raise SystemExit(f"FAIL startup: exit {process.wait()}")


def stop(process: subprocess.Popen[Any]) -> tuple[int, float, str]:
    """Exit status, seconds since the signal and the remaining output, if it is captured."""
    began = time.monotonic()
    process.terminate()
    # communicate() would miss the lines that start() has already buffered.
    output = process.stdout.read() if process.stdout else ""
    status = process.wait(timeout=20)
    return status, round(time.monotonic() - began, 2), output


def probe(path: str) -> int:
    try:
        with urllib.request.urlopen(f"http://127.0.0.1:{HEALTH_PORT}{path}", timeout=5) as reply:
            return int(reply.status)
    except urllib.error.HTTPError as error:
        return error.code


def check_default_process() -> dict[str, Any]:
    process = start(ENTRY)
    open_sockets = listeners()
    status, seconds, _ = stop(process)
    require(open_sockets == [], f"default listeners {open_sockets}")
    require(status == 0, f"default process exit {status}")
    return {"listeners": 0, "exit": status, "stop_seconds": seconds}


def check_health_process() -> dict[str, Any]:
    process = start([*ENTRY, written(HEALTH_CONFIG)])
    open_sockets = listeners()
    replies = {path: probe(path) for path in ("/livez", "/readyz")}
    status, seconds, _ = stop(process)
    require(open_sockets == [f"0100007F:{HEALTH_PORT:04X}"], f"health listeners {open_sockets}")
    require(set(replies.values()) == {200}, f"health replies {replies}")
    require(status == 0, f"health process exit {status}")
    return {"loopback_listeners": 1, **replies, "exit": status, "stop_seconds": seconds}


def check_closed_log() -> dict[str, Any]:
    """The reader of stdout is gone. The exit status must not become Python's 120."""
    reader, writer = os.pipe()
    os.close(reader)
    running = subprocess.Popen([*ENTRY, written(HEALTH_CONFIG)], stdout=writer)
    deadline = time.monotonic() + 20
    while True:
        try:
            if probe("/readyz") == 200:
                break
        except urllib.error.URLError:
            require(time.monotonic() < deadline, "startup with a closed log")
        time.sleep(0.05)
    clean, _, _ = stop(running)
    rejected = subprocess.run([*ENTRY, "/nonexistent"], stdout=writer, timeout=20).returncode
    os.close(writer)
    require((clean, rejected) == (0, 2), f"closed log exits {clean} and {rejected}")
    return {"clean_exit": clean, "rejected_exit": rejected}


def check_full_log() -> dict[str, Any]:
    """Nobody drains stdout and stderr, and both are full when the signal arrives."""
    reader, writer = os.pipe()
    command = [*ENTRY, written({"drain_seconds": 0.5})]
    process = subprocess.Popen(command, stdout=writer, stderr=writer)
    require(b'"state": "ready"' in os.read(reader, 4096), "startup before the log is full")
    filler = os.open(f"/proc/self/fd/{writer}", os.O_WRONLY | os.O_NONBLOCK)
    try:
        for size in (4096, 1):
            with contextlib.suppress(BlockingIOError):
                while True:
                    os.write(filler, b" " * size)
        status, seconds, _ = stop(process)
    finally:
        process.kill()
    require(status == 1 and 2.4 < seconds < 4, f"full log: exit {status} after {seconds} s")
    return {"exit": status, "stop_seconds": seconds}


def check_hard_exit(mode: str) -> dict[str, Any]:
    status, seconds, _ = stop(start([sys.executable, "-I", __file__, mode], ADMITTED))
    require(status == 1 and 2.4 < seconds < 4, f"{mode} work: exit {status} after {seconds} s")
    return {"exit": status, "stop_seconds": seconds}


def check_nested_exit() -> dict[str, Any]:
    """Work broke its contract: a task that it created raised SystemExit. No signal is sent."""
    process = start([sys.executable, "-I", __file__, "nested_exit"], ADMITTED)
    output = process.stdout.read() if process.stdout else ""
    status = process.wait(timeout=20)
    require(status == 1 and '"event": "failed"' in output, f"nested exit: {status}")
    require(SECRET not in output, "exit text of a nested task was printed")
    return {"exit": status, "leaks": 0}


def check_contained_output() -> dict[str, Any]:
    """Text that bypasses every logging hook, also while the interpreter shuts down."""
    results = {}
    for mode, expected in (("leaks", 0), ("unhandled", 1)):
        child = subprocess.run(
            [sys.executable, "-I", __file__, mode],
            stdout=subprocess.PIPE,
            stderr=subprocess.STDOUT,
            text=True,
            timeout=20,
        )
        require(SECRET not in child.stdout, f"{mode}: text was printed")
        require('{"event": "uncaught", "error": "ValueError"}' in child.stdout, f"{mode}: record")
        require(child.returncode == expected, f"{mode}: exit {child.returncode}")
        results[mode] = child.returncode
    return results


def check_absent_descriptors() -> dict[str, Any]:
    """The parent started the process with a standard descriptor closed."""
    results = {}
    for closed in ("0", "1", "2"):
        shell = ["/bin/sh", "-c", f'exec "$@" {closed}>&-', "sh", *ENTRY, "/nonexistent"]
        child = subprocess.run(shell, capture_output=True, text=True, timeout=20)
        reported = '"event": "config_rejected"' in child.stdout
        require(child.returncode == 2 and not child.stderr, f"closed {closed}: {child.returncode}")
        require(reported == (closed != "1"), f"closed {closed}: report {reported}")
        results[f"closed_{closed}"] = child.returncode
    return results


def check_work_calls_exit() -> dict[str, Any]:
    status, _, output = stop(start([sys.executable, "-I", __file__, "calls_exit"], ADMITTED))
    require(status == 0 and '"error": "SystemExit"' in output, f"work calls exit: {status}")
    require(SECRET not in output, "exit text of failed work was printed")
    return {"exit": status, "leaks": 0}


async def stubborn() -> None:
    while True:
        with contextlib.suppress(asyncio.CancelledError):
            await asyncio.sleep(3600)


async def blocked() -> None:
    hold_the_loop()


def hold_the_loop() -> None:
    # Not one long sleep: a signal that lands just before it would wait for its end.
    while True:
        time.sleep(0.05)


async def calls_exit() -> None:
    raise SystemExit(SECRET)


async def nested_exit() -> None:
    async with asyncio.TaskGroup() as group:
        group.create_task(calls_exit())


WORK = {
    "stubborn": stubborn,
    "blocked": blocked,
    "calls_exit": calls_exit,
    "nested_exit": nested_exit,
}


def run_with(work: Callable[[], Coroutine[Any, Any, None]]) -> int:
    """The shipped entry point, with one unit of work admitted once it is ready."""
    entry: Any = import_module("mikrobi.runtime.__main__")

    class WithWork(entry.Service):  # type: ignore[misc]
        async def run(self) -> int:
            running = asyncio.create_task(super().run())
            await asyncio.sleep(0)
            self.admit(work)
            entry.report("admitted")
            return int(await running)

    entry.Service = WithWork
    return int(entry.main([written({"drain_seconds": 0.5})]))


class WarnsAtShutdown:
    def __del__(self) -> None:
        warnings.warn(SECRET, RuntimeWarning, stacklevel=1)


def fail() -> None:
    raise ValueError(SECRET)


def leaks() -> int:
    entry: Any = import_module("mikrobi.runtime.__main__")
    entry.main(["/nonexistent"])
    logger = logging.getLogger("synthetic.isolated")
    logger.propagate = False
    logger.addHandler(logging.StreamHandler())
    logger.warning(SECRET)
    for descriptor in (1, 2):
        os.write(descriptor, SECRET.encode())
    weakref.finalize(logger, fail)
    sys.modules["kept_until_shutdown"] = WarnsAtShutdown()  # type: ignore[assignment]
    return 0


def unhandled() -> int:
    """A failure before the entry point has its own handler."""
    entry: Any = import_module("mikrobi.runtime.__main__")
    entry.StopRelay = lambda *_: fail()
    return int(entry.main([]))


def main() -> None:
    faulthandler.dump_traceback_later(90, exit=True)
    results = {
        "platform": check_platform(),
        "packages": check_packages(),
        "native": check_native(),
        "telemetry": check_telemetry(),
        "speech_sdk": check_speech_sdk(),
        "cold_start": check_cold_start(),
        "default_process": check_default_process(),
        "health_process": check_health_process(),
        "closed_log": check_closed_log(),
        "full_log": check_full_log(),
        "contained_output": check_contained_output(),
        "absent_descriptors": check_absent_descriptors(),
        "work_calls_exit": check_work_calls_exit(),
        "nested_exit": check_nested_exit(),
        "stubborn_work": check_hard_exit("stubborn"),
        "blocked_loop": check_hard_exit("blocked"),
    }
    for name, result in results.items():
        print(f"{name}: {json.dumps(result)}")
    print("PASS smoke, speech SDK excluded")


if __name__ == "__main__":
    if len(sys.argv) == 2:
        mode = sys.argv[1]
        child = {"leaks": leaks, "unhandled": unhandled}.get(mode)
        sys.exit(child() if child else run_with(WORK[mode]))
    main()
