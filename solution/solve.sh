#!/usr/bin/env bash
# Reference solution installer and builder for OrbitaClear v3.
set -euo pipefail
SRC="$(cd "$(dirname "$0")" && pwd)"
ROOT="${ORBITA_WORKSPACE:-/app/orbita}"
DEST="$ROOT/v3"
if [ "$SRC" != "$DEST" ]; then
  rm -rf "$DEST"
  mkdir -p "$DEST"
  if [ -d "$SRC/v3" ]; then
    cp -a "$SRC/v3/." "$DEST/"
  else
    cp -a "$SRC/." "$DEST/"
  fi
fi
chmod +x "$DEST/start-services.sh" "$DEST/stop-services.sh"
mkdir -p "$ROOT/bin"
export GOFLAGS=-mod=vendor
export GOPROXY=off
export GOTOOLCHAIN=local
export CGO_ENABLED=0
(cd "$DEST" && go build -o "$ROOT/bin/orbita" ./cmd/orbita && go build -o "$ROOT/bin/orbita-svc" ./cmd/orbita-svc)
"$DEST/start-services.sh"
"$ROOT/bin/orbita" ping
