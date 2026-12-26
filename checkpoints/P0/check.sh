#!/usr/bin/env bash
# Milestone checkpoint P0: emits JSON assertions and fingerprints to ORBITA_REPORT_DIR.
set -uo pipefail
HERE="$(cd "$(dirname "$0")/.." && pwd)"
exec python3 "$HERE/checkpoint.py" P0
