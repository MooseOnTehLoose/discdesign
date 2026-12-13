#!/usr/bin/env bash
# Run discdesign from this folder, creating the virtualenv on first use.
set -e
here="$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)"
if [ ! -x "$here/.venv/bin/python" ]; then
  python3 -m venv --system-site-packages "$here/.venv"
  "$here/.venv/bin/pip" install -q -e "$here"
fi
exec "$here/.venv/bin/python" -m discdesign "$@"
