#!/usr/bin/env bash
# Harbor verifier entry point: runs the eight black-box groups in the main container.
set -uo pipefail
DIR="$(cd "$(dirname "$0")" && pwd)"
ROOT="${ORBITA_WORKSPACE:-/app/orbita}"
if [ -x "$ROOT/bin/orbita" ] && [ -x "$ROOT/bin/orbita-svc" ] && [ -f "$ROOT/v3/start-services.sh" ]; then
  bash "$ROOT/v3/start-services.sh" >/dev/null 2>&1 || true
fi
exec python3 "$DIR/verifier.py"
