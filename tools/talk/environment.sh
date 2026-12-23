# Sourced by the entries in this folder, from the root of the repository. It makes .venv.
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
