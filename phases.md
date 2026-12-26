# OrbitaClear v3 delivery phases (P0–P8)

This document is the milestone breakdown for the Harbor Ultra Long Horizon task. Each phase has
an executable checkpoint in `checkpoints/PN/check.sh`; all nine run through
`checkpoints/run_all.sh` and must print `PHASES PASS 9/9 deps=valid`. Every checkpoint emits
`reports/checkpoints/PN.json` with explicit expected/actual JSON assertions, the fingerprints of
its upstream phases (`dep_fingerprints`) and its own content fingerprint (`fingerprint`). The
validator recomputes the dependency chain, so a stale or missing upstream result is a failure.

| Phase | Milestone | Depends on | Primary outputs | Executable checkpoint asserts |
|-------|-----------|------------|-----------------|------------------------------|
| P0 | Contract and frozen inputs | — | `TASK.md`, `environment/instruction.md`, `environment/contract/calendars.json`, `environment/data/smoke/`, `task.toml`, Docker/compose/build inputs | Contract is one document, names the five RPC services and key error codes; 18 synthetic jurisdictions, 9 currencies, 3 quote priorities; smoke manifest has 200 instructions; environment contains no solution/tests; Harbor metadata and build inputs exist. |
| P1 | Money, FX versions, rounding, day cut | P0 | pricer service, FX import/quote selection, calendar/day-cut helpers, G1+G2 groups | G1: cutoff boundary, weekend and synthetic holiday roll, sealed-cycle roll. G2: effective-at version choice, PRIMARY>SECONDARY>FALLBACK ties, half-even ties, zero/three-decimal currencies, residual micros, NO_QUOTE. |
| P2 | Instruction ingest, routing and dual write | P1 | ingest service, CLI inbox, DUAL legacy writes, reject codes | Dedicated fixture: one valid USD→SGD instruction accepted and dual-written exactly once; one self-payment rejected and absent from both v3 inbox and legacy; settled SGD cycle shows two-bank net ±13500 and two ledger rows. |
| P3 | Multilateral netting and conservation | P2 | netting service, cycle run, pool accounting, settlement event | G3: USD/EUR/JPY nets computed from FX-converted settlement amounts; every cycle sums to zero; pool `used` equals debit net; late arrival to a sealed cycle rolls to next business day; re-running is idempotent; outbox events and expected sum match. |
| P4 | Liquidity gate and cross-currency PvP | P3 | liquidity availability, suspension/top-up, atomic PvP group | G4: available = opening + deposits − reserves − encumb − used; short cycle is suspended with zero postings and explicit shortage; top-up releases it; PvP is all-or-nothing across USD/EUR; failed PvP leaves both cycles pending and no ledger rows; replay returns `replay=true` without new postings; mixed groups rejected. |
| P5 | Append-only ledger, reversal, outbox idempotency | P4 | ledger service, reversal chains, outbox consumers, mirror sync | G5: UPDATE/DELETE on `ledger_entries` rejected by trigger; reversal rows are equal and opposite, linked via `reverses_entry_id`, and return used funds; reversal replay idempotent; outbox concurrent workers apply each event once; missing/extra consumer rows fail; client crash mid-run recovers without duplicates. |
| P6 | Legacy backfill, outbox, shadow comparison | P5 | backfill keyset, legacy summary, independent legacy shadow projection | G6: DUAL legacy writes and rejected rows counted correctly; backfill walks MariaDB in keyset batches without duplication; legacy summary reports per-kind counts and totals. G7: shadow comparison flags tampered and missing legacy groups; per-jurisdiction result rows recorded. |
| P7 | Jurisdiction cutover and reverse rollback | P6 | cutover gate, routing state, rollback with mirror precheck | G8: cutover refuses a window with missing/failed/under-ten compared groups; passes after ten clean days and routes SG to V3 on/after effective date; rollback refuses while unsynced v3 entries exist; synced rollback reverse-syncs eight mirror rows, records route LEGACY, and replays idempotently; later instructions go LEGACY-only then DUAL again. |
| P8 | Grading, mutation, trial, audit and packaging | P0–P7 | `tests/`, `verifier/`, `scripts/mutation.sh`, `scripts/trial_audit.sh`, `scripts/check_sources.py`, reports ac1–ac6, delivery body/assets/review | All P0–P7 JSON checkpoints green; frozen test hashes and 22-mutant coverage; AC1/AC2/AC3 evidence logs contain the exact PASS lines; six trial records carry UTC timing, wait milliseconds, token counters, attempts and scores; seven probes blocked; `PROVENANCE PASS`; packaged delivery files exist. |

## Subtask dependencies

```
P0 contract
  └─> P1 money/FX/holidays
        └─> P2 ingest/dual-write
              └─> P3 netting/conservation
                    └─> P4 liquidity/PvP
                          └─> P5 ledger/reversal/outbox
                                └─> P6 backfill/shadow
                                      └─> P7 cutover/rollback
                                            └─> P8 grade/mutation/trials/audit/package
```

Every phase also feeds P8's evidence audit. `dependency-graph.svg` renders the same chain;
P8's `dep_fingerprints` contains all eight upstream fingerprints.

## Checkpoint contract

- Command: `ORBITA_REPO_DIR=/repo ORBITA_REPORT_DIR=/reports/checkpoints bash /repo/checkpoints/run_all.sh`
  inside the running Harbor main container with the repository mounted at `/repo` (read-only).
- P1–P7 run the same frozen black-box groups used by grading, resetting databases via the public
  `orbita reset` command before each group. They do not import reference code; they call the
  delivered CLI and inspect PostgreSQL/MariaDB through the documented tables.
- P8 re-runs `scripts/mutation_apply.py verify` against `scripts/mutants.json`, reads the AC1–AC6
  evidence logs, and runs `scripts/check_sources.py`.
- Final line on success: `PHASES PASS 9/9 deps=valid` (exit 0). Any failed assertion, missing phase
  or stale upstream fingerprint prints `PHASES FAIL ...` and exits non-zero.

## Execution and timing record

The authoritative per-phase UTC start, elapsed milliseconds and assertion payload are recorded in
`reports/checkpoints/PN.json`. Trial timing, wait durations and token counters are recorded per
run in `reports/trials/run-N.json` and summarized in `docs/trial-audit.md`; the trial worklogs
inside each submitted trial record the same values as observed by the trial agent.

## License

Self-authored task material, released under Apache-2.0 (see `docs/provenance.md`).
