#!/usr/bin/env bash
set -euo pipefail
ROOT="${ORBITA_WORKSPACE:-/app/orbita}"
BIN="${ORBITA_BIN_DIR:-$ROOT/bin}"
ORBITA="$BIN/orbita"
SVC="$BIN/orbita-svc"
LOGDIR="${ORBITA_LOG_DIR:-/tmp}"
export ORBITA_WORKSPACE="$ROOT"
# Ensure schema exists (idempotent).
"$ORBITA" migrate >/dev/null
SERVICES="pricer ingest netting ledger gate"
for s in $SERVICES; do
  if pgrep -f "$SVC --service $s" >/dev/null 2>&1 || pgrep -f "orbita-svc --service $s" >/dev/null 2>&1; then
    continue
  fi
  nohup "$SVC" --service "$s" >>"$LOGDIR/orbita-svc-$s.log" 2>&1 &
  echo $! >"$LOGDIR/orbita-svc-$s.pid"
done
for _ in $(seq 1 60); do
  if "$ORBITA" ping >/dev/null 2>&1; then
    exit 0
  fi
  sleep 1
done
echo 'services did not become ready' >&2
for s in $SERVICES; do
  tail -n 5 "$LOGDIR/orbita-svc-$s.log" >&2 2>/dev/null || true
done
exit 1
