#!/usr/bin/env bash
# The trial server for the real robot (PR-030). home.py explains the folder and the options.
set -euo pipefail
folder=${1:-}
if [[ -n "$folder" && "$folder" != [/-]* ]]; then  # The next line leaves the caller's folder.
    shift
    set -- "$PWD/$folder" "$@"
fi
cd "$(dirname "$0")/../.."
source tools/talk/environment.sh
exec .venv/bin/python -m tools.talk.home "$@"
