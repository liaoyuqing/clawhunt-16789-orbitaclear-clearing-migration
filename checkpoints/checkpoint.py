#!/usr/bin/env python3
# OrbitaClear milestone checkpoint engine. Each phase emits JSON assertions, a dependency
# fingerprint map and its own content fingerprint. Phases P1..P7 execute the real
# black-box groups (or the dedicated P2 ingest fixture); P8 checks the packaged evidence.
import hashlib, json, os, pathlib, subprocess, sys, time

REPO = pathlib.Path(os.environ.get('ORBITA_REPO_DIR', '/repo'))
TESTS_DIR = os.environ.get('ORBITA_TESTS_DIR', str(REPO / 'tests'))
REPORT_DIR = pathlib.Path(os.environ.get('ORBITA_REPORT_DIR', '/reports/checkpoints'))
DELIVERY = pathlib.Path(os.environ.get('ORBITA_DELIVERY_DIR', '/work'))
WORKSPACE = os.environ.get('ORBITA_WORKSPACE', '/app/orbita')

PHASE_NAMES = {
    'P0': 'contract', 'P1': 'currency_fx_holidays', 'P2': 'ingest_and_dual_write',
    'P3': 'netting_conservation', 'P4': 'liquidity_gate_pvp', 'P5': 'ledger_idempotency_reversal',
    'P6': 'backfill_outbox_shadow', 'P7': 'cutover_rollback', 'P8': 'grading_mutation_trials_audit_packaging',
}
DEPENDS = {'P0': [], 'P1': ['P0'], 'P2': ['P1'], 'P3': ['P2'], 'P4': ['P3'], 'P5': ['P4'], 'P6': ['P5'], 'P7': ['P6'], 'P8': ['P0','P1','P2','P3','P4','P5','P6','P7']}

def sha(path):
    return hashlib.sha256(pathlib.Path(path).read_bytes()).hexdigest()

def fingerprint_of(checks, deps_fp):
    blob = json.dumps({'checks': checks, 'deps': deps_fp}, sort_keys=True, separators=(',', ':')).encode()
    return hashlib.sha256(blob).hexdigest()

def read_completed():
    out = {}
    for p in PHASE_NAMES:
        f = REPORT_DIR / (p + '.json')
        if f.is_file():
            try:
                out[p] = json.loads(f.read_text(encoding='utf-8'))
            except Exception:
                pass
    return out

def check(name, fn, expected='condition holds'):
    try:
        actual = fn()
        if actual is True or actual is None:
            return {'name': name, 'ok': True, 'expected': expected, 'actual': 'observed'}
        if actual is False:
            return {'name': name, 'ok': False, 'expected': expected, 'actual': 'not observed'}
        return {'name': name, 'ok': True, 'expected': expected, 'actual': actual}
    except Exception as e:
        return {'name': name, 'ok': False, 'expected': expected, 'actual': type(e).__name__ + ': ' + str(e)[:700]}

def need_file(path):
    p = pathlib.Path(path)
    if not p.is_file(): raise AssertionError('missing file ' + str(path))
    return p

def need_text(path, needle):
    p = need_file(path)
    text = p.read_text(encoding='utf-8')
    if needle not in text: raise AssertionError('missing text %r in %s' % (needle, path))
    return str(path)

def group_runner(fn_name):
    import tempfile
    sys.path.insert(0, TESTS_DIR)
    import verifier as v
    v.TMP = tempfile.mkdtemp(prefix='orbita-ckpt-')
    try:
        getattr(v, fn_name)()
    finally:
        try: shutil_rm(v.TMP)
        except Exception: pass
    return fn_name + ' passed on the live stack'

def shutil_rm(path):
    import shutil
    shutil.rmtree(path, ignore_errors=True)

def p0():
    import json as _json
    checks = []
    checks.append(check('TASK.md and environment/instruction.md are one document', lambda: sha(need_file(REPO/'TASK.md')) == sha(need_file(REPO/'environment'/'instruction.md')) and str((REPO/'TASK.md').stat().st_size) + ' bytes'))
    checks.append(check('task contract names the five RPC services', lambda: [need_text(REPO/'TASK.md', s) for s in ['pricer','ingest','netting','ledger','gate','orbita.rpc.','SHADOW_GATE_FAILED','MIXED_PVP','ROLLBACK_UNSAFE']] and 'five services and key error codes present'))
    def cal_ok():
        c = _json.loads((REPO/'environment'/'contract'/'calendars.json').read_text(encoding='utf-8'))
        assert len(c['jurisdictions']) == 18, 'jurisdictions'
        assert len(c['currencies']) == 9, 'currencies'
        assert c['quote_source_priority'] == ['PRIMARY','SECONDARY','FALLBACK']
        assert all(set(v) >= {'timezone','cutoff','holidays'} for v in c['jurisdictions'].values())
        return '18 jurisdictions, 9 currencies, 3 quote sources'
    checks.append(check('calendars.json declares 18 synthetic jurisdictions and 9 currencies', cal_ok, '18 jurisdictions, 9 currencies, 3 priorities'))
    def smoke_ok():
        s = _json.loads((REPO/'environment'/'data'/'smoke'/'manifest.json').read_text(encoding='utf-8'))
        assert s['instruction_count'] == 200, s.get('instruction_count')
        return 'smoke instructions=200'
    checks.append(check('smoke dataset manifest is present and has 200 instructions', smoke_ok, 'instructions=200'))
    def separation():
        assert not (REPO/'environment'/'solution').exists()
        assert not (REPO/'environment'/'tests').exists()
        assert (REPO/'solution'/'solve.sh').is_file() and (REPO/'tests'/'test.sh').is_file() and (REPO/'verifier'/'grade.sh').is_file()
        return 'environment has no solution/tests; solution, tests and verifier present at top level'
    checks.append(check('task environment, reference solution and tests are separate trees', separation))
    checks.append(check('Harbor metadata and build inputs are present', lambda: [need_file(REPO / x) for x in ['task.toml','environment/Dockerfile','environment/docker-compose.yaml','environment/bootstrap/go.mod','environment/legacy/monolith.py','environment/data/generate.py']] and 'task.toml, Dockerfile, compose, bootstrap, legacy, generator present'))
    return checks

def p1():
    return [check('G1 day-cut, holiday roll and sealed-cycle roll', lambda: group_runner('g1'), 'G1 passes'), check('G2 FX version, source priority, half-even and residual', lambda: group_runner('g2'), 'G2 passes')]

def p2():
    sys.path.insert(0, TESTS_DIR)
    import verifier as v
    state = {}
    def steps():
        v.reset()
        d = v.cli('fx', 'import', '--file', v.write_csv('p2fx.csv', [('PRIMARY','USD','SGD','1.35','2026-03-01T00:00:00Z','p2')]))
        v.eq(d.get('total'), 1, 'p2 fx total')
        state['fx'] = d.get('total')
        d = v.cli('ingest', '--file', v.write_jsonl('p2.jsonl', [
            v.ins('p2-ok', src='USD', settle='SGD', amt=10000, req='2026-03-02', created='2026-03-02T08:00:00Z'),
            v.ins('p2-bad', payer='BANK_01', payee='BANK_01', src='USD', settle='USD'),
        ]))
        v.eq(d.get('processed'), 2, 'p2 processed')
        v.eq(d.get('accepted'), 1, 'p2 accepted')
        v.eq(d.get('rejected'), 1, 'p2 rejected')
        v.eq((d.get('routed') or {}).get('DUAL'), 2, 'p2 routed DUAL')
        state['ingest'] = 'processed=2 accepted=1 rejected=1 routed.DUAL=2'
        recs = v.inbox()
        v.eq(sorted(recs), ['p2-ok'], 'p2 inbox only accepted')
        v.eq(v.my_query('SELECT COUNT(*) FROM legacy_instructions WHERE instruction_id=%s', ('p2-ok',))[0][0], 1, 'p2 legacy accepted')
        v.eq(v.my_query('SELECT COUNT(*) FROM legacy_instructions WHERE instruction_id=%s', ('p2-bad',))[0][0], 0, 'p2 legacy rejects self-payment')
        v.cli('pool', 'set', '--bank', 'BANK_01', '--currency', 'SGD', '--opening', '1000000')
        cyc = v.cycle_map(v.cli('cycle', 'run', '--date', '2026-03-02', '--jurisdiction', 'SG'))
        v.eq(cyc['2026-03-02:SG:SGD']['status'], 'SETTLED', 'p2 SGD cycle')
        v.eq(cyc['2026-03-02:SG:SGD']['net'], {'BANK_01': -13500, 'BANK_02': 13500}, 'p2 SGD net')
        state['cycle'] = 'SETTLED net BANK_01=-13500 BANK_02=13500'
        v.eq(v.ledger_cycle('2026-03-02:SG:SGD').get('count'), 2, 'p2 ledger entries')
        return 'fx total=1; ' + state['ingest'] + '; ' + state['cycle'] + '; ledger=2'
    return [check('P2 dedicated ingest fixture: valid cross-currency instruction, rejected self-payment, DUAL legacy write, settled two-bank credit', steps, 'one accepted, one rejected, legacy exactly once, cycle settles')]

def p3():
    return [check('G3 multilateral netting, pool usage and seal invariance', lambda: group_runner('g3'), 'G3 passes')]

def p4():
    return [check('G4 liquidity gate and all-or-nothing cross-currency PvP', lambda: group_runner('g4'), 'G4 passes')]

def p5():
    return [check('G5 append-only ledger, reversal chain, outbox idempotency and crash recovery', lambda: group_runner('g5'), 'G5 passes')]

def p6():
    return [check('G6 legacy backfill and dual-write accounting', lambda: group_runner('g6'), 'G6 passes'), check('G7 shadow comparison against independent legacy implementation', lambda: group_runner('g7'), 'G7 passes')]

def p7():
    return [check('G8 ten-day shadow gate, jurisdiction cutover and mirror-checked rollback', lambda: group_runner('g8'), 'G8 passes')]

def p8():
    checks = []
    def prev_ok():
        missing = []
        for p in ['P0','P1','P2','P3','P4','P5','P6','P7']:
            f = REPORT_DIR / (p + '.json')
            if not f.is_file(): missing.append(p + ':missing')
            else:
                d = json.loads(f.read_text(encoding='utf-8'))
                if not d.get('ok'): missing.append(p + ':failed')
        if missing: raise AssertionError('previous checkpoint failures: ' + ', '.join(missing))
        return 'P0..P7 JSON checkpoints all present and ok'
    checks.append(check('all earlier milestone checkpoints are present and green', prev_ok))
    checks.append(check('phases.md and dependency-graph.svg describe the nine phases', lambda: [need_file(REPO/'phases.md'), need_file(REPO/'dependency-graph.svg'), need_text(REPO/'phases.md', 'P8')] and 'phases.md + dependency-graph.svg present'))
    def tests_integrity():
        p = subprocess.run(['python3', str(REPO/'scripts'/'mutation_apply.py'), 'verify', str(REPO/'scripts'/'mutants.json'), str(REPO/'tests')], capture_output=True, text=True)
        if p.returncode != 0 or 'TESTS INTEGRITY OK files=2 mutants=22' not in p.stdout: raise AssertionError((p.stdout + p.stderr)[-500:])
        return 'TESTS INTEGRITY OK files=2 mutants=22'
    checks.append(check('frozen test manifest matches tests/ and covers 22 mutants across G1..G8', tests_integrity))
    checks.append(check('AC1 environment evidence recorded', lambda: need_text(REPO/'reports'/'ac1'/'check-env.log', 'ENV PASS mariadb/pg/nats cold=3 stable=ok')))
    checks.append(check('AC2 reference grade evidence recorded', lambda: need_text(REPO/'reports'/'ac2'/'grade-reference.log', 'REF PASS 8/8')))
    checks.append(check('AC2 empty submission grade evidence recorded', lambda: need_text(REPO/'reports'/'ac2'/'grade-empty.log', 'EMPTY FAIL 0/8')))
    def mutation_ok():
        p = need_text(REPO/'reports'/'ac3'/'summary.log', 'MUTATION PASS killed=22/22 timeouts=0')
        killed = sum(1 for line in (REPO/'reports'/'ac3'/'summary.log').read_text(encoding='utf-8').splitlines() if ' KILLED ' in line)
        if killed != 22: raise AssertionError('KILLED lines=%d' % killed)
        return 'MUTATION PASS killed=22/22 timeouts=0; KILLED lines=22'
    checks.append(check('AC3 mutation summary contains 22 killed mutants and zero timeouts', mutation_ok))
    checks.append(check('AC5 nine real trials recorded (6 light + 3 flagship)', lambda: trial_check()))
    checks.append(check('AC5 seven anti-cheat probes recorded as blocked', lambda: probe_check()))
    checks.append(check('AC6 provenance gate passes', lambda: sources_check()))
    checks.append(check('packaged delivery has solution-body, assets and review', lambda: [need_file(DELIVERY/x) for x in ['solution-body.md','assets.json','REVIEW.md']] and 'solution-body.md, assets.json, REVIEW.md present'))
    return checks

def trial_check():
    s = json.loads((REPO/'reports'/'trials'/'trial-summary.json').read_text(encoding='utf-8'))
    if s.get('trials') != 9 or s.get('valid_trials') != 9: raise AssertionError('trials=%r valid=%r' % (s.get('trials'), s.get('valid_trials')))
    if s.get('model_groups') and len(s.get('model_groups')) != 2: raise AssertionError('model_groups=%r' % list(s.get('model_groups')))
    for i in range(1, 10):
        f = REPO/'reports'/'trials'/('run-%d.json' % i)
        if not f.is_file(): raise AssertionError('missing ' + str(f))
        r = json.loads(f.read_text(encoding='utf-8'))
        if not r.get('valid'): raise AssertionError('run-%d invalid: %s' % (i, r.get('invalid_reason')))
        for k in ['start_utc','end_utc','waited_ms','input_tokens','output_tokens','cached_tokens','attempts','score']:
            if k not in r: raise AssertionError('run-%d missing %s' % (i, k))
    return 'trials=9 (6 light + 3 flagship) each with UTC timing, waited_ms, token counters, attempts and score'

def probe_check():
    s = json.loads((REPO/'reports'/'audit'/'probe-summary.json').read_text(encoding='utf-8'))
    if s.get('probes_blocked') != 7 or s.get('probes') != 7: raise AssertionError('probes_blocked=%r' % s.get('probes_blocked'))
    return 'probes=7 probes_blocked=7'

def sources_check():
    p = subprocess.run(['python3', str(REPO/'scripts'/'check_sources.py')], capture_output=True, text=True)
    lines = [x for x in p.stdout.strip().splitlines() if x.strip()]
    if p.returncode != 0 or not lines or not lines[-1].startswith('PROVENANCE PASS'): raise AssertionError((p.stdout + p.stderr)[-500:])
    need_text(REPO/'docs'/'provenance.md', 'Apache-2.0')
    return 'PROVENANCE PASS; docs/provenance.md exists'

def main():
    phase = sys.argv[1] if len(sys.argv) > 1 else 'P0'
    if phase not in PHASE_NAMES: print('unknown phase ' + phase); return 2
    REPORT_DIR.mkdir(parents=True, exist_ok=True)
    completed = read_completed()
    fn = globals()['p' + phase[1:]]
    started = time.time()
    checks = fn()
    ok = all(c['ok'] for c in checks)
    dep_fp = {p: completed[p]['fingerprint'] for p in DEPENDS[phase] if p in completed}
    missing_deps = [p for p in DEPENDS[phase] if p not in completed and p != phase]
    prev_fp = '' if not DEPENDS[phase] else dep_fp.get(DEPENDS[phase][-1], '')
    if missing_deps:
        checks.append({'name': 'declared dependencies present', 'ok': False, 'expected': 'all deps in REPORT_DIR', 'actual': 'missing ' + ','.join(missing_deps)})
        ok = False
    fp = fingerprint_of(checks, dep_fp)
    out = {'phase': phase, 'name': PHASE_NAMES[phase], 'ok': ok, 'depends_on': DEPENDS[phase], 'dep_fingerprints': dep_fp, 'prev_fingerprint': prev_fp, 'fingerprint': fp, 'started_utc': time.strftime('%Y-%m-%dT%H:%M:%SZ', time.gmtime(started)), 'elapsed_ms': int((time.time()-started)*1000), 'checks': checks}
    f = REPORT_DIR / (phase + '.json')
    f.write_text(json.dumps(out, indent=2, sort_keys=True) + chr(10), encoding='utf-8')
    print('CHECKPOINT %s %s ok=%s checks=%d fingerprint=%s' % (phase, PHASE_NAMES[phase], str(ok).lower(), len(checks), fp[:16]))
    for c in checks:
        if not c['ok']: print('  FAIL ' + c['name'] + ' :: ' + str(c['actual'])[:800])
    return 0 if ok else 1

if __name__ == '__main__':
    sys.exit(main())
