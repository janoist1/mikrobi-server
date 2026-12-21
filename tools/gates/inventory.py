"""Classify repository source inputs before running downstream gates."""

import re
import subprocess
from pathlib import Path

ROOT = Path(__file__).resolve().parents[2]
PACKAGE = Path("src/mikrobi")
PYTHON = {".py", ".pyi"}
ROOT_METADATA = set(".dockerignore .gitignore .python-version AGENTS.md README.md uv.lock".split())
METADATA = {".gitkeep", ".dockerignore", "py.typed"}
AUTHORED_ROOTS = ("src/mikrobi", "addon", "tests", "tools", ".githooks", ".github/workflows")
DATA_ROOTS = ("contracts", "tests/fixtures", "docs/provenance")
DOC_FILES = {"docs/quality/dependencies.toml", "docs/quality/uv-bootstrap.txt"}
TASK_FIXTURES = re.compile(r"tests/(?:sv_|pr_|SV-|PR-)[0-9]{3}/fixtures/")


def git_paths(root: Path = ROOT) -> list[Path]:
    result = subprocess.check_output(
        ["git", "ls-files", "-z", "--cached", "--others", "--exclude-standard"],
        cwd=root,
    )
    paths = sorted({Path(name.decode("utf-8")) for name in result.split(b"\0") if name})
    for path in paths:
        regular_file(root, path)
    return paths


def regular_file(root: Path, path: Path) -> Path:
    """Locate a repository file. A link at any level could lead out of the repository."""
    levels = [root / level for level in (path, *path.parents[:-1])]
    if (
        path.is_absolute()
        or ".." in path.parts
        or any(level.is_symlink() for level in levels)
        or not levels[0].is_file()
    ):
        raise ValueError(f"{path}: inventory requires a regular file, reached without links")
    return levels[0]


def is_authored(root: Path, path: Path) -> bool:
    if path.name == ".gitignore" and path.parent != Path("."):
        raise ValueError(f"{path}: nested ignore rules require inventory review")
    file = root / path
    header = shebang(file)
    executable = bool(header or file.stat().st_mode & 0o111)
    suffixes = {".py"} if executable else PYTHON
    if path.is_relative_to(PACKAGE) and is_python(header, path) and path.suffix not in suffixes:
        raise ValueError(f"{path}: production Python entry points must use .py")
    code = executable or path.suffix.lower() in PYTHON
    name = path.as_posix()
    if (
        name in ROOT_METADATA | DOC_FILES
        or (path.is_relative_to("docs") and path.suffix == ".md")
        or any(path.is_relative_to(folder) for folder in DATA_ROOTS)
        or TASK_FIXTURES.match(name)
    ):
        return code
    if name == "pyproject.toml" or any(path.is_relative_to(folder) for folder in AUTHORED_ROOTS):
        return code or path.name not in METADATA
    raise ValueError(f"{path}: unclassified source")


def inventory(root: Path = ROOT) -> list[Path]:
    return [path for path in git_paths(root) if is_authored(root, path)]


def size_check(root: Path, sources: list[Path]) -> None:
    for path in sources:
        data = (root / path).read_bytes()
        if b"\r" in data:
            raise ValueError(f"{path}: use LF line endings")
        lines = data.count(b"\n") + int(bool(data) and not data.endswith(b"\n"))
        if lines > 600:
            raise ValueError(f"{path}: {lines} physical lines exceed 600")


def shebang(path: Path) -> bytes:
    with path.open("rb") as source:
        first_line = source.readline(256)
    return first_line if first_line.startswith(b"#!") else b""


def is_python(header: bytes, path: Path) -> bool:
    return path.suffix.lower() in PYTHON or bool(re.search(rb"\bpython(?:[0-9.]+)?\b", header))


def python_files(root: Path, sources: list[Path]) -> list[Path]:
    return [path for path in sources if is_python(shebang(root / path), path)]
