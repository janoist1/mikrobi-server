#!/usr/bin/env bash
# The owner's try-out (PR-023): one command, no arguments. talk.py explains the modes.
set -euo pipefail
cd "$(dirname "$0")/../.."

if ! command -v uv >/dev/null; then
    echo 'Hiányzik a uv, ezzel telepíthető: brew install uv' >&2
    exit 1
fi
# The provider keys of this shell are none of uv's business.
locked() {
    env -i PATH="$PATH" HOME="$HOME" LC_ALL=C UV_NO_CONFIG=1 \
        UV_CACHE_DIR="$PWD/.uv-cache" UV_PROJECT_ENVIRONMENT="$PWD/.venv" \
        uv sync --quiet --locked --extra speech "$@"
}
if ! { locked --no-build --no-install-project --inexact && locked --offline --no-build-isolation; }
then
    echo 'Nem készült el a Python-környezet, a uv fenti üzenete mondja meg, miért.' >&2
    exit 1
fi
exec .venv/bin/python -m tools.talk.talk "$@"
