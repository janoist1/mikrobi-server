"""Enforce authored source size and declared Python component edges."""

import ast
import sys
import tomllib
from collections.abc import Iterator
from graphlib import CycleError, TopologicalSorter
from importlib.util import resolve_name
from pathlib import Path

from tools.gates.inventory import PACKAGE, ROOT, inventory, python_files, size_check

# Mixed modules expose only named members, including to owning adapters.
COMPONENT_STDLIB = """
    __future__.annotations asyncio.AbstractEventLoop asyncio.CancelledError asyncio.Event
    asyncio.Lock asyncio.Queue asyncio.Task asyncio.TaskGroup asyncio.current_task asyncio.get_running_loop
    asyncio.run asyncio.sleep asyncio.timeout collections.deque collections.abc.AsyncIterator
    concurrent.futures.Future concurrent.futures.ThreadPoolExecutor collections.abc.Callable collections.abc.Coroutine collections.abc.Iterable
    collections.abc.Mapping collections.abc.Sequence contextlib.asynccontextmanager dataclasses.dataclass enum.Enum
    enum.StrEnum faulthandler.dump_traceback_later hashlib.sha256 hmac.compare_digest json.dumps
    json.loads math.isfinite signal.SIGINT signal.SIGTERM signal.signal sys.argv time.monotonic
    threading.Lock time.monotonic_ns typing.Any typing.Protocol typing.TypedDict
    unicodedata.normalize datetime.datetime datetime.timedelta datetime.tzinfo zlib.compress
    zlib.decompress
""".split()
LOOP_NETWORK = """
    add_reader add_writer connect_accepted_socket create_connection create_datagram_endpoint
    create_server create_unix_connection create_unix_server getaddrinfo getnameinfo
    open_connection sendfile sock_accept sock_connect sock_recv sock_recv_into sock_recvfrom
    sock_recvfrom_into sock_sendall sock_sendfile sock_sendto start_server start_tls
""".split()
LOOP_PROCESS = """
    connect_read_pipe connect_write_pipe subprocess_exec subprocess_shell
""".split()
NETWORK_GRANTS = """
    asyncio.streams.open_connection ftplib http.client smtplib socket ssl urllib.request
""".split()
NETWORK_GRANTS.extend(f"asyncio.{name}" for name in LOOP_NETWORK)
PROCESS_GRANTS = """
    asyncio.create_subprocess_exec asyncio.create_subprocess_shell asyncio.subprocess
    multiprocessing os.execv os.spawnv subprocess
""".split()
PROCESS_GRANTS.extend(f"asyncio.{name}" for name in LOOP_PROCESS)
# Raw descriptors, and whole modules whose process-wide hooks one file replaces.
PROCESS_STATE_GRANTS = """
    os.getenv
    fcntl.LOCK_EX fcntl.LOCK_NB fcntl.flock os.O_CREAT os.O_DIRECTORY os.O_EXCL os.O_NOFOLLOW
    os.O_NONBLOCK os.O_RDONLY os.O_RDWR os.fstat os.fsync os.geteuid os.replace os.unlink stat.S_ISREG
    logging os.O_WRONLY os.close os.dup os.dup2 os.open os.write sys threading
    sqlite3.Connection sqlite3.Error sqlite3.connect
""".split()
OPUS_ADAPTER = "src/mikrobi/media/codec/opus.py"
SPEECH_ADAPTER = "src/mikrobi/providers/asr/azure.py"
OPUS_GRANTS = """
    ctypes.c_int16 opuslib_next.APPLICATION_AUDIO opuslib_next.OpusError
    opuslib_next.api.ctl.set_bitrate opuslib_next.api.decoder opuslib_next.api.encoder
    opuslib_next.api.libopus
""".split()
ADAPTER_STDLIB = (
    NETWORK_GRANTS
    + PROCESS_GRANTS
    + PROCESS_STATE_GRANTS
    + ["ctypes", "importlib", "importlib.import_module", "runpy"]
)
LOOP_CAPABILITIES = set(LOOP_NETWORK + LOOP_PROCESS)


def called_capability(call: ast.Call) -> str | None:
    match call.func:
        case ast.Name(id=name) | ast.Attribute(attr=name):
            if name in {"getattr", "__getattribute__"}:
                args = call.args[1:2] if name == "getattr" else call.args[:2]
                for arg in args:
                    match arg:
                        case ast.Constant(value=str(value)) if value in LOOP_CAPABILITIES:
                            return value
            return name
    return None


def imported_modules(tree: ast.AST, package: str, known: set[str]) -> Iterator[tuple[int, str]]:
    for node in ast.walk(tree):
        if isinstance(node, ast.Import):
            yield from ((node.lineno, alias.name) for alias in node.names)
        elif isinstance(node, ast.ImportFrom):
            target = resolve_name("." * node.level + (node.module or ""), package)
            for alias in node.names:
                child = f"{target}.{alias.name}"
                if child not in known and target in known:
                    child = target
                yield node.lineno, child


def granted_names(tree: ast.AST, allowed: list[str]) -> set[str]:
    """Names that a file binds to its granted capabilities. A star import would copy them."""
    names = {"*"}
    for node in ast.walk(tree):
        if isinstance(node, ast.Import):
            names |= {(alias.asname or alias.name.split(".")[0]) for alias in node.names}
        elif isinstance(node, ast.ImportFrom):
            names |= {
                alias.asname or alias.name
                for alias in node.names
                if not {node.module, f"{node.module}.{alias.name}"}.isdisjoint(allowed)
            }
    return names


def check_import_forms(
    path: Path, tree: ast.AST, package: str, capabilities: dict[str, set[str]]
) -> None:
    """Reject forms that give a file more than the module or member it names.

    A module with a grant is imported by member, because its module object exposes the grant.
    """
    for node in ast.walk(tree):
        if isinstance(node, ast.Import):
            for alias in node.names:
                if alias.name.removesuffix(".__init__") in capabilities:
                    raise ValueError(f"{path}:{node.lineno}: forbidden import of {alias.name}")
                if "." in alias.name and not alias.asname:
                    raise ValueError(
                        f"{path}:{node.lineno}: forbidden import {alias.name} binds the whole "
                        f"package {alias.name.split('.')[0]}"
                    )
        elif isinstance(node, ast.ImportFrom):
            source = resolve_name("." * node.level + (node.module or ""), package)
            source = source.removesuffix(".__init__")
            names = {alias.name for alias in node.names}
            if "*" in names:  # Also copies submodules that are already loaded.
                names |= {name.rpartition(".")[2] for name in capabilities}
            if names & capabilities.get(source, set()) or any(
                f"{source}.{name}".removesuffix(".__init__") in capabilities for name in names
            ):
                raise ValueError(
                    f"{path}:{node.lineno}: forbidden import of a capability granted in {source}"
                )


def module_prefixes(name: str) -> Iterator[str]:
    while name:
        yield name
        name = name.rpartition(".")[0]


def owner_of(target: str, rules: dict[str, list[str]]) -> str | None:
    return next((name for name in module_prefixes(target) if name in rules), None)


def module_name(path: Path) -> str:
    return ".".join(("mikrobi", *path.relative_to(PACKAGE).with_suffix("").parts))


def check_edges(
    root: Path,
    paths: list[Path],
    rules: dict[str, list[str]],
    adapter_imports: dict[str, list[str]] | None = None,
) -> None:
    modules = {path.as_posix(): module_name(path) for path in paths}
    grants = adapter_imports or {}
    if grants.keys() - modules.keys() or any(
        not set(entries).issubset(OPUS_GRANTS if file == OPUS_ADAPTER else ADAPTER_STDLIB)
        for file, entries in grants.items()
    ):
        raise ValueError(
            "adapter grants require exact authored files and approved capability imports"
        )
    initializers = {
        name.removesuffix(".__init__"): name
        for name in modules.values()
        if name.endswith(".__init__")
    }
    known = {prefix for name in modules.values() for prefix in module_prefixes(name)}
    graph: dict[str, set[str]] = {prefix: set() for prefix in rules}
    capabilities = {
        modules[file].removesuffix(".__init__"): granted_names(
            ast.parse((root / file).read_bytes()), entries
        )
        for file, entries in grants.items()
    }
    for path in paths:
        name = modules[path.as_posix()]
        allowed = grants.get(path.as_posix(), [])
        forbidden_calls = LOOP_CAPABILITIES - {entry.rsplit(".", 1)[-1] for entry in allowed}
        owner = owner_of(name, rules)
        if owner is None:
            raise ValueError(f"{path}: missing import policy for {name}")
        tree = ast.parse((root / path).read_bytes(), filename=str(path))
        for node in ast.walk(tree):
            if isinstance(node, ast.Name) and node.id in {"__import__", "eval", "exec"}:
                raise ValueError(f"{path}:{node.lineno}: forbidden dynamic import API")
            if isinstance(node, ast.Call) and (call := called_capability(node)) in forbidden_calls:
                raise ValueError(f"{path}:{node.lineno}: forbidden loop capability {call}")
        for line, target in imported_modules(tree, name.rpartition(".")[0], known):
            top = target.split(".")[0]
            if top == "mikrobi":
                for package in module_prefixes(target):
                    if package != target and package not in initializers:
                        continue
                    dependency = initializers.get(package, package)
                    edge = owner_of(dependency, rules)
                    if edge == owner:
                        continue
                    if edge not in rules[owner] or edge is None:
                        raise ValueError(
                            f"{path}:{line}: forbidden import {dependency} from {owner}"
                        )
                    graph[owner].add(edge)
                continue
            ordinary = (
                top != "opuslib_next"
                and target in rules[owner]
                and (top not in sys.stdlib_module_names or target in COMPONENT_STDLIB)
            )
            if not ordinary and target not in allowed:
                raise ValueError(f"{path}:{line}: forbidden import {target} from {owner}")
        check_import_forms(path, tree, name.rpartition(".")[0], capabilities)
    try:
        tuple(TopologicalSorter(graph).static_order())
    except CycleError as error:
        raise ValueError(f"component import cycle: {' -> '.join(error.args[1])}") from error


def check_exclusions(root: Path, paths: list[Path]) -> None:
    import re
    import tokenize
    from io import BytesIO

    pragma = re.compile(r"#\s*pragma\s*:\s*no\s+(cover|branch)\b", re.IGNORECASE)
    for path in paths:
        for token in tokenize.tokenize(BytesIO((root / path).read_bytes()).readline):
            if token.type == tokenize.COMMENT and pragma.match(token.string):
                raise ValueError(f"{path}:{token.start[0]}: forbidden coverage exclusion")


def main() -> None:
    sources = inventory()
    size_check(ROOT, sources)
    files = python_files(ROOT, sources)
    production = [path for path in files if path.is_relative_to(PACKAGE)]
    config = tomllib.loads((ROOT / "pyproject.toml").read_text())["tool"]["mikrobi"]["quality"]
    check_edges(ROOT, production, config["imports"], config["adapter_imports"])
    check_exclusions(ROOT, production)


if __name__ == "__main__":
    try:
        main()
    except (OSError, ValueError, ImportError, SyntaxError) as error:
        sys.exit(f"Source gate: {error}")
