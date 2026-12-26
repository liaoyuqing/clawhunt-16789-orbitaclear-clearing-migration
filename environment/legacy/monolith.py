#!/usr/bin/env python3
"""OrbitaClear v2 legacy monolith (bilateral gross settlement, MariaDB).

This module is an independent reference implementation of the day-cut, quote
selection, decimal conversion and residual rules that the Go v3 core must match
during shadow comparison. It reads only MariaDB and the synthetic calendar
contract, never PostgreSQL.
"""
import argparse
import json
import os
import sys
from datetime import date, datetime, time, timedelta, timezone
from decimal import Decimal, ROUND_HALF_EVEN
from pathlib import Path
from zoneinfo import ZoneInfo

try:
    import pymysql
except ImportError:  # pragma: no cover
    pymysql = None

WORKSPACE = Path(__file__).resolve().parent.parent
SCHEMA_PATH = Path(__file__).resolve().parent / "schema.sql"


def calendar_path():
    return Path(os.environ.get("ORBITA_CALENDAR", str(WORKSPACE / "contract" / "calendars.json")))


def load_calendar():
    return json.loads(calendar_path().read_text(encoding="utf-8"))


def db_config():
    return dict(
        host=os.environ.get("MYSQL_HOST", "mariadb"),
        port=int(os.environ.get("MYSQL_PORT", "3306")),
        user=os.environ.get("MYSQL_USER", "orbita"),
        password=os.environ.get("MYSQL_PASSWORD", "test"),
        database=os.environ.get("MYSQL_DATABASE", "orbita"),
        charset="utf8mb4",
        autocommit=True,
    )


def connect():
    if pymysql is None:
        raise RuntimeError("pymysql is required")
    return pymysql.connect(**db_config())


def is_business(cfg, holiday_set, d):
    return d.weekday() < 5 and d.isoformat() not in holiday_set


def next_business_after(cfg, holiday_set, d):
    cur = d + timedelta(days=1)
    for _ in range(400):
        if is_business(cfg, holiday_set, cur):
            return cur
        cur += timedelta(days=1)
    return cur


def roll_to_business(cfg, holiday_set, d):
    cur = d
    for _ in range(400):
        if is_business(cfg, holiday_set, cur):
            return cur
        cur += timedelta(days=1)
    return cur


def normalize_date(cal, jur, requested, created_utc):
    """Same rule as the published contract (calendar timezone, cutoff, holidays)."""
    cfg = cal["jurisdictions"][jur]
    holidays = set(cfg["holidays"])
    tz = ZoneInfo(cfg["timezone"])
    local = created_utc.astimezone(tz)
    local_date = local.date()
    hh, mm = [int(x) for x in cfg["cutoff"].split(":")]
    cutoff_dt = datetime.combine(local_date, time(hh, mm), tzinfo=tz)
    if local >= cutoff_dt:
        base = next_business_after(cfg, holidays, local_date)
    else:
        base = local_date
    d = max(requested, base)
    return roll_to_business(cfg, holidays, d)


def source_rank(cal, source):
    order = cal.get("quote_source_priority", [])
    try:
        return order.index(source)
    except ValueError:
        return len(order) + 10


def select_quote(cur, cal, base, quote, created_naive):
    """Effective-dated quote at created_at; ties broken by configured source priority."""
    cur.execute(
        "SELECT source, rate_text, effective_at FROM legacy_fx_quotes WHERE base=%s AND quote=%s AND effective_at <= %s ORDER BY effective_at DESC",
        (base, quote, created_naive),
    )
    rows = cur.fetchall()
    best = None
    best_rank = 10 ** 9
    for source, rate_text, eff in rows:
        if best is None or eff > best[2]:
            best = (source, rate_text, eff)
            best_rank = source_rank(cal, source)
        elif eff == best[2]:
            r = source_rank(cal, source)
            if r < best_rank:
                best = (source, rate_text, eff)
                best_rank = r
    return best


def convert_minor(amount_minor, rate_text, src_exp, dst_exp):
    rate = Decimal(rate_text)
    raw = Decimal(amount_minor) * rate * (Decimal(10) ** (dst_exp - src_exp))
    rounded = int(raw.quantize(Decimal("1"), rounding=ROUND_HALF_EVEN))
    residual = int(((raw - Decimal(rounded)) * Decimal(1000000)).quantize(Decimal("1"), rounding=ROUND_HALF_EVEN))
    return rounded, residual


def created_to_utc(created):
    if created.tzinfo is None:
        return created.replace(tzinfo=timezone.utc)
    return created.astimezone(timezone.utc)


def build_shadow(cal, cur, target_date, jur_filter=None):
    """Group legacy instructions by (jurisdiction, source currency, shadow day)."""
    cur.execute(
        "SELECT instruction_id, jurisdiction, payer_bank, payee_bank, source_currency, source_amount_minor, settlement_currency, settlement_date, created_at FROM legacy_instructions ORDER BY instruction_id"
    )
    groups = {}
    for (_iid, jur, payer, payee, src_cur, amount, settle_cur, req, created) in cur.fetchall():
        if payer == payee or amount is None or int(amount) <= 0:
            continue
        if jur not in cal["jurisdictions"]:
            continue
        if src_cur not in cal["currencies"] or settle_cur not in cal["currencies"]:
            continue
        if jur_filter and jur != jur_filter:
            continue
        created_utc = created_to_utc(created)
        sd = normalize_date(cal, jur, req, created_utc)
        if sd.isoformat() != target_date:
            continue
        residual = 0
        if src_cur != settle_cur:
            q = select_quote(cur, cal, src_cur, settle_cur, created)
            if q is None:
                continue
            _, residual = convert_minor(int(amount), q[1], cal["currencies"][src_cur], cal["currencies"][settle_cur])
        key = (jur, src_cur, target_date)
        g = groups.setdefault(
            key,
            {
                "jurisdiction": jur,
                "currency": src_cur,
                "date": target_date,
                "count": 0,
                "debit_total": 0,
                "credit_total": 0,
                "net_by_bank": {},
                "residual_micros": 0,
            },
        )
        g["count"] += 1
        g["debit_total"] += int(amount)
        g["credit_total"] += int(amount)
        g["net_by_bank"][payer] = g["net_by_bank"].get(payer, 0) - int(amount)
        g["net_by_bank"][payee] = g["net_by_bank"].get(payee, 0) + int(amount)
        g["residual_micros"] += residual
    out = sorted(groups.values(), key=lambda g: (g["jurisdiction"], g["currency"], g["date"]))
    for g in out:
        g["net_by_bank"] = {k: g["net_by_bank"][k] for k in sorted(g["net_by_bank"])}
    return out


def cmd_shadow_report(args):
    cal = load_calendar()
    conn = connect()
    try:
        with conn.cursor() as cur:
            groups = build_shadow(cal, cur, args.date, (args.jurisdiction or "").upper() or None)
    finally:
        conn.close()
    print(json.dumps({"date": args.date, "jurisdiction": (args.jurisdiction or "").upper(), "groups": groups}, sort_keys=True))
    return 0


def cmd_batch(args):
    """Legacy gross bilateral batch: every payer->payee pair is settled in full."""
    cal = load_calendar()
    conn = connect()
    try:
        with conn.cursor() as cur:
            cur.execute(
                "SELECT jurisdiction, payer_bank, payee_bank, source_currency, source_amount_minor, settlement_date, created_at FROM legacy_instructions ORDER BY instruction_id"
            )
            instrs = cur.fetchall()
            groups = {}
            for (jur, payer, payee, src_cur, amount, req, created) in instrs:
                if payer == payee or amount is None or int(amount) <= 0:
                    continue
                if jur not in cal["jurisdictions"] or src_cur not in cal["currencies"]:
                    continue
                created_utc = created_to_utc(created)
                sd = normalize_date(cal, jur, req, created_utc)
                if sd.isoformat() != args.date:
                    continue
                gross = groups.setdefault((jur, src_cur), {})
                gross[(payer, payee)] = gross.get((payer, payee), 0) + int(amount)
            cur.execute("DELETE FROM legacy_settlements WHERE batch_date=%s AND kind='GROSS_BILATERAL'", (args.date,))
            rows = 0
            total = 0
            for (jur, ccy), gross in sorted(groups.items()):
                for (payer, payee), amount in sorted(gross.items()):
                    cur.execute(
                        "INSERT INTO legacy_settlements (instruction_id, payer_bank, payee_bank, currency, amount_minor, rate, settlement_date, batch_date, kind, created_at) VALUES (%s,%s,%s,%s,%s,%s,%s,%s,%s,%s)",
                        ("GROSS:" + jur + ":" + ccy + ":" + payer + ">" + payee,
                         payer, payee, ccy, amount, 0, args.date, args.date, "GROSS_BILATERAL", datetime.utcnow()),
                    )
                    rows += 1
                    total += amount
            group_count = len(groups)
    finally:
        conn.close()
    print(json.dumps({"date": args.date, "kind": "GROSS_BILATERAL", "groups": group_count, "rows": rows, "gross_total_minor": total}, sort_keys=True))
    return 0


def cmd_init_db(_args):
    if pymysql is None:
        print("pymysql is required", file=sys.stderr)
        return 2
    sql_text = SCHEMA_PATH.read_text(encoding="utf-8")
    conn = connect()
    try:
        with conn.cursor() as cur:
            for stmt in sql_text.split(";"):
                s = stmt.strip()
                if s:
                    cur.execute(s)
    finally:
        conn.close()
    print("LEGACY INIT OK")
    return 0


def cmd_verify(_args):
    conn = connect()
    try:
        with conn.cursor() as cur:
            cur.execute("SELECT VERSION()")
            ver = cur.fetchone()[0]
            cur.execute("SELECT COUNT(*) FROM legacy_instructions")
            n = cur.fetchone()[0]
    finally:
        conn.close()
    print("LEGACY PASS mariadb=ok version=%s legacy_instructions=%s" % (ver, n))
    return 0


def main(argv=None):
    parser = argparse.ArgumentParser(prog="legacy", description="OrbitaClear v2 legacy monolith")
    sub = parser.add_subparsers(dest="command", required=True)
    sub.add_parser("init-db")
    sub.add_parser("verify")
    p_shadow = sub.add_parser("shadow-report")
    p_shadow.add_argument("--date", required=True)
    p_shadow.add_argument("--jurisdiction", default="")
    p_shadow.set_defaults(func=cmd_shadow_report)
    p_batch = sub.add_parser("batch")
    p_batch.add_argument("--date", required=True)
    p_batch.set_defaults(func=cmd_batch)
    args = parser.parse_args(argv)
    try:
        if args.command == "init-db":
            return cmd_init_db(args)
        if args.command == "verify":
            return cmd_verify(args)
        return args.func(args)
    except Exception as exc:  # noqa: BLE001
        print(json.dumps({"ok": False, "error": str(exc)}), file=sys.stderr)
        return 1


if __name__ == "__main__":
    sys.exit(main())