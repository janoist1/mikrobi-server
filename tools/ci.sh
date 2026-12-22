#!/usr/bin/env bash
set -euo pipefail
cd "$(dirname "$0")/.."

mode=${1:-}
if [[ $# -gt 1 || ( "$mode" != "" && "$mode" != "--fast" ) ]]; then
    printf 'Usage: %s [--fast]\n' "$0" >&2
    exit 2
fi

export UV_CACHE_DIR="$PWD/.uv-cache"
export UV_PROJECT_ENVIRONMENT="$PWD/.venv"
export UV_PYTHON_DOWNLOADS=never

export LC_ALL=C UV_NO_CONFIG=1 PYTHONNOUSERSITE=1
unset PYTHONHOME PYTHONPATH PYTHONWARNINGS
unset UV_INDEX UV_INDEX_URL UV_DEFAULT_INDEX UV_EXTRA_INDEX_URL UV_FIND_LINKS
unset UV_NO_VERIFY_HASHES UV_NO_DEPS UV_NO_SYNC UV_NO_BUILD_ISOLATION UV_NO_SOURCES

python3.12 -I tools/gates/bootstrap.py
mkdir -p build
exec 9>>build/.quality-gates.lock
python3.12 -I - <<'PY'
import fcntl
import sys

try:
    fcntl.flock(9, fcntl.LOCK_EX | fcntl.LOCK_NB)
except BlockingIOError:
    sys.exit("Another quality run holds build/.quality-gates.lock")
PY
if [[ "$mode" != "--fast" ]]; then
    python3.12 -I tools/gates/evidence.py start 0 full
fi

gate() {
    local label=$1 status=0
    shift
    printf '\n== %s ==\n' "$label"
    "$@" || status=$?
    if [[ "$mode" != "--fast" ]]; then
        python3.12 -I tools/gates/evidence.py "$label" "$status" full
    fi
    if [[ "$status" -ne 0 ]]; then
        printf 'FAIL %s (exit %s)\n' "$label" "$status" >&2
        exit "$status"
    fi
    printf 'PASS %s\n' "$label"
}

gate 'Dependency versions and notices' python3.12 -I tools/gates/dependencies.py
gate 'Locked wheel environment' uv sync --locked --no-build --no-install-project --inexact --extra speech
gate 'Editable package build' uv sync --locked --offline --no-build-isolation --extra speech
py=.venv/bin/python
gate 'Installed wheel notices and workflow actions' "$py" -m tools.gates.dependencies --installed

gate 'Source inventory, import boundaries and coverage exclusions' "$py" -m tools.gates.source
gate 'Ruff inventory checks' "$py" -m tools.gates.python_checks lint
gate 'schema and vectors' "$py" -m tools.schema check

if [[ "$mode" != "--fast" ]]; then
    gate 'Strict mypy and compileall' "$py" -m tools.gates.python_checks build
    gate 'Pytest and fresh coverage thresholds' "$py" -m tools.gates.run_tests
fi

printf '\nPASS server CI%s\n' "${mode:+ ($mode)}"
