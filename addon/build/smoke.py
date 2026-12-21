"""Check the built image from inside. Prints versions, counts and statuses only.

Run by build.sh. The child modes "stubborn" and "blocked" start a service whose work never
ends, which the shipped entry point cannot do yet.
"""

import asyncio
import faulthandler
import json
import os
import platform
import subprocess
import sys
import tempfile
import time
import urllib.error
import urllib.request
from importlib import import_module, metadata
from importlib.util import find_spec
from pathlib import Path
from typing import Any

HEALTH_PORT = 8099
STATE_LISTEN = "0A"
OPUS_NOTICE = Path("/usr/share/doc/libopus0/copyright")
STDLIB = Path(os.__file__).parent
ENTRY = [sys.executable, "-I", "-m", "mikrobi.runtime"]


def require(condition: bool, check: str) -> None:
    if not condition:
        raise SystemExit(f"FAIL {check}")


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
    without_notice = sorted(
        dist.metadata["Name"]
        for dist in metadata.distributions()
        if dist.metadata["Name"] != "mikrobi"
        and not any("LICENSE" in file.name.upper() for file in dist.files or [])
    )
    require(not without_notice, f"packages without a license file: {without_notice}")
    require(OPUS_NOTICE.is_file(), "libopus notice")
    require(not names & {"pytest", "mypy", "ruff", "uv-build"}, "development packages present")
    package = Path(import_module("mikrobi").__file__ or "").parent
    stray = [path for path in package.rglob("*.*") if path.suffix not in {".py", ".pyc"}]
    require(not stray, f"{len(stray)} files in the package are not Python")
    return {"packages": len(names), "without_notice": 0}


def check_speech_sdk() -> str:
    """The owner has not approved the proprietary Azure SDK. Its absence is not a pass."""
    require(find_spec("azure") is None, "unapproved speech SDK is installed")
    return "not_approved"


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


def start(command: list[str]) -> subprocess.Popen[str]:
    process = subprocess.Popen(
        command, stdout=subprocess.PIPE, stderr=subprocess.DEVNULL, text=True
    )
    assert process.stdout is not None
    for line in process.stdout:
        if json.loads(line).get("state") == "ready":
            return process
    raise SystemExit(f"FAIL startup: exit {process.wait()}")


def stop(process: subprocess.Popen[str]) -> tuple[int, float]:
    began = time.monotonic()
    process.terminate()
    process.communicate(timeout=20)
    return process.returncode, round(time.monotonic() - began, 2)


def probe(path: str) -> int:
    try:
        with urllib.request.urlopen(f"http://127.0.0.1:{HEALTH_PORT}{path}", timeout=5) as reply:
            return int(reply.status)
    except urllib.error.HTTPError as error:
        return error.code


def check_default_process() -> dict[str, Any]:
    process = start(ENTRY)
    open_sockets = listeners()
    status, seconds = stop(process)
    require(open_sockets == [], f"default listeners {open_sockets}")
    require(status == 0, f"default process exit {status}")
    return {"listeners": 0, "exit": status, "stop_seconds": seconds}


def check_health_process() -> dict[str, Any]:
    with tempfile.NamedTemporaryFile("w", suffix=".json", dir="/dev/shm") as config:
        json.dump({"health_port": HEALTH_PORT}, config)
        config.flush()
        process = start([*ENTRY, config.name])
    open_sockets = listeners()
    replies = {path: probe(path) for path in ("/livez", "/readyz")}
    status, seconds = stop(process)
    require(open_sockets == [f"0100007F:{HEALTH_PORT:04X}"], f"health listeners {open_sockets}")
    require(set(replies.values()) == {200}, f"health replies {replies}")
    require(status == 0, f"health process exit {status}")
    return {"loopback_listeners": 1, **replies, "exit": status, "stop_seconds": seconds}


def check_hard_exit(mode: str) -> dict[str, Any]:
    status, seconds = stop(start([sys.executable, "-I", __file__, mode]))
    require(status == 1 and 2.4 < seconds < 4, f"{mode} work: exit {status} after {seconds} s")
    return {"exit": status, "stop_seconds": seconds}


def hold_the_loop() -> None:
    time.sleep(3600)


def run_endless(mode: str) -> int:
    from mikrobi.runtime.__main__ import arm_hard_exit
    from mikrobi.runtime.config import RuntimeConfig
    from mikrobi.runtime.service import Service
    from mikrobi.runtime.signals import StopRelay

    async def endless() -> None:
        while True:
            try:
                if mode == "blocked":
                    hold_the_loop()
                await asyncio.sleep(3600)
            except asyncio.CancelledError:
                continue

    async def scenario() -> int:
        service = Service(config)
        relay.connect(service.request_stop)
        running = asyncio.create_task(service.run())
        await asyncio.sleep(0)
        service.admit(endless)
        return await running

    config = RuntimeConfig(drain_seconds=0.5)
    relay = StopRelay(arm_hard_exit, config.hard_exit_seconds)
    relay.install()
    return asyncio.run(scenario())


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
        "stubborn_work": check_hard_exit("stubborn"),
        "blocked_loop": check_hard_exit("blocked"),
    }
    for name, result in results.items():
        print(f"{name}: {json.dumps(result)}")
    print("PASS smoke, speech SDK excluded")


if __name__ == "__main__":
    if len(sys.argv) == 2:
        sys.exit(run_endless(sys.argv[1]))
    main()
