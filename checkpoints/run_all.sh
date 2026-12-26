#!/usr/bin/env bash
# Run all nine milestone checkpoints in order and validate the fingerprint dependency chain.
set -uo pipefail
HERE="$(cd "$(dirname "$0")" && pwd)"
REPORT_DIR="${ORBITA_REPORT_DIR:-/reports/checkpoints}"
mkdir -p "$REPORT_DIR"
export ORBITA_REPORT_DIR="$REPORT_DIR"
passed=0; failed=0
for p in P0 P1 P2 P3 P4 P5 P6 P7 P8; do
  if bash "$HERE/$p/check.sh"; then passed=$((passed + 1)); else failed=$((failed + 1)); fi
done
if python3 - "$REPORT_DIR" <<'PY'
import json, pathlib, sys
d = pathlib.Path(sys.argv[1])
names = ['P%d' % i for i in range(9)]
phases = {}
errs = []
for p in names:
    f = d / (p + '.json')
    if not f.is_file():
        errs.append(p + ': missing JSON')
        continue
    x = json.loads(f.read_text(encoding='utf-8'))
    phases[p] = x
    if not x.get('ok'): errs.append(p + ': ok=false')
for i, p in enumerate(names):
    x = phases.get(p)
    if not x: continue
    for dep in x.get('depends_on', []):
        if dep not in phases:
            errs.append(p + ': missing dep ' + dep); continue
        if x.get('dep_fingerprints', {}).get(dep) != phases[dep].get('fingerprint'):
            errs.append(p + ': stale fingerprint for ' + dep)
    if i > 0 and x.get('prev_fingerprint') != phases[names[i-1]].get('fingerprint'):
        errs.append(p + ': prev_fingerprint does not match ' + names[i-1])
if len(phases) == 9 and all(phases[p].get('ok') for p in names):
    pass
else:
    errs.append('not all phases green')
for e in errs:
    print('DEPS INVALID ' + e)
print('DEPS %s phases=%d' % ('VALID' if not errs else 'INVALID', len(phases)))
sys.exit(0 if not errs else 1)
PY
then deps=valid; else deps=invalid; fi
if [ "$failed" -eq 0 ] && [ "$passed" -eq 9 ] && [ "$deps" = valid ]; then
  echo "PHASES PASS 9/9 deps=valid"
  exit 0
else
  echo "PHASES FAIL passed=$passed/9 deps=$deps failed=$failed"
  exit 1
fi
