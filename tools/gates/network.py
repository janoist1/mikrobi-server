"""Loopback policy active before pytest imports any project code."""

import ctypes.util
import ipaddress
import socket
import sys
from collections.abc import Callable
from functools import partial, wraps
from pathlib import Path
from types import FrameType
from typing import Any

from tools.gates.inventory import PACKAGE, ROOT
from tools.gates.source import NETWORK_GRANTS, OPUS_ADAPTER, PROCESS_GRANTS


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


def opus_library() -> str:
    if sys.platform == "darwin":
        # Match the binding's two Homebrew prefixes, in its search order.
        for prefix in ("opt/homebrew", "usr/local"):
            library = Path(ROOT.anchor) / prefix / "lib/libopus.dylib"
            if library.is_file():
                return str(library)
        raise FileNotFoundError("Homebrew libopus required")
    return "libopus.so.0"


def audit(
    event: str,
    args: tuple[object, ...],
    *,
    network: set[str],
    process: set[str],
    opus: str | None = None,
) -> None:
    if event in {"socket.connect", "ctypes.dlopen"} or process_event(event):
        frame: FrameType | None = sys._getframe().f_back
        while frame is not None:
            path = frame.f_code.co_filename.removeprefix(f"{ROOT}/")
            if path.startswith(f"{PACKAGE}/"):
                if event == "ctypes.dlopen":
                    if (
                        frame.f_code.co_filename == str(ROOT / OPUS_ADAPTER)
                        and len(args) == 1
                        and type(args[0]) is str
                        and args[0] == opus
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

    opus = opus_library() if "opuslib_next.api.libopus" in grants.get(OPUS_ADAPTER, ()) else None
    if opus is not None and sys.platform == "linux":
        # Linux find_library normally spawns ldconfig and linkers, forbidden here.
        lookup = ctypes.util.find_library
        ctypes.util.find_library = lambda name: opus if name == "opus" else lookup(name)
    sys.addaudithook(partial(audit, network=network, process=process, opus=opus))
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
