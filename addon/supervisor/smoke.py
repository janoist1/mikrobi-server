"""Look at the running add-on from another container: python -I smoke.py supervisor|stranger <address>

Run by check.sh. Prints fixed words only.
"""

import socket
import ssl
import sys
import urllib.error
import urllib.request
from importlib.util import find_spec

ROBOT, STATUS = 8770, 8099


def require(condition: bool, check: str) -> None:
    if not condition:
        raise SystemExit(f"FAIL {check}")


def fetched(address: str, path: str) -> tuple[int, str]:
    try:
        with urllib.request.urlopen(f"http://{address}:{STATUS}{path}", timeout=5) as reply:
            return int(reply.status), reply.read().decode()
    except urllib.error.HTTPError as error:
        return error.code, ""


def robot_port(address: str) -> bytes:
    """The first line of the answer to a request without a token."""
    trusted = ssl.create_default_context(cafile="/ca.crt")
    with (
        socket.create_connection((address, ROBOT), 5) as plain,
        trusted.wrap_socket(plain, server_hostname="robot-server.test") as secure,
    ):
        host = f"Host: robot-server.test:{ROBOT}\r\nConnection: close\r\n\r\n"
        secure.sendall(b"GET / HTTP/1.1\r\n" + host.encode())
        return secure.recv(4096).split(b"\r\n")[0]


def main(who: str, address: str) -> None:
    require(find_spec("azure") is None, "speech SDK is in the image")
    require(bool(ssl.create_default_context().get_ca_certs()), "no public authorities")
    allowed = who == "supervisor"
    for path in ("/livez", "/readyz", "/"):
        status, text = fetched(address, path)
        require(status == (200 if allowed else 403), f"{who} {path}: {status}")
        require(not allowed or path != "/" or "Mikrobi" in text, "status page")
    require(b" 404 " in robot_port(address), "the robot's port has a page")
    print(f"PASS {who}")


if __name__ == "__main__":
    main(sys.argv[1], sys.argv[2])
