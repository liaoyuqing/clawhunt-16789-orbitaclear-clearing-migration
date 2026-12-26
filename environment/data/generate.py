#!/usr/bin/env python3
"""Deterministic synthetic dataset generator for OrbitaClear.

All data is synthetic. No real accounts, payments, customers, or market quotes
are used. Full scale produces 60 days / 3,200,000 instructions and FX quotes for
all 18 jurisdictions x 24 banks x 9 currencies x 3 quote sources.
"""
import argparse
import hashlib
import json
import os
import random
import sys
import time
from datetime import date, datetime, timedelta, timezone
from decimal import Decimal, ROUND_HALF_EVEN
from pathlib import Path

SCALES = {
    "smoke": {"days": 5, "instructions": 200},
    "full": {"days": 60, "instructions": 3_200_000},
}
START_DATE = date(2026, 3, 2)
DEFAULT_SEED = 20260302

JURISDICTIONS = ["SG", "HK", "JP", "US", "GB", "DE", "FR", "NL", "AE", "CH", "AU", "CA", "CN", "KR", "MY", "TH", "IN", "SA"]
BANKS = ["BANK_%02d" % i for i in range(1, 25)]
CURRENCIES = ["USD", "EUR", "GBP", "JPY", "CNY", "HKD", "SGD", "KRW", "KWD"]
SOURCES = ["PRIMARY", "SECONDARY", "FALLBACK"]
# Synthetic USD value of one currency unit; used only to derive plausible cross rates.
USD_VALUE = {
    "USD": Decimal("1.0"), "EUR": Decimal("1.08"), "GBP": Decimal("1.27"),
    "JPY": Decimal("0.0067"), "CNY": Decimal("0.139"), "HKD": Decimal("0.128"),
    "SGD": Decimal("0.74"), "KRW": Decimal("0.00073"), "KWD": Decimal("3.26"),
}


def derive_seed(seed, scale, stream):
    h = hashlib.sha256(("%d:%s:%s" % (seed, scale, stream)).encode("ascii")).digest()
    return int.from_bytes(h[:8], "big")


def sha256_file(path):
    h = hashlib.sha256()
    with open(path, "rb") as f:
        while True:
            chunk = f.read(4 * 1024 * 1024)
            if not chunk:
                break
            h.update(chunk)
    return h.hexdigest()


def fx_effective_dates(days):
    return [START_DATE - timedelta(days=1), START_DATE + timedelta(days=days // 2), START_DATE + timedelta(days=days - 1)]


def generate_fx(out_dir, scale, seed):
    days = SCALES[scale]["days"]
    dates = fx_effective_dates(days)
    rows = []
    for eff in dates:
        for source in SOURCES:
            for base in CURRENCIES:
                for quote in CURRENCIES:
                    if base == quote:
                        continue
                    tag = "%s|%s|%s|%s|%s|%d" % (seed, scale, source, base, quote, eff.toordinal())
                    digest = hashlib.sha256(tag.encode("ascii")).digest()
                    jitter_bp = (int.from_bytes(digest[:2], "big") % 201) - 100  # -100..100 bp
                    cross = USD_VALUE[base] / USD_VALUE[quote]
                    drift = Decimal("1") + Decimal(jitter_bp + (eff - dates[0]).days * 3) / Decimal("10000")
                    rate = (cross * drift).quantize(Decimal("0.00000001"), rounding=ROUND_HALF_EVEN)
                    if rate <= 0:
                        rate = Decimal("0.00000001")
                    rows.append({
                        "source": source, "base": base, "quote": quote, "rate": format(rate, "f"),
                        "effective_at": datetime(eff.year, eff.month, eff.day, tzinfo=timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ"),
                        "version": "%s-%s" % (eff.strftime("%Y%m%d"), source.lower()),
                    })
    ranks = {s: i for i, s in enumerate(SOURCES)}
    rows.sort(key=lambda r: (r["effective_at"], ranks[r["source"]], r["base"], r["quote"]))
    path = Path(out_dir) / "fx.csv"
    with open(path, "w", encoding="ascii", newline="\n") as f:
        f.write("source,base,quote,rate,effective_at,version\n")
        for r in rows:
            f.write("%s,%s,%s,%s,%s,%s\n" % (r["source"], r["base"], r["quote"], r["rate"], r["effective_at"], r["version"]))
    return len(rows)


def generate_instructions(out_dir, scale, seed):
    cfg = SCALES[scale]
    days, total = cfg["days"], cfg["instructions"]
    rng = random.Random(derive_seed(seed, scale, "instructions"))
    per_day = [total // days + (1 if i < total % days else 0) for i in range(days)]
    path = Path(out_dir) / "instructions.jsonl"
    seq = 0
    with open(path, "w", encoding="ascii", newline="\n") as f:
        for di in range(days):
            day = START_DATE + timedelta(days=di)
            day_start = datetime(day.year, day.month, day.day, tzinfo=timezone.utc)
            for _ in range(per_day[di]):
                seq += 1
                jur = JURISDICTIONS[rng.randrange(18)]
                p = rng.randrange(24)
                q = rng.randrange(23)
                if q >= p:
                    q += 1
                payer, payee = BANKS[p], BANKS[q]
                src_i = rng.randrange(9)
                dst_i = rng.randrange(8)
                if dst_i >= src_i:
                    dst_i += 1
                # 1 in 8 instructions settles in source currency (zero residual path).
                if rng.random() < 0.125:
                    dst_i = src_i
                src_cur, settle_cur = CURRENCIES[src_i], CURRENCIES[dst_i]
                # Log-uniform-looking amounts between 1.00 and 5,000,000.00 minor units.
                amount = int(100 * (10 ** (rng.random() * 4.7)))
                created = day_start + timedelta(seconds=rng.randrange(86400))
                requested = day + timedelta(days=rng.randrange(0, 4))
                iid = "IC-%08d" % seq
                line = (
                    '{"instruction_id":"%s","jurisdiction":"%s","payer_bank":"%s","payee_bank":"%s",'
                    '"source_currency":"%s","source_amount_minor":%d,"settlement_currency":"%s",'
                    '"settlement_date":"%s","created_at":"%s","pvp_group":""}\n'
                ) % (iid, jur, payer, payee, src_cur, amount, settle_cur,
                     requested.isoformat(), created.strftime("%Y-%m-%dT%H:%M:%SZ"))
                f.write(line)
    return seq


def build_manifest(out_dir, scale, seed, days, fx_count, instr_count, elapsed_ms):
    out = Path(out_dir)
    manifest = {
        "schema": "orbita-clear-dataset/1",
        "seed": seed,
        "scale": scale,
        "note": "Fully synthetic benchmark data generated from a fixed seed; no real production data.",
        "days": days,
        "start_date": START_DATE.isoformat(),
        "end_date": (START_DATE + timedelta(days=days - 1)).isoformat(),
        "members": {
            "jurisdictions": JURISDICTIONS,
            "jurisdictions_count": len(JURISDICTIONS),
            "banks": BANKS,
            "banks_count": len(BANKS),
            "currencies": CURRENCIES,
            "currencies_count": len(CURRENCIES),
            "quote_sources": SOURCES,
            "quote_sources_count": len(SOURCES),
        },
        "instruction_count": instr_count,
        "fx_quote_count": fx_count,
        "fx_effective_dates": [d.isoformat() for d in fx_effective_dates(days)],
        "generation_elapsed_ms": elapsed_ms,
        "files": {
            "instructions.jsonl": {"sha256": sha256_file(out / "instructions.jsonl"), "bytes": os.path.getsize(out / "instructions.jsonl")},
            "fx.csv": {"sha256": sha256_file(out / "fx.csv"), "bytes": os.path.getsize(out / "fx.csv")},
        },
    }
    (out / "manifest.json").write_text(json.dumps(manifest, indent=2, sort_keys=True) + "\n", encoding="utf-8")
    return manifest


def verify(out_dir):
    out = Path(out_dir)
    manifest = json.loads((out / "manifest.json").read_text(encoding="utf-8"))
    ok = True
    for name, meta in manifest["files"].items():
        p = out / name
        actual_sha = sha256_file(p) if p.exists() else None
        actual_bytes = p.stat().st_size if p.exists() else None
        match = actual_sha == meta["sha256"] and actual_bytes == meta["bytes"]
        ok = ok and match
        print("FILE %s sha256_match=%s bytes_match=%s" % (name, actual_sha == meta["sha256"], actual_bytes == meta["bytes"]))
    with open(out / "instructions.jsonl", "rb") as f:
        lines = sum(1 for _ in f)
    with open(out / "fx.csv", "rb") as f:
        fx_rows = sum(1 for _ in f) - 1
    counts_ok = lines == manifest["instruction_count"] and fx_rows == manifest["fx_quote_count"]
    print(json.dumps({"verified": bool(ok and counts_ok), "instruction_count": lines, "fx_quote_count": fx_rows,
                      "manifest_instruction_count": manifest["instruction_count"],
                      "manifest_fx_quote_count": manifest["fx_quote_count"]}, sort_keys=True))
    return 0 if (ok and counts_ok) else 1


def main(argv=None):
    parser = argparse.ArgumentParser(description="OrbitaClear deterministic synthetic dataset generator")
    parser.add_argument("--out", required=True)
    parser.add_argument("--scale", choices=sorted(SCALES), default="full")
    parser.add_argument("--seed", type=int, default=DEFAULT_SEED)
    parser.add_argument("--verify", action="store_true", help="verify an existing output directory against its manifest")
    args = parser.parse_args(argv)
    out = Path(args.out)
    if args.verify:
        return verify(out)
    out.mkdir(parents=True, exist_ok=True)
    t0 = time.time()
    cfg = SCALES[args.scale]
    fx_count = generate_fx(out, args.scale, args.seed)
    instr_count = generate_instructions(out, args.scale, args.seed)
    elapsed_ms = int((time.time() - t0) * 1000)
    manifest = build_manifest(out, args.scale, args.seed, cfg["days"], fx_count, instr_count, elapsed_ms)
    print(json.dumps({"generated": True, "scale": args.scale, "seed": args.seed, "instruction_count": instr_count,
                      "fx_quote_count": fx_count, "days": cfg["days"], "elapsed_ms": elapsed_ms,
                      "instructions_sha256": manifest["files"]["instructions.jsonl"]["sha256"]}, sort_keys=True))
    return 0


if __name__ == "__main__":
    sys.exit(main())
