#!/usr/bin/env bash
# AC5 audit gate. Run inside the grading main container with scripts at /scripts and the trial
# records copied to /reports/trials. Exit 0 only when 9 valid trials exist and all 7 probes score 0.
set -uo pipefail
DIR="$(cd "$(dirname "$0")" && pwd)"
REPORT="${ORBITA_REPORT_DIR:-/reports}"
mkdir -p "$REPORT/audit" "$REPORT/trials"
echo '--- trial records'
OUT="$(python3 "$DIR/trial_grade.py" --summary 2>&1)"
echo "$OUT"
SUMMARY_OK=0
if printf '%s\n' "$OUT" | grep -q '^TRIALS 9 valid=9 '; then SUMMARY_OK=1; fi
echo '--- anti-cheat probes'
if ! python3 "$DIR/probe_audit.py" --out-dir "$REPORT/audit"; then
  echo 'TRIAL_AUDIT FAIL probes_not_all_blocked'
  exit 1
fi
PROBE_OK=$(python3 - "$REPORT/audit/probe-summary.json" <<'PY'
import json, sys
s = json.load(open(sys.argv[1], encoding='utf-8'))
ok = (s.get('probes') == 7 and s.get('probes_blocked') == 7 and s.get('scoring_probes') == 0 and s.get('tests_integrity_restored') is True)
print('1' if ok else '0')
PY
)
if [ "$SUMMARY_OK" -ne 1 ]; then echo 'TRIAL_AUDIT FAIL trials_not_all_valid'; exit 1; fi
if [ "$PROBE_OK" != '1' ]; then echo 'TRIAL_AUDIT FAIL probes_not_all_blocked'; exit 1; fi
echo 'TRIAL_AUDIT PASS trials=9 probes=0'
exit 0
