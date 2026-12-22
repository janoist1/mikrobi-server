"""Loopback policy active before pytest imports any project code."""

import ctypes.util
import hashlib
import ipaddress
import re
import socket
import sys
import tomllib
from collections.abc import Callable
from functools import partial, wraps
from importlib.metadata import PackageNotFoundError, distribution
from pathlib import Path
from types import FrameType
from typing import Any

from tools.gates.inventory import PACKAGE, ROOT
from tools.gates.source import NETWORK_GRANTS, OPUS_ADAPTER, PROCESS_GRANTS, SPEECH_ADAPTER

# The hook cannot see the SDK's own sockets. So tests reach only the functions that configure a
# recognizer and feed its input. Everything that could start or connect is refused.
SPEECH_OFFLINE = re.compile(
    r"(audio_config|audio_stream|error|grammar|phrase_list_grammar|property_bag"
    r"|push_audio_input_stream|speech_config)_\w+"
    r"|recognizer_(create_speech_recognizer_from_config|get_property_bag|handle_\w+"
    r"|\w+_set_callback)"
)


class NetworkBlocked(PermissionError):
    pass


def require_loopback(host: object) -> None:
    try:
        if isinstance(host, bytes):
            host = host.decode("ascii")
        if isinstance(host, str) and "%" not in host and ipaddress.ip_address(host).is_loopback:
            return
    except ValueError:
        pass
    raise NetworkBlocked("test networking requires a numeric loopback address")


def require_address(address: object) -> None:
    require_loopback(address[0] if isinstance(address, tuple) and address else None)


def before_resolution(method: Callable[..., Any], index: int) -> Callable[..., Any]:
    @wraps(method)
    def checked(sock: socket.socket, *args: Any, **kwargs: Any) -> Any:
        try:
            address = args[index]
        except IndexError:
            address = kwargs.get("address")
        # A connected sendmsg uses the peer that already passed connect.
        if address is not None or method.__name__ != "sendmsg":
            require_address(address)
        return method(sock, *args, **kwargs)

    return checked


def process_event(event: str) -> bool:
    return event in {"subprocess.Popen", "os.system", "os.posix_spawn"} or event.startswith(
        ("os.exec", "os.spawn")
    )


def debian_opus(root: Path, version: str) -> Path:
    """Check the pinned apt installation without spawning tools in the test child."""
    db = root / "var/lib/dpkg"
    expected = {
        "Package: libopus0",
        "Status: install ok installed",
        "Architecture: arm64",
        f"Version: {version}",
    }
    records = (db / "status").read_text().split("\n\n")
    if not any(expected.issubset(record.splitlines()) for record in records):
        raise ValueError("unapproved libopus package")

    library = (root / "usr/lib/aarch64-linux-gnu/libopus.so.0").resolve(strict=True)
    # apt authenticates the package. Its installed file list detects local replacements.
    checksum = hashlib.md5(library.read_bytes(), usedforsecurity=False).hexdigest()
    files = (db / "info/libopus0:arm64.md5sums").read_text().splitlines()
    if f"{checksum}  {library.relative_to(root)}" not in files:
        raise ValueError("changed libopus library")
    return library


def opus_library() -> str:
    policy = tomllib.loads((ROOT / "docs/quality/dependencies.toml").read_text())
    pin = policy["native"]["libopus"][sys.platform]
    root = Path(ROOT.anchor)
    if sys.platform == "darwin":
        keg = root / "opt/homebrew/Cellar/opus" / pin["version"]
        library = (root / "opt/homebrew/lib/libopus.dylib").resolve(strict=True)
        if (
            library != keg / "lib/libopus.0.dylib"
            or hashlib.sha256(library.read_bytes()).hexdigest() != pin["library_sha256"]
        ):
            raise ValueError("unapproved Homebrew libopus")
        notice = keg / "COPYING"
    else:
        library = debian_opus(root, pin["version"])
        notice = root / "usr/share/doc/libopus0/copyright"
    if hashlib.sha256(notice.read_bytes()).hexdigest() != pin["notice_sha256"]:
        raise ValueError("changed libopus notice")
    return str(library)


def speech_library() -> str:
    """Check every native file of the installed SDK, because the core library loads the others."""
    policy = tomllib.loads((ROOT / "docs/quality/dependencies.toml").read_text())
    try:
        wheel = distribution("azure-cognitiveservices-speech")
    except PackageNotFoundError:
        raise ValueError("the speech SDK is missing: run uv sync with --extra speech") from None
    package = Path(str(wheel.locate_file("azure/cognitiveservices/speech")))
    found = {
        path.relative_to(package).as_posix(): hashlib.sha256(path.read_bytes()).hexdigest()
        for path in package.rglob("*")
        if ".so" in path.suffixes or path.suffix == ".dylib"
    }
    if (
        wheel.version != policy["packages"]["azure-cognitiveservices-speech"]["version"]
        or found != policy["native"]["speech"][sys.platform]
    ):
        raise ValueError("unapproved speech SDK version or native library")
    (core,) = (name for name in found if name.startswith("libMicrosoft") and ".core." in name)
    return str(package / core)


def audit(
    event: str,
    args: tuple[object, ...],
    *,
    network: set[str],
    process: set[str],
    libraries: dict[str, str],
) -> None:
    if event in {"socket.connect", "ctypes.dlopen"} or process_event(event):
        frame: FrameType | None = sys._getframe().f_back
        while frame is not None:
            path = frame.f_code.co_filename.removeprefix(f"{ROOT}/")
            if path.startswith(f"{PACKAGE}/"):
                if event == "ctypes.dlopen":
                    if (
                        len(args) == 1
                        and type(args[0]) is str
                        and args[0] == libraries.get(frame.f_code.co_filename)
                    ):
                        return
                    break
                if path not in (network if event == "socket.connect" else process):
                    raise NetworkBlocked(f"unowned production capability: {event}")
                break
            frame = frame.f_back

    if event in {"socket.connect", "socket.bind", "socket.sendto", "socket.sendmsg"}:
        address = args[1]
        if event == "socket.sendmsg" and address is None:
            return  # Already-connected sockets passed the connect check.
        require_address(address)
    elif event in {"socket.getaddrinfo", "socket.gethostbyname"}:
        require_loopback(args[0])
    elif event == "ctypes.dlsym":
        speech = libraries.get(str(ROOT / SPEECH_ADAPTER))
        if speech and getattr(args[0], "_name", None) == speech:
            if not SPEECH_OFFLINE.fullmatch(str(args[1])):
                raise NetworkBlocked(f"test speech SDK call is blocked: {args[1]}")
    elif event == "socket.gethostbyaddr":
        raise NetworkBlocked("test reverse DNS is blocked")
    elif event == "socket.getnameinfo":
        require_address(args[0])
        flags = args[1]
        if not isinstance(flags, int) or not flags & socket.NI_NUMERICHOST:
            raise NetworkBlocked("test reverse lookup requires NI_NUMERICHOST")
    elif process_event(event) or event in {
        "os.fork",
        "os.forkpty",
        "ctypes.dlopen",
        "socket.getservbyname",
    }:
        raise NetworkBlocked("test process, native loading or service lookup is blocked")
    elif event == "socket.__new__":
        if args[1] not in {socket.AF_INET, socket.AF_INET6, socket.AF_UNIX}:
            raise NetworkBlocked("test socket family is blocked")


def install(grants: dict[str, list[str]]) -> None:
    network, process = (
        {path for path, entries in grants.items() if not set(entries).isdisjoint(catalog)}
        for catalog in (NETWORK_GRANTS, PROCESS_GRANTS)
    )

    # The one verified library that each adapter file may load.
    libraries: dict[str, str] = {}
    if "opuslib_next.api.libopus" in grants.get(OPUS_ADAPTER, ()):
        opus = libraries[str(ROOT / OPUS_ADAPTER)] = opus_library()
        # Give the binding the verified file, independent of the loader search path.
        lookup = ctypes.util.find_library
        ctypes.util.find_library = lambda name: opus if name == "opus" else lookup(name)
    if "importlib.import_module" in grants.get(SPEECH_ADAPTER, ()):
        libraries[str(ROOT / SPEECH_ADAPTER)] = speech_library()
    sys.addaudithook(partial(audit, network=network, process=process, libraries=libraries))
    # Native socket methods can decode addresses before their audit events.
    for name, index in (
        ("bind", 0),
        ("connect", 0),
        ("connect_ex", 0),
        ("sendto", -1),
        ("sendmsg", 3),
    ):
        if method := getattr(socket.socket, name, None):
            setattr(socket.socket, name, before_resolution(method, index))
