#!/usr/bin/env python3
# Host-side clean-clone verification for the OrbitaClear delivery (no Docker build required).
# Full Docker reproduction commands are in README.md and REVIEW.md.
import json, os, pathlib, shutil, subprocess, sys
ROOT = pathlib.Path(__file__).resolve().parent.parent
OK = True
def check(name, cond, detail=''):
    global OK
    print(('PASS ' if cond else 'FAIL ') + name + ((' ' + detail) if detail else ''))
    if not cond: OK = False
print('== 1. provenance and source hygiene')
p = subprocess.run([sys.executable, str(ROOT / 'scripts' / 'check_sources.py')], capture_output=True, text=True)
tail = [l for l in p.stdout.strip().splitlines() if l.strip()][-2:]
print('\n'.join(tail))
check('check_sources.py', p.returncode == 0 and tail and tail[-1] == 'PROVENANCE PASS')
print('== 2. task statement identity')
a = (ROOT / 'TASK.md').read_bytes(); b = (ROOT / 'environment' / 'instruction.md').read_bytes()
check('TASK.md == environment/instruction.md', a == b, 'bytes=%d' % len(a))
print('== 3. python syntax')
pys = ['tests/verifier.py','checkpoints/checkpoint.py','scripts/gen_provenance.py','scripts/check_sources.py','scripts/mutation_apply.py','scripts/probe_audit.py','scripts/trial_grade.py','scripts/clean_check.py','environment/data/generate.py','environment/legacy/monolith.py']
for rel in pys:
    compile((ROOT / rel).read_text(encoding='utf-8'), rel, 'exec')
check('python compile %d files (in memory, no bytecode cache)' % len(pys), True)
print('== 4. shell syntax')
bash = shutil.which('bash')
shells = ['solution/solve.sh','tests/test.sh','verifier/grade.sh','verifier/check_env.sh','scripts/mutation.sh','scripts/trial_audit.sh','checkpoints/run_all.sh'] + ['checkpoints/P%d/check.sh' % i for i in range(9)]
if bash and os.name != 'nt':
    good = True
    for rel in shells:
        q = subprocess.run([bash, '-n', str(ROOT / rel)], capture_output=True, text=True)
        if q.returncode != 0: good = False; print(q.stderr)
    check('bash -n %d scripts' % len(shells), good)
else:
    print('SKIP host bash syntax check (Windows WSL stub or no bash); shell entry points are exercised inside the task container via README quick start')
print('== 5. compose config')
docker = shutil.which('docker')
if docker:
    q = subprocess.run([docker, 'compose', '-f', str(ROOT / 'environment' / 'docker-compose.yaml'), 'config', '-q'], capture_output=True, text=True)
    check('docker compose config -q', q.returncode == 0, q.stderr.strip()[:200])
else:
    print('SKIP compose config: docker not on PATH')
print('== 6. inventory')
m = json.loads((ROOT / 'scripts' / 'mutants.json').read_text(encoding='utf-8'))
muts = m['mutants'] if isinstance(m, dict) else m
prov = json.loads((ROOT / 'docs' / 'provenance-files.json').read_text(encoding='utf-8'))
sbom = json.loads((ROOT / 'docs' / 'sbom.json').read_text(encoding='utf-8'))
print('mutants=%d provenance_files=%d sbom_components=%d' % (len(muts), len(prov['files']), len(sbom['components'])))
check('mutants == 22', len(muts) == 22)
print('CLEAN_CHECK PASS' if OK else 'CLEAN_CHECK FAIL')
sys.exit(0 if OK else 1)
