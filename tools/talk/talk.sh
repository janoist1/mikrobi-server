#!/usr/bin/env bash
# The owner's try-out (PR-023): one command, no arguments. talk.py explains the modes.
set -euo pipefail
cd "$(dirname "$0")/../.."
source tools/talk/environment.sh
exec .venv/bin/python -m tools.talk.talk "$@"
