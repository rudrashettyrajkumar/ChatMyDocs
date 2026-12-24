#!/usr/bin/env bash
# Regenerate the hashed lock files. Pass --upgrade to take newer versions.
set -euo pipefail
cd "$(dirname "$0")/.."
export UV_CUSTOM_COMPILE_COMMAND="scripts/lock.sh"
for name in requirements requirements-dev; do
  uv pip compile "$name.txt" -o "$name.lock" --universal --python-version 3.12 \
    --generate-hashes --quiet "$@"
done
