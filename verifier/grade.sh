#!/usr/bin/env bash
# Evidence harness: grade the reference solution or an empty submission.
set -uo pipefail
MODE="${1:-reference}"
ROOT="${ORBITA_WORKSPACE:-/app/orbita}"
TESTS_DIR="${ORBITA_TESTS_DIR:-/tests}"
SOLUTION_DIR="${ORBITA_SOLUTION_DIR:-/solution}"
case "$MODE" in
  reference)
    if [ ! -d "$SOLUTION_DIR/v3" ]; then echo "missing solution at $SOLUTION_DIR"; exit 2; fi
    if ! bash "$SOLUTION_DIR/solve.sh"; then echo "REF FAIL solve"; exit 2; fi
    bash "$ROOT/v3/start-services.sh" >/dev/null 2>&1 || true
    ;;
  empty)
    if [ -f "$ROOT/v3/stop-services.sh" ]; then bash "$ROOT/v3/stop-services.sh" || true; fi
    rm -rf "$ROOT/v3" "$ROOT/bin"
    ;;
  *) echo "usage: grade.sh reference|empty"; exit 2 ;;
esac
OUT="$(bash "$TESTS_DIR/test.sh" 2>&1)"
RC=$?
echo "$OUT"
if [ "$MODE" = "reference" ]; then
  if [ "$RC" -eq 0 ] && printf '%s\n' "$OUT" | grep -q 'GRADE PASS 8/8'; then echo 'REF PASS 8/8'; exit 0; fi
  echo 'REF FAIL'; exit 1
else
  if printf '%s\n' "$OUT" | grep -q 'GRADE FAIL 0/8'; then echo 'EMPTY FAIL 0/8'; exit 0; fi
  echo 'EMPTY unexpected result'; exit 1
fi
