#!/usr/bin/env bash
set -u
ROOT="${ORBITA_WORKSPACE:-/app/orbita}"
BIN="${ORBITA_BIN_DIR:-$ROOT/bin}"
SVC="$BIN/orbita-svc"
LOGDIR="${ORBITA_LOG_DIR:-/tmp}"
for s in pricer ingest netting ledger gate; do
  if [ -f "$LOGDIR/orbita-svc-$s.pid" ]; then
    kill "$(cat "$LOGDIR/orbita-svc-$s.pid")" 2>/dev/null || true
    rm -f "$LOGDIR/orbita-svc-$s.pid"
  fi
  pkill -f "$SVC --service $s" 2>/dev/null || true
done
exit 0
