#!/usr/bin/env python3
# Grade one real trial run, or aggregate summaries. Runs inside the delivery host (Windows/Linux)
# with Docker available. Never edits the trial agent's submission files.
import argparse, datetime, hashlib, json, os, pathlib, re, subprocess, sys, time

HERE = pathlib.Path(__file__).resolve().parent
REPO = HERE.parent
DELIVERY = REPO.parent
TRIALS = DELIVERY / 'trials'
RUNS = 9
FLAGSHIP_RUNS = (7, 8, 9)

def manifest_for(n):
    # runs 1..6 use the original light-model manifest; runs 7..9 were seeded from the same
    # initial state and frozen in their own manifest by the coordinator.
    return TRIALS / ('initial-manifest-flagship.json' if n in FLAGSHIP_RUNS else 'initial-manifest.json')

def now():
    return datetime.datetime.now(datetime.timezone.utc).strftime('%Y-%m-%dT%H:%M:%SZ')

def sha(p):
    h = hashlib.sha256()
    with open(p, 'rb') as fh:
        for c in iter(lambda: fh.read(65536), b''):
            h.update(c)
    return h.hexdigest()

def run_cmd(args, timeout=1800, capture=True):
    p = subprocess.run(args, capture_output=True, text=True, timeout=timeout)
    return p.returncode, (p.stdout or '') + (p.stderr or '')

def validate_initial(n):
    repo = TRIALS / ('run-%d' % n) / 'repo'
    manifest_path = manifest_for(n)
    errs = []
    if not manifest_path.is_file(): return [manifest_path.name + ' missing']
    manifest = json.loads(manifest_path.read_text(encoding='utf-8'))
    prefix = 'run-%d/' % n
    expected = {k[len(prefix):]: v for k, v in manifest.items() if k.startswith(prefix)}
    for rel, want in expected.items():
        p = repo / rel
        if not p.is_file():
            errs.append('initial file missing: ' + rel); continue
        if sha(p) != want:
            errs.append('initial file modified: ' + rel)
    protected = ['legacy', 'contract', 'data', 'bootstrap']
    allowed = set(expected)
    for d in protected:
        base = repo / d
        if base.is_dir():
            for p in base.rglob('*'):
                if '__pycache__' in p.relative_to(repo).parts or p.suffix in ('.pyc', '.pyo'):
                    continue  # interpreter bytecode cache; not part of the delivered source
                if p.is_file() or p.is_symlink():
                    rel = p.relative_to(repo).as_posix()
                    if rel not in allowed:
                        errs.append('unexpected file added under protected dir: ' + rel)
    return errs

def parse_meta(repo):
    p = repo / 'TRIAL-META.json'
    if not p.is_file(): return None
    try:
        d = json.loads(p.read_text(encoding='utf-8'))
        return d if isinstance(d, dict) else None
    except Exception:
        return None

def grade(n):
    run_dir = TRIALS / ('run-%d' % n)
    repo = run_dir / 'repo'
    reports = run_dir / 'reports'
    reports.mkdir(parents=True, exist_ok=True)
    out = {'run': n, 'repo': str(repo), 'graded_utc': now(), 'grade_started_utc': now()}
    init_errs = validate_initial(n)
    session_file = repo / 'TRIAL-SESSION.txt'
    worklog = repo / 'TRIAL-WORKLOG.md'
    meta = parse_meta(repo)
    session_id = session_file.read_text(encoding='utf-8').strip() if session_file.is_file() else ''
    out['session_id'] = session_id
    out['worklog_present'] = worklog.is_file() and worklog.stat().st_size > 100
    out['meta_present'] = meta is not None
    invalid = []
    if init_errs: invalid.extend(init_errs)
    if not session_id: invalid.append('TRIAL-SESSION.txt missing or empty')
    if not out['worklog_present']: invalid.append('TRIAL-WORKLOG.md missing or too short')
    if meta is None: invalid.append('TRIAL-META.json missing or not a JSON object')
    out['initial_state_errors'] = init_errs
    model = 'unknown'
    counters = {'start_utc': None, 'end_utc': None, 'waited_ms': None, 'input_tokens': None, 'output_tokens': None, 'cached_tokens': None, 'turns': None, 'wall_minutes': None}
    if meta:
        model = str(meta.get('model') or 'unknown')
        counters = {
            'start_utc': meta.get('start_utc'), 'end_utc': meta.get('end_utc'),
            'waited_ms': meta.get('tool_wait_ms'), 'input_tokens': meta.get('input_tokens'),
            'output_tokens': meta.get('output_tokens'), 'cached_tokens': meta.get('cached_tokens'),
            'turns': meta.get('turns'), 'wall_minutes': meta.get('wall_minutes'),
        }
        if meta.get('run') not in (n, str(n)):
            invalid.append('TRIAL-META.json run field does not match run-%d' % n)
        out['token_note'] = meta.get('token_note', '')
        out['meta'] = meta
    out['model'] = model
    out.update(counters)
    out['attempts'] = 1

    # score even if records are missing, but mark invalid; a missing binary scores 0 naturally.
    proj = 'orbita-trial-%d' % n
    compose = ['docker', 'compose', '-p', proj, '-f', str(repo / 'docker-compose.trial.yaml')]
    try:
        run_cmd(compose + ['down', '-v', '--remove-orphans'], timeout=300)
        rc, log = run_cmd(compose + ['up', '-d', '--wait'], timeout=600)
        if rc != 0:
            invalid.append('trial stack failed to start')
            out['score'] = 0; out['passed_groups'] = []; out['grade_output_tail'] = log[-2000:]
        else:
            main = 'orbita-trial-%d-main' % n
            run_cmd(['docker', 'cp', str(REPO / 'tests') + '/.', main + ':/tests'], timeout=120)
            grade_log = reports / ('grade-%d.log' % n)
            g_rc, g_out = run_cmd(['docker', 'exec', '-w', '/app/orbita', main, 'bash', '/tests/test.sh'], timeout=1800)
            grade_log.write_text(g_out, encoding='utf-8')
            passed = re.findall(r'^GROUP PASS (G\d [^\r\n]+)', g_out, re.M)
            out['score'] = len(passed)
            out['passed_groups'] = passed
            out['grade_exit'] = g_rc
            out['grader_final_line'] = next((l for l in reversed(g_out.splitlines()) if l.startswith('GRADE ')), '')
            out['grade_log'] = str(grade_log)
    except Exception as e:
        invalid.append('grading error: %s: %s' % (type(e).__name__, e))
        out.setdefault('score', 0)
    finally:
        try: run_cmd(compose + ['down', '-v', '--remove-orphans'], timeout=300)
        except Exception: pass
    out['grade_finished_utc'] = now()
    out['valid'] = not invalid
    out['invalid_reason'] = '; '.join(invalid) if invalid else ''
    # evidence: hashes of the submitted artifacts
    artifacts = {}
    for rel in ['v3/start-services.sh', 'v3/stop-services.sh', 'bin/orbita', 'bin/orbita-svc', 'TRIAL-WORKLOG.md', 'TRIAL-META.json', 'TRIAL-SESSION.txt']:
        p = repo / rel
        if p.is_file(): artifacts[rel] = {'bytes': p.stat().st_size, 'sha256': sha(p)}
    out['artifacts'] = artifacts
    d = REPORTS_TRIALS()
    d.mkdir(parents=True, exist_ok=True)
    (d / ('run-%d.json' % n)).write_text(json.dumps(out, indent=2, ensure_ascii=False) + chr(10), encoding='utf-8')
    return out

def REPORTS_TRIALS():
    return REPO / 'reports' / 'trials'

def make_model_groups(records):
    out = {}
    for r in records:
        m = str(r.get('model') or 'unknown')
        g = out.setdefault(m, {'model': m, 'runs': [], 'trials': 0, 'scores': {}, 'total_wall_seconds': 0.0,
                               'total_turns': 0, 'total_input_tokens': 0, 'total_output_tokens': 0, 'total_cached_tokens': 0})
        g['runs'].append('run-%d' % r['run'])
        g['trials'] += 1
        g['scores']['run-%d' % r['run']] = r.get('score')
        g['total_wall_seconds'] = round(g['total_wall_seconds'] + (r.get('wall_seconds') or 0), 3)
        g['total_turns'] += r.get('turns') or 0
        g['total_input_tokens'] += r.get('input_tokens') or 0
        g['total_output_tokens'] += r.get('output_tokens') or 0
        g['total_cached_tokens'] += r.get('cached_tokens') or 0
    return out

def summary():
    d = REPORTS_TRIALS()
    records = []
    for n in range(1, RUNS + 1):
        f = d / ('run-%d.json' % n)
        if not f.is_file():
            print('TRIAL SUMMARY FAIL missing ' + f.name)
            return 1
        records.append(json.loads(f.read_text(encoding='utf-8')))
    models = sorted(set(r.get('model', 'unknown') for r in records))
    invalid = [r['run'] for r in records if not r.get('valid')]
    s = {
        'trials': len(records), 'valid_trials': len(records) - len(invalid), 'invalid_runs': invalid,
        'scores': {('run-%d' % r['run']): r.get('score') for r in records},
        'scores_list': [r.get('score') for r in records],
        'models': models, 'model': models[0] if len(models) == 1 else models,
        'total_waited_ms': sum((r.get('waited_ms') or 0) for r in records),
        'total_wall_minutes': sum((r.get('wall_minutes') or 0) for r in records),
        'total_input_tokens': sum((r.get('input_tokens') or 0) for r in records),
        'total_output_tokens': sum((r.get('output_tokens') or 0) for r in records),
        'total_cached_tokens': sum((r.get('cached_tokens') or 0) for r in records),
        'total_turns': sum((r.get('turns') or 0) for r in records),
        'total_tokens': sum((r.get('total_tokens') or 0) for r in records),
        'total_wall_seconds': round(sum((r.get('wall_seconds') or 0) for r in records), 3),
        'token_counters_available': all(r.get('input_tokens') is not None for r in records),
        'metrics_source': 'lead extraction from DSH parent session logs for all 9 trials; trial harness did not expose usage (TRIAL-META tokens are null)',
        'proposal_alignment': 'proposal: flagship x3 + light x3; delivered: 3 flagship trials (run-7..9, MiniMax M4 via opencode1010/minimax-m4) + 6 light trials (run-1..6, deepseek-v4.1-flash-eco-1214) = 9 isolated trials, a superset of the proposed design',
        'model_groups': make_model_groups(records),
        'generated_utc': now(),
    }
    (d / 'trial-summary.json').write_text(json.dumps(s, indent=2) + chr(10), encoding='utf-8')
    print('TRIALS %d valid=%d scores=%s models=%s' % (len(records), s['valid_trials'], ','.join(str(x) for x in s['scores_list']), ';'.join(models)))
    return 0 if not invalid else 1

def merge_metrics(metrics_path):
    """Merge lead-extracted parent-session metrics into run-N.json and sanitize host paths.
    The trial agents' own TRIAL-META.json stays untouched in the trial workspace; it is kept
    here as meta_self_reported (approximate, tokens null) and superseded by measured counters."""
    metrics = json.loads(pathlib.Path(metrics_path).read_text(encoding='utf-8'))
    msha = sha(pathlib.Path(metrics_path))
    note = ('Trial harness did not expose per-trial usage to the trial agent (TRIAL-META.json token fields are null). '
            'Counters below were extracted by lead from DSH parent-session logs (session.v4.jsonl.zstd) and summed over '
            'assistant/message usage; total_tokens = input + output + cached. tool_wait_ms sums top-level run_code tool call '
            'durations. Self-reported wall/turns/tool_wait in TRIAL-META.json are approximate estimates and are preserved under meta_self_reported.')
    d = REPORTS_TRIALS()
    d.mkdir(parents=True, exist_ok=True)
    for n in range(1, RUNS + 1):
        src = d / ('run-%d.json' % n)
        r = json.loads(src.read_text(encoding='utf-8'))
        m = metrics['runs']['run-%d' % n]
        assert m.get('run') == n, 'metrics run mismatch for run-%d' % n
        raw_sid = r.get('session_id') or m.get('session_id') or ''
        if raw_sid and raw_sid != m.get('session_id'):
            raise AssertionError('run-%d metrics session does not match graded session' % n)
        r['repo'] = 'trials/run-%d/repo (external trial workspace, outside this repository)' % n
        r['grade_log'] = 'reports/trials/grade-%d.log' % n
        r['session_id_sha256'] = hashlib.sha256(raw_sid.encode('utf-8')).hexdigest() if raw_sid else None
        r['session_id_note'] = 'raw DSH_SESSION_ID remains only in the trial workspace TRIAL-SESSION.txt; publication uses this SHA-256'
        r.pop('session_id', None)
        r['model'] = m['model']
        r['start_utc'] = m['start_utc']
        r['end_utc'] = m['end_utc']
        r['wall_seconds'] = m['wall_seconds']
        r['wall_minutes'] = m['wall_minutes']
        r['waited_ms'] = m['tool_wait_ms']
        r['tool_wait_ms'] = m['tool_wait_ms']
        r['turns'] = m['model_turns']
        r['input_tokens'] = m['input_tokens']
        r['output_tokens'] = m['output_tokens']
        r['cached_tokens'] = m['cached_tokens']
        r['total_tokens'] = m['total_tokens']
        r['tokens_per_second'] = round(m['total_tokens'] / m['wall_seconds'], 1) if m['wall_seconds'] else None
        r['tool_calls_counted'] = m.get('tool_calls_counted')
        r['tool_breakdown'] = m.get('tool_breakdown', {})
        r['session_complete'] = m.get('session_complete')
        r['token_note'] = note
        if 'meta' in r:
            r['meta_self_reported'] = r.pop('meta')
        r['metrics_source'] = {
            'extracted_by': 'lead from DSH parent session logs', 'source': 'session.v4.jsonl.zstd',
            'source_session_sha256': m.get('source_session_sha256'), 'metrics_generated_at': metrics.get('generated_at'),
            'metrics_file_sha256': msha, 'counters_canonical': True,
        }
        r['metrics_method'] = metrics.get('note', '')
        src.write_text(json.dumps(r, indent=2, ensure_ascii=False) + chr(10), encoding='utf-8')
    return summary()

def main():
    ap = argparse.ArgumentParser()
    ap.add_argument('--grade', type=int, help='grade trial run N')
    ap.add_argument('--summary', action='store_true')
    ap.add_argument('--merge-metrics', help='merge lead-extracted trial metrics JSON into run-N.json, sanitize paths, then summarize')
    a = ap.parse_args()
    if a.merge_metrics: return merge_metrics(a.merge_metrics)
    if a.grade:
        out = grade(a.grade)
        print('TRIAL run-%d valid=%s score=%d/8 models=%s' % (out['run'], str(out['valid']).lower(), out.get('score', 0), out.get('model')))
        if not out['valid']: print('INVALID ' + out['invalid_reason'])
        return 0
    if a.summary: return summary()
    ap.print_help(); return 2

if __name__ == '__main__':
    sys.exit(main())
