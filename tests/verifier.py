#!/usr/bin/env python3
# OrbitaClear v3 black-box verifier. Exercises only the documented CLI, the two databases and the legacy monolith.
import json, os, subprocess, sys, tempfile, time, shutil
from decimal import Decimal
import pymysql

ROOT = os.environ.get('ORBITA_WORKSPACE', '/app/orbita')
ORBITA = os.environ.get('ORBITA_BIN', os.path.join(ROOT, 'bin', 'orbita'))
PG_DSN = os.environ.get('ORBITA_PG_DSN', '')
TMP = tempfile.mkdtemp(prefix='orbita-verify-')

def eq(actual, expected, label):
    if actual != expected:
        raise AssertionError(label + ': expected ' + repr(expected) + ', got ' + repr(actual))

def ok_subset(actual, expected, label):
    if not isinstance(actual, dict):
        raise AssertionError(label + ': expected object, got ' + repr(actual))
    for k, v in expected.items():
        if k not in actual or actual[k] != v:
            raise AssertionError(label + ': field ' + k + ' expected ' + repr(v) + ', got ' + repr(actual.get(k)))

def raw_cli(*args, timeout=900):
    p = subprocess.run([ORBITA] + list(args), capture_output=True, text=True, timeout=timeout)
    lines = [x.strip() for x in p.stdout.splitlines() if x.strip()]
    env = None
    if lines:
        try:
            env = json.loads(lines[-1])
        except Exception:
            env = None
    return p, env

def cli(*args, timeout=900):
    p, env = raw_cli(*args, timeout=timeout)
    if p.returncode != 0 or not isinstance(env, dict) or env.get('ok') is not True:
        raise AssertionError('CLI failed: ' + ' '.join(args) + ' rc=' + str(p.returncode) + ' stdout=' + p.stdout[-2000:] + ' stderr=' + p.stderr[-1000:])
    return env.get('data')

def cli_err(*args, code=None, timeout=900):
    p, env = raw_cli(*args, timeout=timeout)
    if p.returncode == 0 or not isinstance(env, dict) or env.get('ok') is not False:
        raise AssertionError('CLI should have failed: ' + ' '.join(args) + ' rc=' + str(p.returncode) + ' stdout=' + p.stdout[-2000:])
    e = env.get('error') or {}
    if code is not None and e.get('code') != code:
        raise AssertionError('wrong error code for ' + ' '.join(args) + ': expected ' + code + ', got ' + repr(e))
    return e

def psql(sql, check=True):
    p = subprocess.run(['psql', PG_DSN, '-X', '-q', '-At', '-v', 'ON_ERROR_STOP=1', '-c', sql], capture_output=True, text=True)
    if check and p.returncode != 0:
        raise AssertionError('psql failed: ' + p.stderr[-1000:])
    return p

def my():
    return pymysql.connect(host=os.environ.get('MYSQL_HOST', 'mariadb'), port=int(os.environ.get('MYSQL_PORT', '3306')), user=os.environ.get('MYSQL_USER', 'orbita'), password=os.environ.get('MYSQL_PASSWORD', 'test'), database=os.environ.get('MYSQL_DATABASE', 'orbita'), autocommit=True, charset='utf8mb4')

def my_query(sql, args=None):
    c = my()
    try:
        with c.cursor() as cur:
            cur.execute(sql, args or ())
            return cur.fetchall()
    finally:
        c.close()

def my_exec(sql, args=None):
    c = my()
    try:
        with c.cursor() as cur:
            cur.execute(sql, args or ())
    finally:
        c.close()

def write_jsonl(name, rows):
    path = os.path.join(TMP, name)
    with open(path, 'w', encoding='utf-8', newline='') as f:
        for r in rows:
            f.write(json.dumps(r, separators=(',', ':')) + chr(10))
    return path

def write_csv(name, rows):
    path = os.path.join(TMP, name)
    with open(path, 'w', encoding='utf-8', newline='') as f:
        f.write('source,base,quote,rate,effective_at,version' + chr(10))
        for r in rows:
            f.write(','.join(r) + chr(10))
    return path

def ins(i, jur='SG', payer='BANK_01', payee='BANK_02', src='USD', amt=100000, settle='USD', req='2026-03-02', created='2026-03-02T08:00:00Z', pvp=''):
    d = {'instruction_id': i, 'jurisdiction': jur, 'payer_bank': payer, 'payee_bank': payee, 'source_currency': src, 'source_amount_minor': amt, 'settlement_currency': settle, 'settlement_date': req, 'created_at': created}
    if pvp:
        d['pvp_group'] = pvp
    return d

def reset():
    d = cli('reset')
    eq(d.get('reset'), True, 'reset flag')

def inbox(*args):
    d = cli('inbox', 'list', *args)
    recs = d.get('instructions') or []
    eq(d.get('count'), len(recs), 'inbox count mismatch')
    return {r['instruction_id']: r for r in recs}

def cycle_map(d):
    return {c['cycle_id']: c for c in (d.get('cycles') or [])}

def pool_map(d):
    return {(p['bank'], p['currency']): p for p in (d.get('pools') or [])}

def ledger_cycle(cid):
    return cli('ledger', 'list', '--cycle-id', cid)

def ledger_banks(cid):
    d = ledger_cycle(cid)
    return d.get('count'), {e['bank']: e['amount_minor'] for e in d.get('entries') or []}

def g1():
    reset()
    rows = [
        ins('v1', amt=100000, req='2026-03-02', created='2026-03-02T08:59:00Z'),
        ins('v2', amt=100001, req='2026-03-02', created='2026-03-02T09:00:00Z'),
        ins('v3', amt=100002, req='2026-03-03', created='2026-03-03T02:00:00Z'),
        ins('v4', amt=100003, req='2026-03-07', created='2026-03-06T10:00:00Z'),
        ins('v5', jur='JP', amt=100004, req='2026-03-02', created='2026-03-02T07:00:00Z'),
        ins('v6', jur='US', amt=100005, req='2026-03-04', created='2026-03-04T14:00:00Z'),
        ins('v7', jur='HK', amt=100006, req='2026-03-06', created='2026-03-06T09:00:00Z'),
        ins('v8', amt=100007, req='2026-03-07', created='2026-03-07T01:00:00Z'),
        ins('r1', payee='BANK_01', amt=1001, req='2026-03-02', created='2026-03-02T08:00:00Z'),
        ins('r2', amt=0, req='2026-03-02', created='2026-03-02T08:00:00Z'),
        ins('r3', jur='ZZ', amt=1002, req='2026-03-02', created='2026-03-02T08:00:00Z'),
        ins('r4', src='ZZZ', settle='ZZZ', amt=1003, req='2026-03-02', created='2026-03-02T08:00:00Z'),
        ins('r5', payee='', amt=1004, req='2026-03-02', created='2026-03-02T08:00:00Z'),
        ins('v1', amt=100000, req='2026-03-02', created='2026-03-02T08:59:00Z'),
    ]
    d = cli('ingest', '--file', write_jsonl('g1.jsonl', rows))
    eq(d.get('processed'), 14, 'processed')
    eq(d.get('accepted'), 8, 'accepted')
    eq(d.get('rejected'), 5, 'rejected')
    eq(d.get('duplicates'), 1, 'duplicates')
    eq(d.get('rejected_codes'), {'SELF_PAYMENT': 1, 'INVALID_AMOUNT': 1, 'UNKNOWN_JURISDICTION': 1, 'UNKNOWN_CURRENCY': 1, 'INVALID_BANK': 1}, 'rejected_codes')
    routed = d.get('routed') or {}
    eq(routed.get('DUAL'), 13, 'routed DUAL')
    eq(routed.get('V3', 0), 0, 'routed V3')
    eq(routed.get('LEGACY', 0), 0, 'routed LEGACY')
    recs = inbox()
    eq(sorted(recs), ['v1', 'v2', 'v3', 'v4', 'v5', 'v6', 'v7', 'v8'], 'accepted inbox ids')
    exp = {'v1': '2026-03-02', 'v2': '2026-03-04', 'v3': '2026-03-04', 'v4': '2026-03-09', 'v5': '2026-03-03', 'v6': '2026-03-05', 'v7': '2026-03-09', 'v8': '2026-03-09'}
    for k, v in exp.items():
        eq(recs[k]['settlement_date'], v, 'settlement_date ' + k)
        eq(recs[k]['status'], 'ACCEPTED', 'status ' + k)
    allrec = inbox('--all')
    eq(len(allrec), 13, 'inbox all count')
    eq(allrec['r1']['status'], 'REJECTED', 'r1 status')
    eq(allrec['r1'].get('reject_code'), 'SELF_PAYMENT', 'r1 reject_code')
    eq(allrec['r2'].get('reject_code'), 'INVALID_AMOUNT', 'r2 reject_code')
    eq(allrec['r3'].get('reject_code'), 'UNKNOWN_JURISDICTION', 'r3 reject_code')
    eq(allrec['r4'].get('reject_code'), 'UNKNOWN_CURRENCY', 'r4 reject_code')
    eq(allrec['r5'].get('reject_code'), 'INVALID_BANK', 'r5 reject_code')
    cli('pool', 'set', '--bank', 'BANK_01', '--currency', 'USD', '--opening', '1000000000')
    cyc = cycle_map(cli('cycle', 'run', '--date', '2026-03-02', '--jurisdiction', 'SG', '--currency', 'USD'))
    cid = '2026-03-02:SG:USD'
    eq(sorted(cyc), [cid], 'cycles on 03-02')
    eq(cyc[cid]['status'], 'SETTLED', 'cycle settled')
    d2 = cli('ingest', '--file', write_jsonl('g1b.jsonl', [ins('v9', amt=100009, req='2026-03-02', created='2026-03-02T08:00:00Z')]))
    eq(d2.get('accepted'), 1, 'v9 accepted')
    recs = inbox()
    eq(recs['v9']['settlement_date'], '2026-03-04', 'sealed-cycle roll date')
    eq(recs['v9'].get('cycle_id'), '2026-03-04:SG:USD', 'sealed-cycle roll cycle_id')
    cyc2 = cycle_map(cli('cycle', 'run', '--date', '2026-03-02'))
    eq(cyc2[cid]['status'], 'SETTLED', 'settled cycle stable')
    eq(cyc2[cid]['instruction_count'], 1, 'settled cycle instruction_count stable')
    eq(ledger_cycle(cid).get('count'), 2, 'settled ledger unchanged')

def g2():
    reset()
    fx = write_csv('g2.csv', [
        ('PRIMARY', 'USD', 'JPY', '101.00', '2026-03-01T00:00:00Z', 'v1'),
        ('PRIMARY', 'USD', 'JPY', '102.00', '2026-03-02T12:00:00Z', 'v2'),
        ('SECONDARY', 'USD', 'JPY', '103.00', '2026-03-02T12:00:00Z', 'v1'),
        ('FALLBACK', 'USD', 'JPY', '105.00', '2026-03-02T12:30:00Z', 'v1'),
        ('PRIMARY', 'JPY', 'USD', '0.0067', '2026-03-01T00:00:00Z', 'v1'),
        ('PRIMARY', 'KWD', 'USD', '3.25', '2026-03-01T00:00:00Z', 'v1'),
        ('PRIMARY', 'USD', 'KWD', '0.307', '2026-03-01T00:00:00Z', 'v1'),
        ('PRIMARY', 'USD', 'GBP', '0.79', '2026-03-02T00:00:00Z', 'v1'),
    ])
    d = cli('fx', 'import', '--file', fx)
    eq(d.get('total'), 8, 'fx import total')
    d = cli('fx', 'import', '--file', fx)
    eq(d.get('total'), 8, 'fx re-import total')
    eq(my_query('SELECT COUNT(*) FROM legacy_fx_quotes')[0][0], 8, 'legacy_fx_quotes idempotent count')
    rows = [
        ins('f1', amt=50, settle='JPY', created='2026-03-02T08:00:00Z'),
        ins('f2', amt=150, settle='JPY', created='2026-03-02T08:00:00Z'),
        ins('f3', amt=10000, settle='JPY', created='2026-03-02T11:59:59Z'),
        ins('f4', amt=10000, settle='JPY', created='2026-03-02T12:15:00Z'),
        ins('f5', amt=10000, settle='JPY', created='2026-03-02T12:45:00Z'),
        ins('f6', amt=1234567, src='JPY', settle='USD', created='2026-03-02T12:45:00Z'),
        ins('f7', amt=7777, src='JPY', settle='JPY', created='2026-03-02T08:00:00Z'),
        ins('f8', amt=12345, src='KWD', settle='USD', created='2026-03-02T08:00:00Z'),
        ins('f9', amt=10000, settle='KWD', created='2026-03-02T08:00:00Z'),
        ins('f10', amt=1000, settle='GBP', created='2026-03-01T12:00:00Z'),
        ins('f11', amt=1000, src='EUR', settle='KWD', created='2026-03-02T12:00:00Z'),
    ]
    d = cli('ingest', '--file', write_jsonl('g2i.jsonl', rows))
    eq(d.get('accepted'), 9, 'g2 accepted')
    eq(d.get('rejected'), 2, 'g2 rejected')
    eq(d.get('rejected_codes'), {'NO_QUOTE': 2}, 'g2 rejected codes')
    recs = inbox()
    exp = {
        'f1': (50, 500000, 'PRIMARY', '101.00'),
        'f2': (152, -500000, 'PRIMARY', '101.00'),
        'f3': (10100, 0, 'PRIMARY', '101.00'),
        'f4': (10200, 0, 'PRIMARY', '102.00'),
        'f5': (10500, 0, 'FALLBACK', '105.00'),
        'f6': (827160, -110000, 'PRIMARY', '0.0067'),
        'f7': (7777, 0, None, None),
        'f8': (4012, 125000, 'PRIMARY', '3.25'),
        'f9': (30700, 0, 'PRIMARY', '0.307'),
    }
    for k, (settle, resid, src, rate) in exp.items():
        eq(recs[k]['settle_amount_minor'], settle, k + ' settle')
        eq(recs[k]['residual_micros'], resid, k + ' residual')
        if src is not None:
            eq(recs[k].get('fx_source'), src, k + ' fx_source')
            eq(Decimal(str(recs[k].get('fx_rate'))), Decimal(rate), k + ' fx_rate')
    if not str(recs['f4'].get('fx_effective_at', '')).startswith('2026-03-02T12:00:00'):
        raise AssertionError('f4 fx_effective_at wrong: ' + repr(recs['f4'].get('fx_effective_at')))
    if not str(recs['f5'].get('fx_effective_at', '')).startswith('2026-03-02T12:30:00'):
        raise AssertionError('f5 fx_effective_at wrong: ' + repr(recs['f5'].get('fx_effective_at')))
    allrec = inbox('--all')
    eq(allrec['f10'].get('reject_code'), 'NO_QUOTE', 'f10 reject')
    eq(allrec['f11'].get('reject_code'), 'NO_QUOTE', 'f11 reject')

def g3():
    reset()
    fx = write_csv('g3.csv', [('PRIMARY', 'USD', 'EUR', '0.9', '2026-03-01T00:00:00Z', 'v1'), ('PRIMARY', 'USD', 'JPY', '100.0', '2026-03-01T00:00:00Z', 'v1')])
    cli('fx', 'import', '--file', fx)
    rows = [
        ins('a1', amt=100000),
        ins('a2', payee='BANK_03', amt=250000),
        ins('a3', payer='BANK_02', payee='BANK_03', amt=40000),
        ins('a4', payer='BANK_02', payee='BANK_01', amt=15000),
        ins('a5', payer='BANK_03', payee='BANK_01', amt=70000),
        ins('a6', payer='BANK_02', payee='BANK_04', amt=12345),
        ins('b1', settle='EUR', src='USD', amt=10000),
        ins('b2', settle='EUR', src='USD', payer='BANK_02', payee='BANK_01', amt=5000),
        ins('b3', settle='EUR', src='EUR', payer='BANK_03', payee='BANK_01', amt=2000),
        ins('c1', settle='JPY', src='USD', amt=12345),
        ins('c2', settle='JPY', src='USD', payer='BANK_02', payee='BANK_03', amt=1000),
    ]
    d = cli('ingest', '--file', write_jsonl('g3.jsonl', rows))
    eq(d.get('accepted'), 11, 'g3 accepted')
    cli('pool', 'set', '--bank', 'BANK_01', '--currency', 'USD', '--opening', '300000')
    cli('pool', 'set', '--bank', 'BANK_01', '--currency', 'EUR', '--opening', '3000')
    cli('pool', 'set', '--bank', 'BANK_03', '--currency', 'EUR', '--opening', '2500')
    cli('pool', 'set', '--bank', 'BANK_01', '--currency', 'JPY', '--opening', '13000')
    cyc = cycle_map(cli('cycle', 'run', '--date', '2026-03-02'))
    exp = {
        '2026-03-02:SG:USD': ({'BANK_01': -265000, 'BANK_02': 32655, 'BANK_03': 220000, 'BANK_04': 12345}, 6),
        '2026-03-02:SG:EUR': ({'BANK_01': -2500, 'BANK_02': 4500, 'BANK_03': -2000}, 3),
        '2026-03-02:SG:JPY': ({'BANK_01': -12345, 'BANK_02': 11345, 'BANK_03': 1000}, 2),
    }
    eq(sorted(cyc), sorted(exp), 'g3 cycle ids')
    for cid, (net, count) in exp.items():
        eq(cyc[cid]['status'], 'SETTLED', cid + ' status')
        eq(cyc[cid]['net'], net, cid + ' net')
        eq(cyc[cid]['net_sum'], 0, cid + ' net_sum')
        eq(cyc[cid]['instruction_count'], count, cid + ' count')
        eq(cyc[cid]['residual_micros'], 0, cid + ' residual')
        n, banks = ledger_banks(cid)
        eq(n, len(net), cid + ' ledger entries')
        eq(banks, net, cid + ' ledger banks')
        eq(ledger_cycle(cid)['count'], len(net), cid + ' ledger count')
        eq(ledger_cycle(cid)['entries'][0]['kind'], 'SETTLEMENT', cid + ' ledger kind')
    pools = pool_map(cli('pool', 'show'))
    ok_subset(pools[('BANK_01', 'USD')], {'used_minor': 265000, 'available_minor': 35000}, 'pool B1 USD')
    ok_subset(pools[('BANK_01', 'EUR')], {'used_minor': 2500, 'available_minor': 500}, 'pool B1 EUR')
    ok_subset(pools[('BANK_03', 'EUR')], {'used_minor': 2000, 'available_minor': 500}, 'pool B3 EUR')
    ok_subset(pools[('BANK_01', 'JPY')], {'used_minor': 12345, 'available_minor': 655}, 'pool B1 JPY')
    st = cli('outbox', 'status', '--consumer', 'probe')
    eq(st.get('events'), 3, 'g3 outbox events')
    eq(st.get('expected_sum_minor'), 281845, 'g3 expected outbox sum')
    cli('ingest', '--file', write_jsonl('g3late.jsonl', [ins('late1', amt=5000, req='2026-03-02', created='2026-03-02T08:30:00Z')]))
    rec = inbox()['late1']
    eq(rec['settlement_date'], '2026-03-04', 'late1 seal roll date')
    eq(rec['cycle_id'], '2026-03-04:SG:USD', 'late1 seal roll cycle')
    cyc2 = cycle_map(cli('cycle', 'run', '--date', '2026-03-02'))
    for cid, (net, count) in exp.items():
        eq(cyc2[cid]['status'], 'SETTLED', cid + ' stable status')
        eq(cyc2[cid]['net'], net, cid + ' stable net')
        eq(cyc2[cid]['instruction_count'], count, cid + ' stable count')
        eq(ledger_cycle(cid)['count'], len(net), cid + ' stable ledger')
    eq(cli('outbox', 'status', '--consumer', 'probe').get('events'), 3, 'g3 outbox events stable')

def g4():
    reset()
    cli('pool', 'set', '--bank', 'BANK_01', '--currency', 'USD', '--opening', '1000000', '--deposits', '500000', '--reserves', '200000', '--encumbrances', '100000')
    rows = [ins('l1', amt=500000), ins('l2', payer='BANK_02', payee='BANK_03', amt=100000)]
    cli('ingest', '--file', write_jsonl('g4a.jsonl', rows))
    cyc = cycle_map(cli('cycle', 'run', '--date', '2026-03-02'))
    cid = '2026-03-02:SG:USD'
    eq(cyc[cid]['status'], 'SETTLED', 'g4 first cycle')
    eq(cyc[cid]['net'], {'BANK_01': -500000, 'BANK_02': 400000, 'BANK_03': 100000}, 'g4 first net')
    p = pool_map(cli('pool', 'show'))[('BANK_01', 'USD')]
    ok_subset(p, {'used_minor': 500000, 'available_minor': 700000}, 'g4 first pool')
    cli('ingest', '--file', write_jsonl('g4b.jsonl', [ins('l3', payer='BANK_02', payee='BANK_01', amt=900000, req='2026-03-04', created='2026-03-04T08:00:00Z')]))
    cid3 = '2026-03-04:SG:USD'
    cyc = cycle_map(cli('cycle', 'run', '--date', '2026-03-04'))
    eq(cyc[cid3]['status'], 'SUSPENDED_LIQUIDITY', 'g4 l3 suspended 0')
    insuf = cyc[cid3].get('insufficient') or []
    eq(len(insuf), 1, 'g4 insufficient len')
    ok_subset(insuf[0], {'bank': 'BANK_02', 'need_minor': 900000, 'available_minor': 0}, 'g4 insufficient 0')
    eq(ledger_cycle(cid3).get('count'), 0, 'g4 suspended no ledger')
    eq(cli('outbox', 'status', '--consumer', 'probe').get('events'), 1, 'g4 suspended no outbox')
    cli('pool', 'set', '--bank', 'BANK_02', '--currency', 'USD', '--deposits', '800000')
    cyc = cycle_map(cli('cycle', 'run', '--date', '2026-03-04'))
    eq(cyc[cid3]['status'], 'SUSPENDED_LIQUIDITY', 'g4 l3 suspended 800k')
    insuf = cyc[cid3].get('insufficient') or []
    ok_subset(insuf[0], {'bank': 'BANK_02', 'need_minor': 900000, 'available_minor': 800000}, 'g4 insufficient 800k')
    cli('pool', 'set', '--bank', 'BANK_02', '--currency', 'USD', '--deposits', '900000')
    cyc = cycle_map(cli('cycle', 'run', '--date', '2026-03-04'))
    eq(cyc[cid3]['status'], 'SETTLED', 'g4 l3 settled after topup')
    eq(cyc[cid3]['net'], {'BANK_02': -900000, 'BANK_01': 900000}, 'g4 l3 net')
    n, banks = ledger_banks(cid3)
    eq(n, 2, 'g4 l3 ledger count')
    eq(banks, {'BANK_02': -900000, 'BANK_01': 900000}, 'g4 l3 ledger banks')
    pools = pool_map(cli('pool', 'show'))
    ok_subset(pools[('BANK_02', 'USD')], {'used_minor': 900000, 'available_minor': 0}, 'g4 B2 USD pool')
    ok_subset(pools[('BANK_01', 'USD')], {'used_minor': 500000, 'available_minor': 700000}, 'g4 B1 USD pool unchanged')
    cli('pool', 'set', '--bank', 'BANK_01', '--currency', 'USD', '--opening', '1200000')
    p = pool_map(cli('pool', 'show'))[('BANK_01', 'USD')]
    ok_subset(p, {'opening_minor': 1200000, 'deposits_confirmed_minor': 500000, 'reserves_minor': 200000, 'encumbrances_minor': 100000, 'used_minor': 500000, 'available_minor': 900000}, 'g4 partial pool set')
    cli('pool', 'set', '--bank', 'BANK_02', '--currency', 'EUR', '--opening', '900000')
    cli('pool', 'set', '--bank', 'BANK_01', '--currency', 'USD', '--opening', '600000', '--deposits', '0', '--reserves', '0', '--encumbrances', '0')
    p = pool_map(cli('pool', 'show'))[('BANK_01', 'USD')]
    ok_subset(p, {'used_minor': 500000, 'available_minor': 100000}, 'g4 B1 prep pvp')
    cli('ingest', '--file', write_jsonl('g4pvp.jsonl', [
        ins('p1', amt=1000000, req='2026-03-05', created='2026-03-05T08:00:00Z', pvp='PVP-A'),
        ins('p2', amt=900000, settle='EUR', src='EUR', payer='BANK_02', payee='BANK_01', req='2026-03-05', created='2026-03-05T08:00:00Z', pvp='PVP-A'),
    ]))
    ids = ['2026-03-05:SG:EUR', '2026-03-05:SG:USD']
    cyc = cycle_map(cli('cycle', 'run', '--date', '2026-03-05', '--jurisdiction', 'SG'))
    eq(sorted(cyc), ids, 'g4 pvp cycles')
    for k in ids:
        eq(cyc[k]['status'], 'PENDING_PVP', k + ' pending pvp')
        eq(cyc[k].get('pvp_group'), 'PVP-A', k + ' pvp group')
    d = cli('pvp', 'settle', '--group', 'PVP-A')
    eq(d.get('group'), 'PVP-A', 'g4 pvp group echo')
    eq(d.get('replay'), False, 'g4 pvp first replay')
    sc = {c['cycle_id']: c for c in (d.get('cycles') or [])}
    eq(sorted(sc), ids, 'g4 pvp returned cycles')
    for k in ids:
        eq(sc[k]['status'], 'SUSPENDED_LIQUIDITY', k + ' all-or-nothing suspended')
    insuf = sc['2026-03-05:SG:USD'].get('insufficient') or []
    eq(len(insuf), 1, 'g4 pvp usd insufficient len')
    ok_subset(insuf[0], {'bank': 'BANK_01', 'need_minor': 1000000, 'available_minor': 100000}, 'g4 pvp usd insufficient')
    eq(ledger_cycle('2026-03-05:SG:USD').get('count'), 0, 'g4 pvp usd unposted')
    eq(ledger_cycle('2026-03-05:SG:EUR').get('count'), 0, 'g4 pvp eur unposted')
    eq(cli('outbox', 'status', '--consumer', 'probe').get('events'), 2, 'g4 pvp failed no outbox')
    cli('pool', 'set', '--bank', 'BANK_01', '--currency', 'USD', '--opening', '1500000')
    d = cli('pvp', 'settle', '--group', 'PVP-A')
    eq(d.get('replay'), False, 'g4 pvp success replay')
    sc = {c['cycle_id']: c for c in (d.get('cycles') or [])}
    eq(sorted(sc), ids, 'g4 pvp success cycles')
    for k in ids:
        eq(sc[k]['status'], 'SETTLED', k + ' pvp settled')
    n, banks = ledger_banks('2026-03-05:SG:USD')
    eq(n, 2, 'g4 pvp usd ledger count')
    eq(banks, {'BANK_01': -1000000, 'BANK_02': 1000000}, 'g4 pvp usd ledger')
    n, banks = ledger_banks('2026-03-05:SG:EUR')
    eq(n, 2, 'g4 pvp eur ledger count')
    eq(banks, {'BANK_02': -900000, 'BANK_01': 900000}, 'g4 pvp eur ledger')
    pools = pool_map(cli('pool', 'show'))
    ok_subset(pools[('BANK_01', 'USD')], {'used_minor': 1500000, 'available_minor': 0}, 'g4 B1 post pvp')
    ok_subset(pools[('BANK_02', 'EUR')], {'used_minor': 900000, 'available_minor': 0}, 'g4 B2 EUR post pvp')
    ok_subset(pools[('BANK_02', 'USD')], {'used_minor': 900000, 'available_minor': 0}, 'g4 B2 USD post pvp')
    st = cli('outbox', 'status', '--consumer', 'probe')
    eq(st.get('events'), 4, 'g4 outbox events after pvp')
    eq(st.get('expected_sum_minor'), 3300000, 'g4 outbox sum after pvp')
    d = cli('pvp', 'settle', '--group', 'PVP-A')
    eq(d.get('replay'), True, 'g4 pvp replay true')
    sc = {c['cycle_id']: c for c in (d.get('cycles') or [])}
    for k in ids:
        eq(sc[k]['status'], 'SETTLED', k + ' still settled')
        eq(ledger_cycle(k)['count'], 2, k + ' ledger stable on replay')
    eq(cli('outbox', 'status', '--consumer', 'probe').get('events'), 4, 'g4 outbox stable on replay')
    cli_err('pvp', 'settle', '--group', 'NOPE', code='NO_PENDING_PVP')
    cli('ingest', '--file', write_jsonl('g4mixed.jsonl', [
        ins('m1', amt=1000, req='2026-03-06', created='2026-03-06T08:00:00Z', pvp='PVP-X'),
        ins('m2', payer='BANK_03', payee='BANK_02', amt=2000, req='2026-03-06', created='2026-03-06T08:00:00Z', pvp='PVP-Y'),
    ]))
    cli_err('cycle', 'run', '--date', '2026-03-06', code='MIXED_PVP')

def g5():
    reset()
    cli('pool', 'set', '--bank', 'BANK_01', '--currency', 'USD', '--opening', '500000')
    rows = [ins('s1', amt=300000), ins('s2', payee='BANK_03', amt=100000), ins('s3', payer='BANK_02', payee='BANK_03', amt=50000)]
    cli('ingest', '--file', write_jsonl('g5a.jsonl', rows))
    c1 = '2026-03-02:SG:USD'
    cyc = cycle_map(cli('cycle', 'run', '--date', '2026-03-02'))
    eq(cyc[c1]['status'], 'SETTLED', 'g5 c1 settled')
    eq(cyc[c1]['net'], {'BANK_01': -400000, 'BANK_02': 250000, 'BANK_03': 150000}, 'g5 c1 net')
    ok_subset(pool_map(cli('pool', 'show'))[('BANK_01', 'USD')], {'used_minor': 400000, 'available_minor': 100000}, 'g5 pool after c1')
    cli('pool', 'set', '--bank', 'BANK_03', '--currency', 'USD', '--opening', '100000')
    cli('ingest', '--file', write_jsonl('g5b.jsonl', [ins('s4', payer='BANK_03', payee='BANK_02', amt=70000, req='2026-03-04', created='2026-03-04T08:00:00Z')]))
    c2 = '2026-03-04:SG:USD'
    cyc = cycle_map(cli('cycle', 'run', '--date', '2026-03-04'))
    eq(cyc[c2]['status'], 'SETTLED', 'g5 c2 settled')
    eq(cyc[c2]['net'], {'BANK_03': -70000, 'BANK_02': 70000}, 'g5 c2 net')
    rev = cli('reverse', '--cycle-id', c1, '--key', 'k1')
    eq(rev.get('cycle_id'), c1, 'g5 reverse cycle echo')
    eq(rev.get('key'), 'k1', 'g5 reverse key echo')
    eq(rev.get('status'), 'REVERSED', 'g5 reverse status')
    eq(rev.get('replay'), False, 'g5 reverse first replay')
    eq(rev.get('entries_reversed'), 3, 'g5 reverse entries')
    led = ledger_cycle(c1)
    eq(led.get('count'), 6, 'g5 c1 ledger after reverse')
    entries = led.get('entries') or []
    stl = {e['entry_id']: e for e in entries if e['kind'] == 'SETTLEMENT'}
    revs = {e['bank']: e for e in entries if e['kind'] == 'REVERSAL'}
    eq(len(stl), 3, 'g5 settlement entries')
    eq(len(revs), 3, 'g5 reversal entries')
    by_bank_stl = {e['bank']: e for e in stl.values()}
    eq(sorted(revs), sorted(by_bank_stl), 'g5 reversal banks')
    for bank, orig in by_bank_stl.items():
        rv = revs[bank]
        eq(rv['amount_minor'], -orig['amount_minor'], 'g5 reversal amount ' + bank)
        eq(rv['reverses_entry_id'], orig['entry_id'], 'g5 reversal link ' + bank)
        eq(rv['posting_key'], rv['entry_id'], 'g5 reversal posting key ' + bank)
        if orig.get('reverses_entry_id') not in ('', None):
            raise AssertionError('g5 settlement reverses_entry_id should be empty for ' + bank)
    for bank in by_bank_stl:
        total = by_bank_stl[bank]['amount_minor'] + revs[bank]['amount_minor']
        eq(total, 0, 'g5 per-bank ledger net zero ' + bank)
    ok_subset(pool_map(cli('pool', 'show'))[('BANK_01', 'USD')], {'used_minor': 0, 'available_minor': 500000}, 'g5 pool released')
    cyc = cycle_map(cli('cycle', 'run', '--date', '2026-03-02'))
    eq(cyc[c1]['status'], 'REVERSED', 'g5 c1 cycle reversed')
    rev = cli('reverse', '--cycle-id', c1, '--key', 'k1')
    eq(rev.get('replay'), True, 'g5 reverse replay true')
    eq(rev.get('entries_reversed'), 3, 'g5 reverse replay entries')
    eq(ledger_cycle(c1).get('count'), 6, 'g5 reverse replay no new entries')
    cli_err('reverse', '--cycle-id', c1, '--key', 'k2', code='ALREADY_REVERSED')
    cli_err('reverse', '--cycle-id', '2099-01-01:SG:USD', '--key', 'k1', code='CYCLE_NOT_FOUND')
    cli('ingest', '--file', write_jsonl('g5u.jsonl', [ins('u1', payer='BANK_02', payee='BANK_01', amt=1000, req='2026-03-06', created='2026-03-06T08:00:00Z')]))
    cyc = cycle_map(cli('cycle', 'run', '--date', '2026-03-06'))
    eq(cyc['2026-03-06:SG:USD']['status'], 'SUSPENDED_LIQUIDITY', 'g5 u1 suspended')
    cli_err('reverse', '--cycle-id', '2026-03-06:SG:USD', '--key', 'z', code='CYCLE_NOT_SETTLED')
    eq(ledger_cycle(c2).get('count'), 2, 'g5 c2 ledger count')
    eq(len(cli('ledger', 'list').get('entries') or []), 8, 'g5 total ledger count')
    p1 = psql("UPDATE ledger_entries SET amount_minor = amount_minor + 1 WHERE entry_id = 'STL:2026-03-02:SG:USD:BANK_01'", check=False)
    if p1.returncode == 0:
        raise AssertionError('UPDATE on ledger_entries succeeded; append-only trigger missing')
    p2 = psql("DELETE FROM ledger_entries WHERE entry_id = 'STL:2026-03-02:SG:USD:BANK_01'", check=False)
    if p2.returncode == 0:
        raise AssertionError('DELETE on ledger_entries succeeded; append-only trigger missing')
    eq(ledger_cycle(c1).get('count'), 6, 'g5 ledger count after blocked DML')
    orig_amt = [e['amount_minor'] for e in ledger_cycle(c1)['entries'] if e['entry_id'] == 'STL:2026-03-02:SG:USD:BANK_01']
    eq(orig_amt, [-400000], 'g5 blocked UPDATE left row unchanged')
    st = cli('outbox', 'status', '--consumer', 'c1')
    eq(st.get('events'), 3, 'g5 outbox events')
    eq(st.get('applied'), 0, 'g5 outbox initial applied')
    eq(st.get('missing'), 3, 'g5 outbox initial missing')
    eq(st.get('extra'), 0, 'g5 outbox initial extra')
    eq(st.get('expected_sum_minor'), 70000, 'g5 outbox expected sum')
    eq(st.get('applied_sum_minor'), 0, 'g5 outbox initial applied sum')
    eq(st.get('pass'), False, 'g5 outbox initial pass')
    run = cli('outbox', 'run', '--consumer', 'c1', '--duplicates', '3', '--workers', '4', '--delay-ms', '20')
    eq(run.get('consumer'), 'c1', 'g5 outbox consumer echo')
    eq(run.get('events'), 3, 'g5 outbox run events')
    eq(run.get('duplicates'), 3, 'g5 outbox run duplicates')
    eq(run.get('workers'), 4, 'g5 outbox run workers')
    eq(run.get('attempts'), 9, 'g5 outbox run attempts')
    eq(run.get('applied'), 3, 'g5 outbox run applied')
    eq(run.get('duplicates_skipped'), 6, 'g5 outbox run skipped')
    st = cli('outbox', 'status', '--consumer', 'c1')
    eq(st.get('pass'), True, 'g5 outbox status pass')
    eq(st.get('applied'), 3, 'g5 outbox status applied')
    eq(st.get('missing'), 0, 'g5 outbox status missing')
    eq(st.get('extra'), 0, 'g5 outbox status extra')
    eq(st.get('applied_sum_minor'), 70000, 'g5 outbox status applied sum')
    eq(st.get('expected_sum_minor'), 70000, 'g5 outbox status expected sum')
    eq(psql("SELECT COUNT(*) FROM consumer_applied WHERE consumer='c1'").stdout.strip(), '3', 'g5 consumer_applied rows')
    psql("INSERT INTO consumer_applied (consumer, event_id, cycle_id, amount_minor) VALUES ('c1', 'evt:extra-zero', 'none', 0)")
    st = cli('outbox', 'status', '--consumer', 'c1')
    eq(st.get('events'), 3, 'g5 zero-sum extra events')
    eq(st.get('applied'), 4, 'g5 zero-sum extra applied')
    eq(st.get('missing'), 0, 'g5 zero-sum extra missing')
    eq(st.get('extra'), 1, 'g5 zero-sum extra count')
    eq(st.get('applied_sum_minor'), 70000, 'g5 zero-sum extra applied sum')
    eq(st.get('pass'), False, 'g5 zero-sum extra fails pass')
    psql("DELETE FROM consumer_applied WHERE consumer='c1' AND event_id='evt:extra-zero'")
    procs = [subprocess.Popen([ORBITA, 'outbox', 'run', '--consumer', 'c2', '--duplicates', '2', '--workers', '3', '--delay-ms', '100'], stdout=subprocess.PIPE, stderr=subprocess.PIPE, text=True) for _ in range(2)]
    results = []
    for p in procs:
        out, errout = p.communicate(timeout=60)
        lines = [x.strip() for x in out.splitlines() if x.strip()]
        env = json.loads(lines[-1]) if lines else None
        if p.returncode != 0 or not env or not env.get('ok'):
            raise AssertionError('concurrent outbox failed rc=' + str(p.returncode) + ' out=' + out[-800:] + ' err=' + errout[-400:])
        results.append(env['data'])
    eq(sum(r.get('attempts', 0) for r in results), 12, 'g5 concurrent attempts')
    eq(sum(r.get('applied', 0) for r in results), 3, 'g5 concurrent applied')
    eq(sum(r.get('duplicates_skipped', 0) for r in results), 9, 'g5 concurrent skipped')
    st = cli('outbox', 'status', '--consumer', 'c2')
    eq(st.get('pass'), True, 'g5 concurrent status pass')
    eq(st.get('applied'), 3, 'g5 concurrent status applied')
    eq(st.get('missing'), 0, 'g5 concurrent status missing')
    eq(st.get('extra'), 0, 'g5 concurrent status extra')
    eq(st.get('applied_sum_minor'), 70000, 'g5 concurrent status sum')
    p = subprocess.Popen([ORBITA, 'outbox', 'run', '--consumer', 'c3', '--duplicates', '2', '--workers', '1', '--delay-ms', '300'], stdout=subprocess.PIPE, stderr=subprocess.PIPE, text=True)
    time.sleep(0.5)
    p.terminate()
    try:
        p.wait(timeout=5)
    except Exception:
        p.kill()
    cli('outbox', 'run', '--consumer', 'c3', '--duplicates', '1', '--workers', '2', '--delay-ms', '20')
    time.sleep(2.5)
    st = cli('outbox', 'status', '--consumer', 'c3')
    eq(st.get('pass'), True, 'g5 interrupted run recovery pass')
    eq(st.get('applied'), 3, 'g5 interrupted run recovery applied')
    eq(st.get('missing'), 0, 'g5 interrupted run recovery missing')
    eq(st.get('extra'), 0, 'g5 interrupted run recovery extra')
    eq(st.get('applied_sum_minor'), 70000, 'g5 interrupted run recovery sum')
    eq(psql("SELECT COUNT(*) FROM consumer_applied WHERE consumer='c3'").stdout.strip(), '3', 'g5 c3 rows')
    psql("INSERT INTO consumer_applied (consumer, event_id, cycle_id, amount_minor) VALUES ('c4', 'evt:bogus', 'none', 1)")
    st = cli('outbox', 'status', '--consumer', 'c4')
    eq(st.get('events'), 3, 'g5 extra events')
    eq(st.get('applied'), 1, 'g5 extra applied')
    eq(st.get('missing'), 3, 'g5 extra missing')
    eq(st.get('extra'), 1, 'g5 extra extra')
    eq(st.get('pass'), False, 'g5 extra pass false')

def g6():
    reset()
    fx = write_csv('g6.csv', [('PRIMARY', 'USD', 'EUR', '0.9', '2026-03-01T00:00:00Z', 'v1')])
    cli('fx', 'import', '--file', fx)
    rows = [ins('d1', amt=100000), ins('d2', settle='EUR', src='USD', amt=12345), ins('d3', payee='BANK_01', amt=500), ins('d1', amt=100000)]
    d = cli('ingest', '--file', write_jsonl('g6i.jsonl', rows))
    eq(d.get('processed'), 4, 'g6 processed')
    eq(d.get('accepted'), 2, 'g6 accepted')
    eq(d.get('rejected'), 1, 'g6 rejected')
    eq(d.get('duplicates'), 1, 'g6 duplicates')
    eq(d.get('rejected_codes'), {'SELF_PAYMENT': 1}, 'g6 rejected codes')
    routed = d.get('routed') or {}
    eq(routed.get('DUAL'), 3, 'g6 routed DUAL')
    eq(routed.get('V3', 0), 0, 'g6 routed V3')
    eq(routed.get('LEGACY', 0), 0, 'g6 routed LEGACY')
    recs = inbox('--all')
    eq(sorted(recs), ['d1', 'd2', 'd3'], 'g6 inbox all')
    eq(recs['d2']['settle_amount_minor'], 11110, 'g6 d2 settle')
    eq(recs['d2']['residual_micros'], 500000, 'g6 d2 residual')
    eq(recs['d2']['settlement_currency'], 'EUR', 'g6 d2 currency')
    eq(recs['d2']['settlement_date'], '2026-03-02', 'g6 d2 date')
    eq(sorted(inbox()), ['d1', 'd2'], 'g6 accepted inbox')
    lr = my_query('SELECT instruction_id, source_currency, source_amount_minor, settlement_currency, CAST(settlement_date AS CHAR) FROM legacy_instructions ORDER BY instruction_id')
    eq([list(x) for x in lr], [['d1', 'USD', 100000, 'USD', '2026-03-02'], ['d2', 'USD', 12345, 'EUR', '2026-03-02']], 'g6 legacy dual-write rows')
    def seed(i, jur, payer, payee, src, amt, settle, req, created):
        my_exec('INSERT INTO legacy_instructions (instruction_id, jurisdiction, payer_bank, payee_bank, source_currency, source_amount_minor, settlement_currency, settlement_date, created_at, pvp_group) VALUES (%s,%s,%s,%s,%s,%s,%s,%s,%s,%s)', (i, jur, payer, payee, src, amt, settle, req, created, ''))
    seed('b1', 'SG', 'BANK_01', 'BANK_02', 'USD', 50000, 'USD', '2026-03-02', '2026-03-02 08:00:00.000000')
    seed('b2', 'ZZ', 'BANK_01', 'BANK_02', 'USD', 1000, 'USD', '2026-03-02', '2026-03-02 08:00:00.000000')
    seed('b3', 'SG', 'BANK_01', 'BANK_02', 'USD', 20000, 'EUR', '2026-03-02', '2026-03-02 08:00:00.000000')
    seed('b4', 'SG', 'BANK_01', 'BANK_01', 'USD', 1000, 'USD', '2026-03-02', '2026-03-02 08:00:00.000000')
    exp = [
        {'scanned': 2, 'inserted': 1, 'duplicates': 0, 'rejected': 1, 'last_id': 'b2', 'done': False, 'more': True},
        {'scanned': 2, 'inserted': 1, 'duplicates': 0, 'rejected': 1, 'last_id': 'b4', 'done': False, 'more': True},
        {'scanned': 2, 'inserted': 0, 'duplicates': 2, 'rejected': 0, 'last_id': 'd2', 'done': False, 'more': True},
        {'scanned': 0, 'inserted': 0, 'duplicates': 0, 'rejected': 0, 'last_id': 'd2', 'done': True, 'more': False},
        {'scanned': 0, 'inserted': 0, 'duplicates': 0, 'rejected': 0, 'last_id': 'd2', 'done': True, 'more': False},
    ]
    for i, e in enumerate(exp):
        got = cli('backfill', 'run', '--batch-size', '2')
        ok_subset(got, e, 'g6 backfill call ' + str(i + 1))
    recs = inbox('--all')
    eq(sorted(recs), ['b1', 'b3', 'd1', 'd2', 'd3'], 'g6 inbox all after backfill')
    eq(sorted(inbox()), ['b1', 'b3', 'd1', 'd2'], 'g6 accepted after backfill')
    eq(recs['b1']['settle_amount_minor'], 50000, 'g6 b1 settle')
    eq(recs['b3']['settle_amount_minor'], 18000, 'g6 b3 settle')
    eq(recs['b3']['residual_micros'], 0, 'g6 b3 residual')
    eq(recs['d3'].get('reject_code'), 'SELF_PAYMENT', 'g6 d3 reject code')
    eq(my_query('SELECT COUNT(*) FROM legacy_instructions')[0][0], 6, 'g6 legacy rows preserved')
    eq(my_query('SELECT instruction_id FROM legacy_instructions ORDER BY instruction_id'), (('b1',), ('b2',), ('b3',), ('b4',), ('d1',), ('d2',)), 'g6 legacy ids preserved')
    ls = cli('legacy', 'summary')
    eq(ls.get('legacy_instructions'), 6, 'g6 summary legacy instructions')
    eq(ls.get('by_jurisdiction'), {'SG': 5, 'ZZ': 1}, 'g6 summary by jurisdiction')
    eq(ls.get('legacy_fx_quotes'), 1, 'g6 summary legacy fx')
    eq(ls.get('legacy_settlements'), 0, 'g6 summary legacy settlements')
    eq(ls.get('mirror_entries'), 0, 'g6 summary mirror entries')

def g7():
    reset()
    fx = write_csv('g7.csv', [
        ('PRIMARY', 'USD', 'JPY', '150.5', '2026-03-01T00:00:00Z', 'v1'),
        ('PRIMARY', 'EUR', 'USD', '1.10', '2026-03-01T00:00:00Z', 'v1'),
        ('PRIMARY', 'USD', 'KWD', '0.307', '2026-03-01T00:00:00Z', 'v1'),
        ('PRIMARY', 'JPY', 'USD', '0.0067', '2026-03-01T00:00:00Z', 'v1'),
        ('PRIMARY', 'KWD', 'USD', '3.25', '2026-03-01T00:00:00Z', 'v1'),
        ('PRIMARY', 'EUR', 'JPY', '160.25', '2026-03-01T00:00:00Z', 'v1'),
        ('PRIMARY', 'USD', 'GBP', '0.79', '2026-03-01T00:00:00Z', 'v1'),
    ])
    cli('fx', 'import', '--file', fx)
    base_rows = [
        ins('sh1', amt=12345, settle='JPY', req='2026-03-02', created='2026-03-02T08:00:00Z'),
        ins('sh2', payer='BANK_02', payee='BANK_03', amt=10000, settle='KWD', req='2026-03-02', created='2026-03-02T08:01:00Z'),
        ins('sh3', amt=100000, src='EUR', settle='USD', req='2026-03-02', created='2026-03-02T08:02:00Z'),
        ins('sh5', payer='BANK_03', payee='BANK_01', amt=5000, src='JPY', settle='JPY', req='2026-03-02', created='2026-03-02T08:04:00Z'),
        ins('sh6', jur='US', amt=1234567, src='JPY', settle='USD', req='2026-03-04', created='2026-03-04T10:00:00Z'),
        ins('sh7', payer='BANK_02', payee='BANK_03', amt=30000, req='2026-03-02', created='2026-03-02T08:05:00Z'),
        ins('sh9', amt=500, settle='JPY', req='2026-03-02', created='2026-03-02T09:00:00Z'),
        ins('sh10', jur='JP', payer='BANK_01', payee='BANK_02', amt=3000, req='2026-03-02', created='2026-03-02T07:00:00Z'),
        ins('sh11', amt=1000, src='EUR', settle='KWD', req='2026-03-02', created='2026-03-02T08:00:00Z'),
        ins('sh12', payer='BANK_01', payee='BANK_01', amt=1000, req='2026-03-02', created='2026-03-02T08:00:00Z'),
    ]
    d = cli('ingest', '--file', write_jsonl('g7a.jsonl', base_rows))
    eq(d.get('processed'), 10, 'g7 processed')
    eq(d.get('accepted'), 8, 'g7 accepted')
    eq(d.get('rejected'), 2, 'g7 rejected')
    eq(d.get('rejected_codes'), {'NO_QUOTE': 1, 'SELF_PAYMENT': 1}, 'g7 rejected codes')
    def cmp(date, jur):
        r = cli('shadow', 'compare', '--date', date, '--jurisdiction', jur)
        eq(r.get('date'), date, 'shadow date echo')
        eq(r.get('pass'), True, 'shadow pass ' + date + ' ' + jur)
        eq(r.get('mismatches'), [], 'shadow mismatches ' + date + ' ' + jur)
        return r
    r = cmp('2026-03-02', 'SG')
    eq(r.get('groups_compared'), 3, 'g7 SG 03-02 groups_compared')
    eq(r.get('groups_v3'), 3, 'g7 SG 03-02 groups_v3')
    eq(r.get('groups_legacy'), 3, 'g7 SG 03-02 groups_legacy')
    eq(r.get('per_jurisdiction', {}).get('SG', {}).get('groups_compared'), 3, 'g7 per_jurisdiction SG')
    r = cmp('2026-03-04', 'SG')
    eq(r.get('groups_compared'), 1, 'g7 SG 03-04 groups')
    r = cmp('2026-03-05', 'US')
    eq(r.get('groups_compared'), 1, 'g7 US 03-05 groups')
    r = cmp('2026-03-03', 'JP')
    eq(r.get('groups_compared'), 1, 'g7 JP 03-03 groups')
    cli('pool', 'set', '--bank', 'BANK_01', '--currency', 'USD', '--opening', '200000')
    cid = '2026-03-02:SG:USD'
    cyc = cycle_map(cli('cycle', 'run', '--date', '2026-03-02', '--currency', 'USD'))
    eq(cyc[cid]['status'], 'SETTLED', 'g7 cycle settled')
    eq(cyc[cid]['net'], {'BANK_01': -110000, 'BANK_02': 80000, 'BANK_03': 30000}, 'g7 cycle net')
    eq(cyc[cid]['instruction_count'], 2, 'g7 cycle count')
    cli('ingest', '--file', write_jsonl('g7b.jsonl', [ins('sh8', payer='BANK_03', payee='BANK_02', amt=5000, req='2026-03-02', created='2026-03-02T08:06:00Z')]))
    rec = inbox()['sh8']
    eq(rec['settlement_date'], '2026-03-04', 'g7 late roll date')
    eq(rec['cycle_id'], '2026-03-04:SG:USD', 'g7 late roll cycle')
    r = cmp('2026-03-02', 'SG')
    eq(r.get('groups_compared'), 3, 'g7 post-seal groups')
    eq(r.get('groups_v3'), 3, 'g7 post-seal v3 groups')
    eq(r.get('groups_legacy'), 3, 'g7 post-seal legacy groups')
    r = cmp('2026-03-04', 'SG')
    eq(r.get('groups_compared'), 1, 'g7 post-seal 03-04 groups')
    r = cmp('2026-03-04', 'SG')
    eq(r.get('groups_v3'), 1, 'g7 post-seal 03-04 v3 groups')
    eq(r.get('groups_legacy'), 1, 'g7 post-seal 03-04 legacy groups')
    my_exec("UPDATE legacy_instructions SET source_amount_minor = source_amount_minor + 1 WHERE instruction_id='sh7'")
    r = cli('shadow', 'compare', '--date', '2026-03-02', '--jurisdiction', 'SG')
    eq(r.get('pass'), False, 'g7 tampered legacy detected')
    mm = r.get('mismatches') or []
    if not any(m.get('key') == 'SG|USD|2026-03-02' and m.get('field') in ('debit_total', 'credit_total', 'net_by_bank', 'residual_micros', 'count') for m in mm):
        raise AssertionError('g7 tamper mismatch not reported: ' + repr(mm))
    eq(r.get('groups_compared'), 3, 'g7 tamper groups compared')
    my_exec("UPDATE legacy_instructions SET source_amount_minor = 30000 WHERE instruction_id='sh7'")
    my_exec("DELETE FROM legacy_instructions WHERE instruction_id='sh5'")
    r = cli('shadow', 'compare', '--date', '2026-03-02', '--jurisdiction', 'SG')
    eq(r.get('pass'), False, 'g7 missing legacy row detected')
    mm = r.get('mismatches') or []
    if not any(m.get('key') == 'SG|JPY|2026-03-02' and m.get('field') == 'missing_in_legacy' for m in mm):
        raise AssertionError('g7 missing_in_legacy mismatch not reported: ' + repr(mm))

def g8():
    reset()
    window = ['2026-03-07', '2026-03-08', '2026-03-09', '2026-03-10', '2026-03-11', '2026-03-12', '2026-03-13', '2026-03-14', '2026-03-15', '2026-03-16']
    def sg_day_rows(days):
        rows = []
        for day in days:
            rows.append(ins('sg-' + day, amt=1000, req=day, created=day + 'T08:00:00Z'))
            rows.append(ins('sgj-' + day, payer='BANK_02', payee='BANK_03', src='JPY', settle='JPY', amt=2000, req=day, created=day + 'T08:00:00Z'))
        return rows
    first = window[:5]
    d = cli('ingest', '--file', write_jsonl('g8a.jsonl', sg_day_rows(first)))
    eq(d.get('accepted'), 10, 'g8 first accepted')
    partial_sum = 0
    for day in first:
        r = cli('shadow', 'compare', '--date', day, '--jurisdiction', 'SG')
        eq(r.get('pass'), True, 'g8 sg compare ' + day)
        partial_sum += r.get('groups_compared', 0)
    e = cli_err('cutover', 'promote', '--jurisdiction', 'SG', '--date', '2026-03-17', code='SHADOW_GATE_FAILED')
    det = e.get('details') or {}
    eq(det.get('jurisdiction'), 'SG', 'g8 gate details jurisdiction')
    eq(det.get('date'), '2026-03-17', 'g8 gate details date')
    eq(sorted(det.get('missing_dates') or []), ['2026-03-12', '2026-03-13', '2026-03-14', '2026-03-15', '2026-03-16'], 'g8 missing dates')
    eq(det.get('total_groups'), partial_sum, 'g8 partial total groups')
    eq(sorted(det.get('failed_dates') or []), [], 'g8 failed dates empty')
    for day in window:
        r = cli('shadow', 'compare', '--date', day, '--jurisdiction', 'JP')
        eq(r.get('pass'), True, 'g8 jp compare ' + day)
        eq(r.get('groups_compared'), 0, 'g8 jp zero groups ' + day)
    e = cli_err('cutover', 'promote', '--jurisdiction', 'JP', '--date', '2026-03-17', code='SHADOW_GATE_FAILED')
    det = e.get('details') or {}
    eq(det.get('total_groups'), 0, 'g8 jp zero total groups')
    eq(sorted(det.get('missing_dates') or []), [], 'g8 jp no missing dates')
    eq(sorted(det.get('failed_dates') or []), [], 'g8 jp no failed dates')
    rest = window[5:]
    d = cli('ingest', '--file', write_jsonl('g8b.jsonl', sg_day_rows(rest)))
    eq(d.get('accepted'), 10, 'g8 rest accepted')
    total = partial_sum
    for day in rest:
        r = cli('shadow', 'compare', '--date', day, '--jurisdiction', 'SG')
        eq(r.get('pass'), True, 'g8 sg compare ' + day)
        total += r.get('groups_compared', 0)
    if total < 10:
        raise AssertionError('g8 fixture produced fewer than 10 groups: ' + str(total))
    pr = cli('cutover', 'promote', '--jurisdiction', 'SG', '--date', '2026-03-17')
    eq(pr.get('jurisdiction'), 'SG', 'g8 promote jurisdiction')
    eq(pr.get('mode'), 'V3', 'g8 promote mode')
    eq(pr.get('effective_date'), '2026-03-17', 'g8 promote effective_date')
    eq(pr.get('total_groups'), total, 'g8 promote total groups')
    eq(pr.get('window'), window, 'g8 promote window')
    st = cli('cutover', 'status')
    states = {s['jurisdiction']: s for s in (st.get('states') or [])}
    eq(states['SG']['mode'], 'V3', 'g8 status mode')
    eq(states['SG']['effective_date'], '2026-03-17', 'g8 status effective')
    eq(st.get('default_mode'), 'DUAL', 'g8 default mode')
    cli('ingest', '--file', write_jsonl('g8v3.jsonl', [ins('v3-1', amt=100, req='2026-03-20', created='2026-03-20T08:00:00Z')]))
    rec = inbox()['v3-1']
    eq(rec.get('routed_mode'), 'V3', 'g8 v3 routed_mode')
    eq(my_query("SELECT COUNT(*) FROM legacy_instructions WHERE instruction_id='v3-1'")[0][0], 0, 'g8 v3 not written legacy')
    cli('ingest', '--file', write_jsonl('g8dual.jsonl', [ins('du-1', amt=200, req='2026-03-16', created='2026-03-16T08:00:00Z')]))
    rec = inbox()['du-1']
    eq(rec.get('routed_mode'), 'DUAL', 'g8 old shadow day dual mode')
    eq(my_query("SELECT COUNT(*) FROM legacy_instructions WHERE instruction_id='du-1'")[0][0], 1, 'g8 dual written legacy')
    cli_err('rollback', '--jurisdiction', 'SG', '--date', '2026-03-16', '--key', 'r0', code='NOT_CUTOVER')
    cli_err('rollback', '--jurisdiction', 'JP', '--date', '2026-03-17', '--key', 'r0', code='NOT_CUTOVER')
    cli('ingest', '--file', write_jsonl('g8r.jsonl', [ins('r1', amt=100000, req='2026-03-18', created='2026-03-18T08:00:00Z')]))
    eq(inbox()['r1'].get('routed_mode'), 'V3', 'g8 r1 mode')
    cli('pool', 'set', '--bank', 'BANK_01', '--currency', 'USD', '--opening', '500000')
    cid = '2026-03-18:SG:USD'
    cyc = cycle_map(cli('cycle', 'run', '--date', '2026-03-18', '--jurisdiction', 'SG'))
    eq(cyc[cid]['status'], 'SETTLED', 'g8 r1 settled')
    e = cli_err('rollback', '--jurisdiction', 'SG', '--date', '2026-03-18', '--key', 'rb1', code='ROLLBACK_UNSAFE')
    det = e.get('details') or {}
    eq(det.get('pending_entries'), 2, 'g8 unsafe pending entries')
    if len(det.get('sample') or []) < 1:
        raise AssertionError('g8 unsafe sample missing: ' + repr(det))
    eq(my_query('SELECT COUNT(*) FROM legacy_mirror_entries')[0][0], 0, 'g8 unsafe no mirror rows')
    st = cli('cutover', 'status')
    states = {s['jurisdiction']: s for s in (st.get('states') or [])}
    eq(states['SG']['mode'], 'V3', 'g8 unsafe routing stays V3')
    ms = cli('mirror', 'sync')
    eq(ms.get('scanned'), 2, 'g8 mirror scanned')
    eq(ms.get('inserted'), 2, 'g8 mirror inserted')
    eq(ms.get('existing', 0), 0, 'g8 mirror existing')
    rev = cli('reverse', '--cycle-id', cid, '--key', 'rev1')
    eq(rev.get('status'), 'REVERSED', 'g8 reverse status')
    eq(rev.get('replay'), False, 'g8 reverse replay')
    eq(rev.get('entries_reversed'), 2, 'g8 reverse entries')
    e = cli_err('rollback', '--jurisdiction', 'SG', '--date', '2026-03-18', '--key', 'rb1', code='ROLLBACK_UNSAFE')
    det = e.get('details') or {}
    eq(det.get('pending_entries'), 2, 'g8 unsafe after reversal pending entries')
    ms = cli('mirror', 'sync')
    eq(ms.get('scanned'), 4, 'g8 mirror2 scanned')
    eq(ms.get('inserted'), 2, 'g8 mirror2 inserted')
    eq(ms.get('existing'), 2, 'g8 mirror2 existing')
    rb = cli('rollback', '--jurisdiction', 'SG', '--date', '2026-03-18', '--key', 'rb1')
    eq(rb.get('jurisdiction'), 'SG', 'g8 rollback jurisdiction')
    eq(rb.get('date'), '2026-03-18', 'g8 rollback date')
    eq(rb.get('key'), 'rb1', 'g8 rollback key')
    eq(rb.get('mode'), 'LEGACY', 'g8 rollback mode')
    eq(rb.get('entries_reversed'), 4, 'g8 rollback reversed rows')
    eq(rb.get('replay'), False, 'g8 rollback replay')
    rows = my_query('SELECT entry_id, kind, amount_minor, reverses_entry_id, CAST(settlement_date AS CHAR) FROM legacy_mirror_entries ORDER BY entry_id')
    kinds = {}
    for row in rows:
        kinds[row[1]] = kinds.get(row[1], 0) + 1
    eq(kinds, {'SETTLEMENT': 2, 'REVERSAL': 2, 'MIRROR_REVERSAL': 4}, 'g8 mirror kinds')
    eq(sum(r[2] for r in rows), 0, 'g8 mirror net zero')
    rbr = [r for r in rows if r[1] == 'MIRROR_REVERSAL']
    for r in rbr:
        eq(r[0], 'RBR:rb1:' + r[3], 'g8 mirror reversal id')
    st = cli('cutover', 'status')
    states = {s['jurisdiction']: s for s in (st.get('states') or [])}
    eq(states['SG']['mode'], 'LEGACY', 'g8 routing after rollback')
    eq(states['SG']['effective_date'], '2026-03-18', 'g8 routing effective after rollback')
    ls = cli('legacy', 'summary')
    eq(ls.get('mirror_entries'), 8, 'g8 summary mirror entries')
    eq(ls.get('mirror_kinds'), {'SETTLEMENT': 2, 'REVERSAL': 2, 'MIRROR_REVERSAL': 4}, 'g8 summary mirror kinds')
    eq(ls.get('mirror_net_by_jurisdiction'), {'SG': 0}, 'g8 summary mirror net')
    rb2 = cli('rollback', '--jurisdiction', 'SG', '--date', '2026-03-18', '--key', 'rb1')
    eq(rb2.get('replay'), True, 'g8 rollback replay true')
    eq(my_query('SELECT COUNT(*) FROM legacy_mirror_entries')[0][0], 8, 'g8 rollback replay no new rows')
    cli_err('rollback', '--jurisdiction', 'SG', '--date', '2026-03-18', '--key', 'rb2', code='NOT_CUTOVER')
    d = cli('ingest', '--file', write_jsonl('g8post.jsonl', [
        ins('post-1', amt=500, req='2026-03-23', created='2026-03-23T08:00:00Z'),
        ins('post-2', amt=600, req='2026-03-17', created='2026-03-17T08:00:00Z'),
    ]))
    eq(d.get('processed'), 2, 'g8 post processed')
    eq(d.get('accepted'), 2, 'g8 post accepted')
    routed = d.get('routed') or {}
    eq(routed.get('LEGACY'), 1, 'g8 post LEGACY routed')
    eq(routed.get('DUAL'), 1, 'g8 post DUAL routed')
    recs = inbox()
    if 'post-1' in recs:
        raise AssertionError('g8 post-1 should be LEGACY-only and absent from v3 inbox')
    eq(recs['post-2'].get('routed_mode'), 'DUAL', 'g8 post-2 dual routed_mode')
    eq(my_query("SELECT COUNT(*) FROM legacy_instructions WHERE instruction_id IN ('post-1','post-2')")[0][0], 2, 'g8 post both in legacy')
    cyc = cycle_map(cli('cycle', 'run', '--date', '2026-03-23', '--jurisdiction', 'SG'))
    eq(sorted(cyc), [], 'g8 post-1 not visible to v3 cycles')

GROUPS = [
    ('G1 day_cut_holidays', g1),
    ('G2 fx_versions_rounding', g2),
    ('G3 multilateral_netting', g3),
    ('G4 liquidity_gate_pvp', g4),
    ('G5 reversal_outbox_append_only', g5),
    ('G6 backfill_dual_write', g6),
    ('G7 shadow_compare', g7),
    ('G8 cutover_rollback', g8),
]

def main():
    if not os.path.isfile(ORBITA) or not os.access(ORBITA, os.X_OK):
        print('EMPTY SUBMISSION: no executable at ' + ORBITA)
        print('GRADE FAIL 0/8')
        return 1
    passed = 0
    for name, fn in GROUPS:
        try:
            fn()
            passed += 1
            print('GROUP PASS ' + name, flush=True)
        except Exception as e:
            print('GROUP FAIL ' + name + ' :: ' + type(e).__name__ + ': ' + str(e)[:1500], flush=True)
    print('GRADE ' + ('PASS' if passed == len(GROUPS) else 'FAIL') + ' ' + str(passed) + '/' + str(len(GROUPS)), flush=True)
    shutil.rmtree(TMP, ignore_errors=True)
    return 0 if passed == len(GROUPS) else 1

if __name__ == '__main__':
    sys.exit(main())
