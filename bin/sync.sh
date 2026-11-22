#!/usr/bin/env bash
# Offline discovery repair. Network synchronization is a separate operation.
set -euo pipefail
SCRIPT_DIR="$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)"
exec python3 "$SCRIPT_DIR/skillctl.py" link "${1:-all}"
