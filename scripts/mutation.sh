#!/usr/bin/env bash
# OrbitaClear AC3 mutation harness: runs 22 real source mutants against the frozen black-box suite.
# Requires the reference module at ${ORBITA_SOLUTION_DIR:-/solution}/v3 and tests at ${ORBITA_TESTS_DIR:-/tests}.
set -uo pipefail
SCRIPT_DIR="$(cd "$(dirname "$0")" && pwd)"
ROOT="${ORBITA_WORKSPACE:-/app/orbita}"
SOLUTION_HOME="${ORBITA_SOLUTION_DIR:-/solution}"
SRC="$SOLUTION_HOME/v3"
TESTS_DIR="${ORBITA_TESTS_DIR:-/tests}"
REPORT_DIR="${ORBITA_REPORT_DIR:-/reports/ac3}"
MANIFEST="${ORBITA_MUTANTS_MANIFEST:-$SCRIPT_DIR/mutants.json}"
FILTER="${ORBITA_MUTANT_IDS:-}"
MUT_TIMEOUT="${MUT_TIMEOUT:-240}"
WORK="$(mktemp -d /tmp/orbita-mutation.XXXXXX)"
mkdir -p "$REPORT_DIR/mutants"
SUMMARY="$REPORT_DIR/summary.log"
: > "$SUMMARY"

if ! python3 "$SCRIPT_DIR/mutation_apply.py" verify "$MANIFEST" "$TESTS_DIR"; then
  echo 'MUTATION FAIL tests_integrity'
  exit 2
fi
if ! python3 -m py_compile "$TESTS_DIR/verifier.py"; then
  echo 'MUTATION FAIL tests_syntax'
  exit 2
fi
if [ ! -f "$SRC/go.mod" ] || [ ! -x "$SOLUTION_HOME/solve.sh" ]; then
  echo "MUTATION FAIL solution_pristine_missing $SRC $SOLUTION_HOME/solve.sh"
  exit 2
fi

stop_services() {
  if [ -f "$ROOT/v3/stop-services.sh" ]; then bash "$ROOT/v3/stop-services.sh" >/dev/null 2>&1 || true; fi
  pkill -f "$ROOT/bin/orbita-svc --service" >/dev/null 2>&1 || true
  sleep 0.4
}
restore_ref() {
  stop_services
  if bash "$SOLUTION_HOME/solve.sh" > "$REPORT_DIR/restore-reference.log" 2>&1; then
    echo "RESTORED reference solution" >> "$SUMMARY"
  else
    echo "RESTORE FAILED see restore-reference.log" >> "$SUMMARY"
  fi
}
trap restore_ref EXIT

IDS=$(python3 - "$MANIFEST" "$FILTER" <<'PY'
import json, sys
m = json.load(open(sys.argv[1], encoding='utf-8'))
f = [x for x in sys.argv[2].split(',') if x]
for mu in m['mutants']:
    if not f or mu['id'] in f:
        print(mu['id'])
PY
)

killed=0; survivors=0; timeouts=0; other=0; total=0
for id in $IDS; do
  total=$((total + 1))
  meta=$(python3 - "$MANIFEST" "$id" <<'PY'
import json, sys
m = json.load(open(sys.argv[1], encoding='utf-8'))
x = [z for z in m['mutants'] if z['id'] == sys.argv[2]][0]
print(x['group'] + '\t' + x['title'] + '\t' + x['file'])
PY
)
  group=$(printf '%s' "$meta" | cut -f1)
  title=$(printf '%s' "$meta" | cut -f2)
  file=$(printf '%s' "$meta" | cut -f3)
  LOG="$REPORT_DIR/mutants/$id.log"
  stop_services
  rm -rf "$WORK/src"; mkdir -p "$WORK/src"
  cp -a "$SRC/." "$WORK/src/" || { echo "BUILD_FAIL $id prepare source"; other=$((other + 1)); continue; }
  if ! python3 "$SCRIPT_DIR/mutation_apply.py" apply "$MANIFEST" "$id" "$WORK/src" > "$REPORT_DIR/mutants/$id.build.log" 2>&1; then
    result=APPLY_FAIL; other=$((other + 1))
  elif ! (cd "$WORK/src" && GOFLAGS=-mod=vendor GOPROXY=off GOTOOLCHAIN=local CGO_ENABLED=0 go build -o "$ROOT/bin/orbita" ./cmd/orbita && GOFLAGS=-mod=vendor GOPROXY=off GOTOOLCHAIN=local CGO_ENABLED=0 go build -o "$ROOT/bin/orbita-svc" ./cmd/orbita-svc) >> "$REPORT_DIR/mutants/$id.build.log" 2>&1; then
    result=BUILD_FAIL; other=$((other + 1))
  elif ! bash "$ROOT/v3/start-services.sh" > "$REPORT_DIR/mutants/$id.start.log" 2>&1; then
    result=START_FAIL; other=$((other + 1))
  else
    timeout "$MUT_TIMEOUT" python3 "$TESTS_DIR/verifier.py" > "$LOG" 2>&1
    rc=$?
    if [ "$rc" -eq 124 ]; then
      result=TIMEOUT; timeouts=$((timeouts + 1)); echo "TIMEOUT after ${MUT_TIMEOUT}s" >> "$LOG"
    elif [ "$rc" -eq 0 ] && grep -q 'GRADE PASS 8/8' "$LOG"; then
      result=SURVIVED; survivors=$((survivors + 1))
    elif grep -q "GROUP FAIL $group " "$LOG"; then
      result=KILLED; killed=$((killed + 1))
    else
      result=WRONG_GROUP; other=$((other + 1))
    fi
  fi
  if [ "$result" = KILLED ] || [ "$result" = SURVIVED ]; then
    if [ ! -f "$LOG" ]; then cp "$REPORT_DIR/mutants/$id.build.log" "$LOG"; fi
  fi
  printf '%-10s %-4s %-3s %s\n' "$id" "$group" "$result" "$title" | tee -a "$SUMMARY"
  printf 'file=%s expected_group_failure=%s log=%s\n' "$file" "$group" "$LOG" >> "$SUMMARY"
done

if [ "$total" -eq 22 ] && [ "$killed" -eq 22 ] && [ "$timeouts" -eq 0 ] && [ "$survivors" -eq 0 ] && [ "$other" -eq 0 ]; then
  echo "MUTATION PASS killed=22/22 timeouts=0" | tee -a "$SUMMARY"
  exit 0
else
  echo "MUTATION FAIL killed=$killed/$total timeouts=$timeouts survivors=$survivors other_fail=$other" | tee -a "$SUMMARY"
  exit 1
fi
