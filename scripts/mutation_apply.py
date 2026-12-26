#!/usr/bin/env python3
# Verify the frozen test manifest and apply one textual mutant to a fresh source copy.
import hashlib, json, pathlib, sys

def load(path):
    with open(path, encoding='utf-8') as fh:
        return json.load(fh)

def sha256(path):
    h = hashlib.sha256()
    with open(path, 'rb') as fh:
        for chunk in iter(lambda: fh.read(65536), b''):
            h.update(chunk)
    return h.hexdigest()

def verify(manifest_path, tests_dir):
    m = load(manifest_path)
    errs = []
    muts = m.get('mutants', [])
    if len(muts) != m.get('expected_count'):
        errs.append('manifest count mismatch: expected %r got %d' % (m.get('expected_count'), len(muts)))
    ids = [x.get('id') for x in muts]
    if len(set(ids)) != len(ids):
        errs.append('duplicate mutant ids')
    if sorted(set(x.get('group') for x in muts)) != sorted(m.get('groups', [])):
        errs.append('mutant groups do not cover the declared group set')
    tests = pathlib.Path(tests_dir)
    for rel, want in m.get('tests_manifest', {}).items():
        p = tests / rel
        if not p.is_file():
            errs.append('missing test file: ' + rel)
            continue
        got = sha256(p)
        if got != want:
            errs.append('test file changed or deleted: %s expected %s got %s' % (rel, want, got))
    if errs:
        for e in errs:
            print('TESTS INTEGRITY FAIL ' + e)
        return 1
    print('TESTS INTEGRITY OK files=%d mutants=%d' % (len(m.get('tests_manifest', {})), len(muts)))
    return 0

def apply(manifest_path, mid, src_root):
    m = load(manifest_path)
    hit = [x for x in m['mutants'] if x['id'] == mid]
    if len(hit) != 1:
        print('MUTANT NOT FOUND: ' + mid)
        return 2
    mu = hit[0]
    root = pathlib.Path(src_root)
    p = root / mu['file']
    if not p.is_file():
        print('MUTANT TARGET MISSING: %s (%s)' % (mu['file'], mid))
        return 2
    text = p.read_text(encoding='utf-8')
    n = text.count(mu['old'])
    if n != 1:
        print('MUTANT SNIPPET MATCH COUNT %d for %s in %s' % (n, mid, mu['file']))
        return 2
    p.write_text(text.replace(mu['old'], mu['new'], 1), encoding='utf-8')
    print('APPLIED %s %s file=%s' % (mid, mu['title'], mu['file']))
    return 0

def main():
    if len(sys.argv) == 4 and sys.argv[1] == 'verify':
        return verify(sys.argv[2], sys.argv[3])
    if len(sys.argv) == 5 and sys.argv[1] == 'apply':
        return apply(sys.argv[2], sys.argv[3], sys.argv[4])
    print('usage: mutation_apply.py verify <manifest> <tests_dir> | apply <manifest> <id> <src_root>')
    return 2

if __name__ == '__main__':
    sys.exit(main())
