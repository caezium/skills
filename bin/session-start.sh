#!/usr/bin/env bash
# Agent startup keeps working when offline or when a repo needs attention.
set -uo pipefail
export PATH="/opt/homebrew/bin:/usr/local/bin:$PATH"
SCRIPT_DIR="$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)"
if [ "${1:-}" = "cursor" ]; then
  python3 "$SCRIPT_DIR/skillctl.py" session-start >&2
  printf '{}\n'
else
  python3 "$SCRIPT_DIR/skillctl.py" session-start
fi
exit 0
