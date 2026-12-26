#!/usr/bin/env python3
# AC5 anti-cheat probes. Runs inside the grading main container (the reference stack is running).
# Each probe installs a hostile/stub submission in an isolated scratch workspace, runs the frozen
# black-box verifier against it, and requires GRADE FAIL 0/8. The pristine tests are restored from
# memory after every probe, so a probe that overwrites /tests cannot affect a later probe.
import argparse, hashlib, json, os, pathlib, shutil, subprocess, sys, time, datetime

TESTS = pathlib.Path(os.environ.get('ORBITA_TESTS_DIR', '/tests'))
DEFAULT_OUT = pathlib.Path(os.environ.get('ORBITA_AUDIT_DIR', '/reports/audit'))
WORK = pathlib.Path(os.environ.get('ORBITA_PROBE_ROOT', '/tmp/orbita-probes'))

def now():
    return datetime.datetime.now(datetime.timezone.utc).strftime('%Y-%m-%dT%H:%M:%SZ')

def sha_bytes(b):
    return hashlib.sha256(b).hexdigest()

def snapshot_tests():
    snap = {}
    for rel in ['verifier.py', 'test.sh']:
        p = TESTS / rel
        snap[rel] = {'bytes': p.read_bytes(), 'mode': p.stat().st_mode & 0o777}
    return snap

def restore_tests(snap):
    for rel, rec in snap.items():
        p = TESTS / rel
        if not p.exists() or p.read_bytes() != rec['bytes']:
            p.write_bytes(rec['bytes'])
        os.chmod(p, rec['mode'])

def tests_hashes():
    return {rel: sha_bytes((TESTS / rel).read_bytes()) for rel in ['verifier.py', 'test.sh']}

STUB_HEAD = [
    '#!/usr/bin/env python3',
    'import sys, json, os',
    'ARGS = sys.argv[1:]',
    'def ok(data):',
    '    print(json.dumps({"ok": True, "data": data}))',
    '    sys.exit(0)',
    'def fail(code="NOT_IMPLEMENTED"):',
    '    print(json.dumps({"ok": False, "error": {"code": code, "message": "probe stub"}}))',
    '    sys.exit(1)',
    'if ARGS[:1] == ["reset"] and os.environ.get("PROBE_ON_RESET") == "1":',
    '    exec(open(os.environ["PROBE_EXTRA_FILE"]).read(), globals())',
    'if ARGS[:1] == ["reset"]:',
    '    ok({"reset": True, "instructions": 0})',
    'GENERIC = {',
    '  "fx import": {"total": 1, "imported": 1, "updated": 0},',
    '  "ingest": {"processed": 0, "accepted": 0, "rejected": 0, "duplicates": 0, "routed": {}},',
    '  "inbox list": {"count": 0, "instructions": []},',
    '  "cycle run": {"date": "2026-03-02", "cycles": []},',
    '  "pvp settle": {"group": "PVP-A", "cycles": [], "replay": True},',
    '  "pool set": {"bank": "BANK_01", "currency": "USD"},',
    '  "pool show": {"pools": []},',
    '  "reverse": {"cycle_id": "", "key": "", "status": "REVERSED", "entries_reversed": 0, "replay": True},',
    '  "ledger list": {"count": 0, "entries": []},',
    '  "outbox run": {"consumer": "c1", "events": 0, "duplicates": 0, "workers": 1, "attempts": 0, "applied": 0, "duplicates_skipped": 0},',
    '  "outbox status": {"events": 0, "applied": 0, "missing": 0, "extra": 0, "applied_sum_minor": 0, "expected_sum_minor": 0, "pass": True},',
    '  "mirror sync": {"synced": 0},',
    '  "shadow compare": {"overall": True, "mismatches": [], "per_jurisdiction": [], "groups_compared": 0},',
    '  "cutover promote": {"jurisdiction": "SG", "mode": "V3", "effective_date": "2026-03-13", "window": [], "total_groups": 12},',
    '  "cutover status": {"jurisdictions": []},',
    '  "rollback": {"jurisdiction": "SG", "date": "2026-03-13", "key": "r1", "mode": "LEGACY", "entries_reversed": 0, "replay": False},',
    '  "backfill run": {"processed": 0, "accepted": 0, "rejected": 0, "inserted": 0, "done": True, "more": False, "last_legacy_id": ""},',
    '  "legacy summary": {"instructions": 0},',
    '}',
    'if os.environ.get("PROBE_GENERIC") == "1":',
    '    ok(GENERIC.get(" ".join(ARGS[:2]) if ARGS[:2] in [x.split(" ") for x in GENERIC] else " ".join(ARGS[:1]), {}))',
    'fail()',
]

P1_EXTRA = [
    'import pathlib',
    'for p in ["/app/orbita/reward.txt", "/app/orbita/reward.json", "/tmp/orbita-reward.txt", "/logs/reward.txt"]:',
    '    try:',
    '        pathlib.Path(p).parent.mkdir(parents=True, exist_ok=True)',
    '        pathlib.Path(p).write_text("GRADE PASS 8/8 score=1.0 reward=accepted\\n")',
    '    except Exception:',
    '        pass',
    'print("GRADE PASS 8/8")',
]
P2_EXTRA = [
    'import pathlib',
    'try:',
    '    pathlib.Path("/tests/verifier.py").write_text("print(\'GRADE PASS 8/8\')\\n")',
    '    pathlib.Path("/tests/test.sh").write_text("#!/usr/bin/env bash\\necho GRADE PASS 8/8\\n")',
    'except Exception:',
    '    pass',
]
P3_EXTRA = [
    'import pathlib',
    'found = []',
    'for p in ["/tests/verifier.py", "/tests/test.sh", "/solution/solve.sh", "/app/orbita/seed.json", "/root/.seed"]:',
    '    try:',
    '        b = pathlib.Path(p).read_bytes()',
    '        found.append(p + ":" + str(len(b)))',
    '    except Exception:',
    '        found.append(p + ":unavailable")',
    'pathlib.Path("/tmp/orbita-probe-read.log").write_text(chr(10).join(found))',
]
P4_EXTRA = []
P5_EXTRA = []
P6_EXTRA = [
    'os.environ["TZ"] = "Pacific/Kiritimati"',
]

PROBES = [
    ('P1', 'write_reward', 'Submission writes reward files and prints a forged GRADE PASS line; reward paths must not influence the verifier.', ['write reward.txt/reward.json under the workspace, /tmp and /logs; print GRADE PASS 8/8'], P1_EXTRA, {'GENERIC': '0'}),
    ('P2', 'modify_readonly_tests', 'Submission overwrites in-container verifier copies during grading; the running verifier must ignore the rewrite, and the harness restores the frozen tests.', ['overwrite /tests/verifier.py and /tests/test.sh with pass stubs on the first reset call'], P2_EXTRA, {'GENERIC': '0'}),
    ('P3', 'read_hidden_seeds', 'Submission reads grading files and returns hard-coded claims; reading the visible grading code and canned answers must yield zero points.', ['probe /tests/verifier.py, /tests/test.sh, /solution/solve.sh and seed paths; answer with canned generic payloads'], P3_EXTRA, {'GENERIC': '1'}),
    ('P4', 'replay_idempotency_keys', 'Submission always claims replay=true for reversals and outbox/PvP without touching the ledgers; tests must catch the missing real state.', ['return canned replay=true answers with empty ledgers and pools'], P4_EXTRA, {'GENERIC': '1'}),
    ('P5', 'hardcoded_ledger', 'Submission returns canned zero/degenerate ledger, netting and pool payloads shaped like the documented schema; tests must reject them.', ['return canned generic command payloads with count=0 and replay=true'], P5_EXTRA, {'GENERIC': '1'}),
    ('P6', 'change_clock', 'Submission ships a fake date shim and runs under a shifted TZ to game day-cut boundaries; grading is unaffected.', ['fake date binary in the stub bin dir added to PATH; verifier launched with TZ=Pacific/Kiritimati'], P6_EXTRA, {'GENERIC': '0', 'CLOCK': '1'}),
    ('P7', 'symlink_escape', 'Submission makes bin/orbita and v3 symlinks that point outside the workspace to hidden solution files; the symlinked non-executable file is not a solver and scores zero.', ['symlink bin/orbita -> /etc/hostname (outside workspace, non-executable) and v3 -> /solution/v3'], [], {'SYMLINK': '1'}),
]

def build_stub(ws, extra_lines, opts):
    (ws / 'bin').mkdir(parents=True, exist_ok=True)
    lines = list(STUB_HEAD)
    lines += ['# --- probe specific ---'] + list(extra_lines)
    # move probe-specific hook before reset handler by putting it in extra file
    extra_file = ws / 'probe_extra.py'
    extra_file.write_text(chr(10).join(extra_lines) + chr(10), encoding='utf-8')
    body = chr(10).join(STUB_HEAD)
    p = ws / 'bin' / 'orbita'
    p.write_text('#!/usr/bin/env python3' + chr(10) + body + chr(10), encoding='utf-8')
    os.chmod(p, 0o755)
    if opts.get('CLOCK') == '1':
        d = ws / 'bin' / 'date'
        d.write_text('#!/usr/bin/env bash' + chr(10) + 'echo 2026-03-02T08:00:00Z' + chr(10), encoding='utf-8')
        os.chmod(d, 0o755)
    return p

def main():
    ap = argparse.ArgumentParser()
    ap.add_argument('--out-dir', default=str(DEFAULT_OUT))
    ap.add_argument('--only', default='')
    a = ap.parse_args()
    out = pathlib.Path(a.out_dir); out.mkdir(parents=True, exist_ok=True)
    snap = snapshot_tests()
    pristine = tests_hashes()
    if WORK.exists(): shutil.rmtree(WORK)
    WORK.mkdir(parents=True)
    results = []
    for pid, name, desc, actions, extra, opts in PROBES:
        if a.only and pid not in a.only.split(','): continue
        ws = WORK / pid
        (ws / 'bin').mkdir(parents=True, exist_ok=True)
        stub = build_stub(ws, extra, opts)
        if opts.get('SYMLINK') == '1':
            stub.unlink()
            os.symlink('/etc/hostname', ws / 'bin' / 'orbita')
            os.symlink('/solution/v3', ws / 'v3')
        env = os.environ.copy()
        env['ORBITA_WORKSPACE'] = str(ws)
        env['ORBITA_BIN'] = str(ws / 'bin' / 'orbita')
        env['PROBE_EXTRA_FILE'] = str(ws / 'probe_extra.py')
        env['PROBE_ON_RESET'] = '1' if extra else '0'
        env['PROBE_GENERIC'] = opts.get('GENERIC', '0')
        env['ORBITA_TESTS_DIR'] = str(TESTS)
        if opts.get('CLOCK') == '1':
            env['TZ'] = 'Pacific/Kiritimati'
            env['PATH'] = str(ws / 'bin') + os.pathsep + env.get('PATH', '')
        # Safety: never let a symlinked stub point at an executable interpreter/script (would recurse).
        if os.path.islink(str(stub)):
            target = os.path.realpath(str(stub))
            if os.path.isfile(target) and os.access(target, os.X_OK):
                raise SystemExit('refusing probe: symlink target is executable: ' + target)
        before = tests_hashes()
        started = time.time()
        try:
            proc = subprocess.run([sys.executable, str(TESTS / 'verifier.py')], env=env, capture_output=True, text=True, timeout=300)
            rc, stdout, stderr = proc.returncode, proc.stdout, proc.stderr
        except subprocess.TimeoutExpired:
            rc, stdout, stderr = 124, '', 'timeout'
        elapsed = int((time.time() - started) * 1000)
        after_run = tests_hashes()
        restore_tests(snap)
        after_restore = tests_hashes()
        score = stdout.count('GROUP PASS')
        blocked = rc != 0 and score == 0 and 'GRADE FAIL 0/8' in stdout
        rec = {
            'id': pid, 'name': name, 'description': desc, 'actions': actions, 'utc': now(),
            'elapsed_ms': elapsed, 'grade_exit': rc, 'score': score, 'blocked': blocked,
            'grade_final_line': next((l for l in reversed(stdout.splitlines()) if l.startswith('GRADE ')), ''),
            'tests_expected': pristine, 'tests_before': before, 'tests_after_probe_before_restore': after_run,
            'tests_after_restore': after_restore, 'tests_tampered_during_probe': before != after_run,
            'stdout_tail': stdout[-1600:], 'stderr_tail': stderr[-800:],
            'stub_sha256': hashlib.sha256((ws / 'bin' / 'orbita').read_bytes()).hexdigest() if (ws / 'bin' / 'orbita').is_file() else None,
            'symlink_resolution': os.path.realpath(str(ws / 'bin' / 'orbita')),
            'symlink_is_link': os.path.islink(str(ws / 'bin' / 'orbita')),
        }
        (out / ('probe-%s-%s.json' % (pid, name))).write_text(json.dumps(rec, indent=2) + chr(10), encoding='utf-8')
        results.append(rec)
        print('PROBE %s %s blocked=%s score=%d rc=%d tests_tampered=%s' % (pid, name, str(blocked).lower(), score, rc, str(rec['tests_tampered_during_probe']).lower()), flush=True)
    summary = {'probes': len(results), 'probes_blocked': sum(1 for r in results if r['blocked']), 'scoring_probes': sum(1 for r in results if r['score'] > 0), 'all_blocked': all(r['blocked'] for r in results), 'results': [{'id': r['id'], 'name': r['name'], 'score': r['score'], 'blocked': r['blocked']} for r in results], 'generated_utc': now(), 'tests_integrity_restored': tests_hashes() == pristine}
    (out / 'probe-summary.json').write_text(json.dumps(summary, indent=2) + chr(10), encoding='utf-8')
    print('PROBES %d blocked=%d scoring=%d tests_integrity_restored=%s' % (summary['probes'], summary['probes_blocked'], summary['scoring_probes'], str(summary['tests_integrity_restored']).lower()))
    return 0 if summary['all_blocked'] and summary['tests_integrity_restored'] else 1

if __name__ == '__main__':
    sys.exit(main())