#!/usr/bin/env python3
# Verify file-level provenance: manifest freshness, license files, Apache-2.0 header, SBOM,
# synthetic-data-only markers, and forbidden secrets / absolute local paths / placeholder words.
import hashlib, json, pathlib, re, sys

ROOT = pathlib.Path(__file__).resolve().parent.parent

SECRET_PATTERNS = [
    r'(?:ghp|gho|cph)_[A-Za-z0-9]{20,}', r'github_pat_[A-Za-z0-9_]{20,}',
    r'Authorization:\s*Bearer\s+\S+', r'-----BEGIN [A-Z ]*PRIVATE KEY-----', r'AKIA[0-9A-Z]{16}',
]
LOCAL_PATH_PATTERNS = [r'E:\\AI', r'C:\\Users\\', r'E:/AI', r'127\.0\.0\.1', r'(?<![A-Za-z])localhost(?![A-Za-z])', r'\b10\.\d+\.\d+\.\d+\b', r'\b192\.168\.\d+\.\d+\b']
PLACEHOLDER_PATTERNS = [r'(?i)\bplaceholder\b', r'(?i)\bTODO\b', r'(?i)\bFIXME\b', r'(?i)\bxxx\b']
SCAN_REL = ['TASK.md', 'README.md', 'phases.md', 'docs/provenance.md', 'solution/solve.sh', 'tests', 'verifier', 'checkpoints', 'scripts', 'environment/legacy', 'environment/data/generate.py', 'environment/Dockerfile', 'environment/docker-compose.yaml', 'environment/contract', 'task.toml']

def sha(p):
    h = hashlib.sha256()
    with open(p, 'rb') as fh:
        for c in iter(lambda: fh.read(65536), b''):
            h.update(c)
    return h.hexdigest()

def errs_add(errs, msg):
    errs.append(msg)

def main():
    errs = []
    pj = ROOT / 'docs' / 'provenance-files.json'
    if not pj.is_file(): print('PROVENANCE FAIL docs/provenance-files.json missing'); return 1
    doc = json.loads(pj.read_text(encoding='utf-8'))
    files = doc.get('files', {})
    # 1. every non-excluded working-tree file is listed with a matching hash
    excl_top = {'reports', 'bin', '.git'}
    excl_parts = {'__pycache__', '.pytest_cache'}
    excl_rel = {'docs/provenance.md', 'docs/provenance-files.json'}
    actual = set()
    import os
    for base, dirs, fs in os.walk(ROOT):
        rel_base = pathlib.Path(base).relative_to(ROOT).as_posix()
        parts = [] if rel_base == '.' else rel_base.split('/')
        if parts and parts[0] in excl_top:
            dirs[:] = []; continue
        dirs[:] = [d for d in dirs if d not in excl_parts and d != '.git']
        for f in fs:
            rel = (rel_base + '/' + f) if rel_base != '.' else f
            if rel in excl_rel or rel.endswith('.pyc'): continue
            actual.add(rel)
    listed = set(files)
    for rel in sorted(actual - listed): errs_add(errs, 'unlisted file: ' + rel)
    for rel in sorted(listed - actual): errs_add(errs, 'stale manifest entry (file missing): ' + rel)
    for rel in sorted(actual & listed):
        rec = files[rel]
        for k in ['author', 'source', 'license', 'sha256']:
            if not rec.get(k) or rec.get(k) == 'UNKNOWN': errs_add(errs, 'incomplete provenance for ' + rel + ' missing ' + k)
        got = sha(ROOT / rel)
        if rec.get('sha256') != got: errs_add(errs, 'hash mismatch for %s (manifest %s, actual %s)' % (rel, rec.get('sha256'), got))
    # 2. modules, vendor and license texts
    modules = doc.get('modules', {})
    if len(modules) != 14: errs_add(errs, 'expected 14 Go modules in provenance, got %d' % len(modules))
    for mod, rec in modules.items():
        lf = ROOT / rec['license_file']
        if not lf.is_file(): errs_add(errs, 'license file missing: ' + rec['license_file']); continue
        txt = lf.read_text(encoding='utf-8', errors='replace')
        if len(txt) < 600: errs_add(errs, 'license file suspiciously short: ' + rec['license_file'])
        if rec['license'] == 'Apache-2.0' and 'Apache License' not in txt: errs_add(errs, 'not an Apache text: ' + rec['license_file'])
        if rec['license'] == 'MIT' and 'MIT License' not in txt: errs_add(errs, 'not an MIT text: ' + rec['license_file'])
        if rec['license'] == 'MPL-2.0' and 'Mozilla Public License Version 2.0' not in txt: errs_add(errs, 'not MPL-2.0 text: ' + rec['license_file'])
    vendor_files = [r for r in files if r.startswith('solution/v3/vendor/') or r.startswith('environment/bootstrap/vendor/')]
    if len(vendor_files) < 400: errs_add(errs, 'vendor files not fully listed: %d' % len(vendor_files))
    for r in vendor_files:
        if files[r]['license'] not in ('MIT', 'MPL-2.0', 'Apache-2.0', 'BSD-3-Clause'):
            errs_add(errs, 'unexpected vendor license for ' + r + ': ' + files[r]['license'])
    # 3. own license, notice, sbom, doc
    licp = ROOT / 'LICENSE'
    if not licp.is_file() or 'Apache License' not in licp.read_text(encoding='utf-8', errors='replace') or 'Version 2.0' not in licp.read_text(encoding='utf-8', errors='replace'):
        errs_add(errs, 'root LICENSE missing or not Apache-2.0')
    notice = ROOT / 'NOTICE'
    if not notice.is_file() or 'OrbitaClear' not in notice.read_text(encoding='utf-8', errors='replace'): errs_add(errs, 'NOTICE missing')
    else:
        nt = notice.read_text(encoding='utf-8', errors='replace')
        for needle in ['pgx', 'go-sql-driver/mysql', 'nats.go', 'Apache-2.0']:
            if needle not in nt: errs_add(errs, 'NOTICE lacks ' + needle)
    sbom = ROOT / 'docs' / 'sbom.json'
    if not sbom.is_file(): errs_add(errs, 'docs/sbom.json missing')
    else:
        s = json.loads(sbom.read_text(encoding='utf-8'))
        if s.get('bomFormat') != 'CycloneDX' or s.get('specVersion') != '1.5': errs_add(errs, 'sbom is not CycloneDX 1.5')
        names = {c['name'] for c in s.get('components', [])}
        for needle in ['github.com/jackc/pgx/v5', 'github.com/nats-io/nats.go', 'mariadb', 'postgresql', 'nats-server', 'pymysql', 'github.com/go-sql-driver/mysql']:
            if needle not in names: errs_add(errs, 'sbom missing component ' + needle)
    prov = ROOT / 'docs' / 'provenance.md'
    if not prov.is_file(): errs_add(errs, 'docs/provenance.md missing')
    else:
        pt = prov.read_text(encoding='utf-8')
        for needle in ['All data is synthetic', 'Apache License, Version 2.0', 'File-level provenance', 'Runtime images and toolchains']:
            if needle not in pt: errs_add(errs, 'provenance.md lacks section: ' + needle)
        rows = [l for l in pt.splitlines() if l.startswith('| `')]
        if len(rows) < len(files): errs_add(errs, 'provenance.md file table rows (%d) fewer than manifest files (%d)' % (len(rows), len(files)))
    # 4. forbidden content scan over authored text files only (vendor/excluded dirs skipped)
    scanned = 0
    for rel in sorted(actual):
        if not any(rel == x or rel.startswith(x + '/') for x in SCAN_REL): continue
        if '/vendor/' in rel or rel.startswith('docs/licenses/') or rel == 'scripts/check_sources.py': continue
        p = ROOT / rel
        if p.stat().st_size > 900000: continue
        try: txt = p.read_text(encoding='utf-8')
        except Exception: continue
        scanned += 1
        for pat in SECRET_PATTERNS:
            if re.search(pat, txt): errs_add(errs, 'secret-like pattern %s in %s' % (pat, rel))
        for pat in LOCAL_PATH_PATTERNS:
            if re.search(pat, txt): errs_add(errs, 'local path/address pattern %s in %s' % (pat, rel))
        for pat in PLACEHOLDER_PATTERNS:
            m = re.search(pat, txt)
            if m: errs_add(errs, 'placeholder-like word %r in %s' % (m.group(0), rel))
        if rel in ('TASK.md', 'README.md', 'docs/provenance.md') and re.search(r'(?<![0-9a-f])[0-9a-f]{40}(?![0-9a-f])', txt):
            errs_add(errs, '40-hex commit-like token in ' + rel)
    # 5. synthetic-data declaration
    if not any(files[r].get('license') == 'Apache-2.0' for r in files): errs_add(errs, 'no self-authored files recorded')
    if errs:
        for e in errs[:60]: print('PROVENANCE FAIL ' + e)
        if len(errs) > 60: print('PROVENANCE FAIL ... and %d more' % (len(errs) - 60))
        return 1
    print('PROVENANCE DETAIL files=%d modules=%d vendor_files=%d scanned=%d images=%d apt=%d' % (len(files), len(modules), len(vendor_files), scanned, len(doc.get('images', [])), len(doc.get('apt', []))))
    print('PROVENANCE PASS')
    return 0

if __name__ == '__main__':
    sys.exit(main())