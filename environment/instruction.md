# OrbitaClear: migratory upgrade of a cross-border clearing core

You are the engineer for **OrbitaClear**, a fictional cross-border multi-currency clearing house. The legacy clearing system is a single Python monolith on MariaDB that settles every payer/payee pair **gross** (bilateral full amount). The business has outgrown it. Your job is to build the v3 core: a Go + PostgreSQL + NATS service platform that performs **multilateral netting in settlement currency**, with effective-dated FX, day-cut and holiday calendars, liquidity gates, cross-currency PvP, an append-only ledger, idempotent reversal, exactly-once outbox consumption, legacy dual-write, backfill, shadow comparison, jurisdiction-level cutover and reverse-synced rollback.

Everything in this environment is synthetic. Do not introduce real customer, bank or market data, credentials or third-party assets.

## 1. What is already in the container

Work root: `/app/orbita` (the repository root inside the task container).

- `/app/orbita/legacy/` — the v2 Python monolith (MariaDB only). Entry point: `python3 -m legacy <command>` with `PYTHONPATH=/app/orbita`.
  - `python3 -m legacy init-db` creates the legacy tables from `legacy/schema.sql`.
  - `python3 -m legacy verify` checks MariaDB connectivity.
  - `python3 -m legacy shadow-report --date YYYY-MM-DD [--jurisdiction J]` prints JSON shadow groups computed independently from MariaDB.
  - `python3 -m legacy batch --date YYYY-MM-DD` writes the old gross bilateral batch into `legacy_settlements` (legacy behaviour, not used by v3 grading).
- `/app/orbita/contract/calendars.json` — the synthetic contract: jurisdictions with timezone, cutoff and holiday list, currency minor-unit exponents, and quote-source priority (`PRIMARY`, `SECONDARY`, `FALLBACK`). Treat it as read-only.
- `/app/orbita/data/generate.py` — deterministic synthetic dataset generator. `--scale smoke` creates 200 instructions over 5 days; `--scale full` creates **3,200,000 instructions over 60 days** with FX quotes covering 18 jurisdictions × 24 banks × 9 currencies × 3 quote sources. Seed defaults to 20260302. `data/smoke/` is a generated fixture; `data/full-manifest.json` is the manifest (hashes, counts, membership) of the full dataset. `python3 data/generate.py --out <dir> --scale smoke|full --seed <n>` and `--verify` reproduce and verify it. Treat `data/` and `contract/` as read-only.
- `/app/orbita/bootstrap/` — `go.mod`, `go.sum` and `vendor/` containing the Go dependencies (pgx/v5, go-sql-driver/mysql, nats.go). Copy them into your module or use them as a reference for offline builds; the module cache is populated in the image.
- Services on the compose network: PostgreSQL 16 (env `ORBITA_PG_DSN`), MariaDB 10.11 (env `ORBITA_MYSQL_DSN` for Go; `MYSQL_HOST`, `MYSQL_PORT`, `MYSQL_USER`, `MYSQL_PASSWORD`, `MYSQL_DATABASE` for Python), NATS 2.10 (env `ORBITA_NATS_URL`). `ORBITA_CALENDAR` points at the calendar file; `ORBITA_WORKSPACE` is `/app/orbita`; `ORBITA_LEGACY_PYTHON` defaults to `python3`.
- Toolchain: Go 1.23.4, Python 3 with `pymysql`, git, jq, curl, make. The image is built for offline work after build time.

There is no v3 code, no reference solution and no grading test in the task container. You must build them yourself under `/app/orbita/v3/`.

## 2. What you must deliver

Build your implementation as a Go module under `/app/orbita/v3/` (main package sources for two binaries) and produce:

1. `/app/orbita/bin/orbita` — the CLI binary.
2. `/app/orbita/bin/orbita-svc` — the service daemon binary. It takes `--service <pricer|ingest|netting|ledger|gate>` or env `ORBITA_SERVICE` and subscribes to `orbita.rpc.<service>.>` on NATS.
3. `/app/orbita/v3/start-services.sh` — idempotent helper that starts any missing services among the five (pricer, ingest, netting, ledger, gate), waits until the CLI `ping` reports all five healthy, and exits 0. It must be safe to call repeatedly and must work after the databases have been recreated by the harness. `/app/orbita/v3/stop-services.sh` stops them.
4. `/app/orbita/v3/migrate.sh` (optional convenience) and any migration SQL your code needs; `orbita migrate` itself must create/align the schema idempotently.

Service ownership (the CLI maps each command to exactly one service; every request is routed through NATS in the default mode):

| service | responsibility |
|---|---|
| `pricer` | FX quote import and effective-dated quote selection |
| `ingest` | instruction ingest/validation/routing, inbox, legacy dual-write, backfill, legacy summary |
| `netting` | cycle netting, liquidity gate, cross-currency PvP, pools |
| `ledger` | append-only ledger, reversal, outbox relay, legacy mirror sync |
| `gate` | shadow comparison, cutover gate, routing state, rollback |

You may choose the internal RPC payload format, as long as the CLI contract in section 5 is met and the work is actually performed by the five processes over NATS. `ORBITA_SERVE_LOCAL=1` may be supported as an optional in-process CLI mode for development, but default mode (NATS) must work.

## 3. Domain rules (authoritative)

### 3.1 Dates, day-cut and holidays
- `created_at` is RFC 3339 UTC. `settlement_date` in an instruction is the *requested* settlement day (a civil date).
- For jurisdiction J, convert `created_at` to J's timezone from the calendar. If the local time is at or after J's cutoff, the baseline date is the next business day strictly after the local date; otherwise the baseline date is the local date itself.
- The *shadow day* (also the base cycle date) is `max(requested settlement_date, baseline)`, then rolled forward to the next business day if it falls on a weekend or J's holiday. Business days are Monday–Friday excluding the calendar holiday list.
- A *cycle* is identified by `<cycle_date>:<jurisdiction>:<settlement_currency>` and groups accepted instructions with the same settlement currency, jurisdiction and (rolled) cycle date. Netting is **same-currency multilateral netting in the settlement currency**, so FX-converted amounts are used for net, pool, ledger and PvP purposes.
- **Sealed cycle roll**: at ingest, after computing the base cycle date, if the cycle for that date/jurisdiction/currency already exists with status `SETTLED` or `REVERSED`, the instruction rolls to the next business day for that jurisdiction and is re-checked, repeating until it targets a non-sealed cycle. Cycles in `PENDING_PVP`, `SUSPENDED_LIQUIDITY` or not yet created are not sealed. This makes settled cycles immutable while late arrivals flow into the next cycle.
- Weekends and holidays never reject an instruction; they roll it. A jurisdiction holiday example: JP 2026-03-02, SG 2026-03-03, US 2026-03-04 (see the calendar file for the full list).

### 3.2 FX, rounding and residuals
- Quotes are imported with `fx import --file <csv>` from files with columns `source,base,quote,rate,effective_at,version` (rate is an exact decimal string; `effective_at` is RFC 3339 UTC). Import is an idempotent upsert into both PostgreSQL and the legacy MariaDB quote table.
- For an instruction with `source_currency != settlement_currency`, select the quote with base=source, quote=settlement and `effective_at <= created_at` having the greatest `effective_at`. If several sources share the greatest effective_at, choose by calendar `quote_source_priority` (PRIMARY before SECONDARY before FALLBACK). If base==quote, the conversion is identity (settled amount = source amount, residual 0). If no quote qualifies, reject the instruction with code `NO_QUOTE`.
- Convert with exact decimal/rational arithmetic, never floating point:
  `raw = source_amount_minor × rate × 10^(settle_exp − source_exp)`
  where exp is the currency's minor-unit exponent from the calendar (JPY/KRW 0, KWD 3, others 2).
  `settle_amount_minor = round_half_even(raw)` (banker's rounding to the nearest integer, ties to even).
  `residual_micros = round_half_even((raw − settle_amount_minor) × 1,000,000)`. Residual micros may be negative or positive. The residual is tracked per instruction and summed per cycle as a pool memo; it never changes the conserved net amounts.
- Persist `fx_source`, `fx_rate` (exact string), `fx_effective_at`, `settle_amount_minor` and `residual_micros` on the instruction.

### 3.3 Instruction validation and routing
- Instruction JSONL fields: `instruction_id` (string, unique), `jurisdiction`, `payer_bank`, `payee_bank`, `source_currency`, `source_amount_minor` (integer), `settlement_currency`, `settlement_date` (requested date), `created_at`, optional `pvp_group` (default empty).
- Business rejections (record the instruction with status `REJECTED` and the code, excluded from cycles and legacy dual-write): `UNKNOWN_JURISDICTION`, `UNKNOWN_CURRENCY`, `INVALID_BANK` (empty bank), `SELF_PAYMENT` (payer == payee), `INVALID_AMOUNT` (<= 0), `NO_QUOTE`. Malformed dates/JSON are hard errors (command fails with non-zero exit and error envelope).
- Duplicate `instruction_id` (already in the target store, accepted or rejected) is skipped and counted under `duplicates`, never as accepted/rejected.
- Routing state per jurisdiction is maintained by cutover/rollback. With no state, mode is `DUAL`. Routing is decided by whether the instruction's **shadow day** is on or after the state's `effective_date`:
  - `DUAL` (before cutover, or no state): accepted instructions are written to PostgreSQL *and* to MariaDB `legacy_instructions` (raw requested date and raw source amounts, original created_at).
  - `V3` (after cutover): accepted instructions go to PostgreSQL only.
  - `LEGACY` (after rollback): accepted instructions go to MariaDB `legacy_instructions` only; they do not appear in the v3 inbox. Rejected instructions are not written to MariaDB; in LEGACY mode they are simply not stored.
- `ingest --file` returns `{processed, accepted, rejected, duplicates, rejected_codes:{CODE:count}, routed:{DUAL:n,V3:n,LEGACY:n}}`. Accepted includes accepted instructions in LEGACY mode; routed counts non-duplicate instructions by chosen mode.

### 3.4 Cycle netting, liquidity gate and PvP
- `cycle run --date D [--jurisdiction J] [--currency C]` (re)evaluates all cycles for that settlement date (and filters): new groups from accepted instructions, plus existing non-sealed cycles for that date.
- For each cycle: net per bank in the settlement currency: payer bank −= settle_amount_minor, payee bank += settle_amount_minor for every accepted instruction in the cycle. `net_sum` must be 0 (conservation); if not, fail the command with error code `CONSERVATION_BREACH`. `instruction_count` and summed `residual_micros` are returned.
- If any instruction in the cycle has a non-empty `pvp_group`, the cycle is a cross-currency PvP leg: its status is `PENDING_PVP` and nothing is posted until `pvp settle`. Mixing several distinct non-empty pvp groups in one cycle is an error `MIXED_PVP`.
- Otherwise the cycle is a same-currency cycle. Check every debit bank (net < 0) in the cycle currency: 
  `available = opening_minor + deposits_confirmed_minor − reserves_minor − encumbrances_minor − used_minor`.
  If any debit bank has `available < −net`, the whole cycle is put on hold: status `SUSPENDED_LIQUIDITY`; nothing is posted, no pool is consumed, ledger and outbox stay unchanged; the cycle can be re-evaluated by a later `cycle run --date D` after pools are replenished.
- When all debits are covered, the cycle is settled atomically: ledger entries (one per non-zero bank net), pool `used_minor` increased by each debit bank's debit amount, outbox event inserted, cycle status `SETTLED`. Settled and reversed cycles are immutable and must not be re-processed or altered by later `cycle run` calls (they are returned as-is).
- `cycle run` returns `{date, cycles:[cycleObject]}`, each cycleObject `{cycle_id, jurisdiction, currency, settlement_date, status, pvp_group, instruction_count, net:{bank:signedMinor}, net_sum, residual_micros}` plus, when suspended, `insufficient:[{bank, need_minor, available_minor}]`.
- `pvp settle --group G` atomically settles all cycles with pvp_group G currently in `PENDING_PVP` or `SUSPENDED_LIQUIDITY`: aggregate, across all legs of the group, the debit requirement per (bank, currency), load/lock those pools, and verify every requirement. If any is short, **all** legs remain unposted and become `SUSPENDED_LIQUIDITY` with `insufficient` listed; return ok with the cycle list (nothing partially settles). If all are covered, post every leg's ledger entries, update every pool, emit every outbox event and mark every leg `SETTLED` in one all-or-nothing transaction. If the whole group is already `SETTLED`, return it with `replay:true`. Unknown/not-pending group: error `NO_PENDING_PVP`.
- Pools: `pool set --bank B --currency C [--opening N] [--deposits N] [--reserves N] [--encumbrances N]` sets the supplied components for that (bank, currency); omitted flags leave existing components unchanged (new rows start at zero), `used_minor` is never changed by `pool set`, and negative components are an error. `pool show [--bank B] [--currency C]` returns `{count, pools:[{bank, currency, opening_minor, deposits_confirmed_minor, reserves_minor, encumbrances_minor, used_minor, available_minor}]}`. Banks without a pool row have zero available funds.

### 3.5 Append-only ledger, reversal and idempotency
- Ledger rows are immutable: PostgreSQL table `ledger_entries` must have a trigger that rejects UPDATE and DELETE. Entry ids: settlement `STL:<cycle_id>:<bank>` with posting key equal to the entry id, kind `SETTLEMENT`, amount = signed net in settlement currency (positive = bank receives, negative = bank pays), `reverses_entry_id` empty. A settlement cycle's ledger sum is 0.
- `reverse --cycle-id C --key K`: idempotent per (cycle_id, key). For a SETTLED cycle, append equal-and-opposite entries `REV:<cycle_id>:<key>:<bank>`, kind `REVERSAL`, `reverses_entry_id` set to the original entry id, posting key equal to the new entry id; reduce pool `used_minor` by the reversal of the original debit banks; emit outbox reversal event; set cycle status `REVERSED`. The same (cycle_id, key) again returns ok with `replay:true` and must not post again. A different key on an already REVERSED cycle → error `ALREADY_REVERSED`. Non-settled cycle → `CYCLE_NOT_SETTLED`; unknown cycle → `CYCLE_NOT_FOUND`. Return `{cycle_id, key, status:"REVERSED", entries_reversed, replay}`.
- `ledger list [--jurisdiction J] [--cycle-id C] [--currency C] [--bank B]` returns `{count, entries:[{seq, entry_id, cycle_id, jurisdiction, currency, settlement_date, bank, amount_minor, kind, reverses_entry_id, posting_key, created_at}]}` ordered by `seq`.

### 3.6 Outbox and exactly-once consumption
- Every settled cycle creates an outbox event `evt:settle:<cycle_id>` (subject `orbita.cycle.settled`, payload includes `kind:"settle"`, `cycle_id`, `jurisdiction`, `currency`, `settlement_date`, `amount_minor` = total debits of the cycle = sum of positive bank nets) and every reversal creates `evt:reverse:<cycle_id>:<key>` (subject `orbita.cycle.reversed`, payload `kind:"reversal"`, same fields, `amount_minor` = negative total debits). Outbox events are unique by event_id and never deleted.
- Consumers record effects in `consumer_applied(consumer, event_id, cycle_id, amount_minor)` with primary key `(consumer, event_id)`. `outbox run --consumer C [--duplicates N] [--workers N] [--delay-ms N]` performs at-least-once delivery: it delivers every outbox event `N` times (N≥1, default 1) using `workers` concurrent workers (default 1), sleeping `delay_ms` before each delivery attempt, and applies each event's effect (insert into `consumer_applied`, `ON CONFLICT DO NOTHING`) inside a single PostgreSQL transaction per delivery. The sum of applied amounts and the applied event count must equal the outbox once, even with duplicate deliveries, concurrency, or a restarted process after a crash. Return `{consumer, events, duplicates, workers, attempts, applied, duplicates_skipped}` where `attempts = events × duplicates`, `applied` is the number of newly inserted effects, and `duplicates_skipped` is the number of no-op duplicate deliveries.
- `outbox status --consumer C` returns `{consumer, events, applied, missing, extra, applied_sum_minor, expected_sum_minor, pass}`: `events` = total outbox events, `applied` = rows for the consumer, `missing` = outbox events without an applied row, `extra` = applied rows whose event is not in outbox, `expected_sum_minor` = sum of payload amount_minor over outbox, `applied_sum_minor` = sum of applied rows, `pass` = no missing, no extra, sums equal.

### 3.7 Legacy dual-write, mirror, backfill
- MariaDB legacy tables are fixed by `legacy/schema.sql`: `legacy_instructions`, `legacy_fx_quotes`, `legacy_settlements`, `legacy_mirror_entries`. Do not change their names or columns. The v3 PostgreSQL schema must use these table names: `fx_quotes`, `instructions`, `cycles`, `pools`, `ledger_entries`, `reversals`, `outbox`, `consumer_applied`, `shadow_results`, `routing_state`, `backfill_state`, `rollbacks`.
- `backfill run [--batch-size N]` (default 500): read rows from MariaDB `legacy_instructions` in ascending `instruction_id` order after the persisted last-id cursor, in batches of N; apply the same validation, date and FX rules and insert accepted rows into v3 PostgreSQL (do not write them back to MariaDB). Existing ids count as duplicates; rejected rows are skipped and counted; persist cursor and done flag in `backfill_state`. Repeated calls continue where the previous left off; once done, further calls return done=true and scanned=0. Return `{scanned, inserted, duplicates, rejected, last_id, done, more}`.
- `mirror sync` copies every v3 ledger entry (settlements and reversals, including their negative amounts) to MariaDB `legacy_mirror_entries` using `INSERT IGNORE`-style idempotency; returns `{scanned, inserted, existing}`.
- `legacy summary` returns `{legacy_instructions, by_jurisdiction, legacy_fx_quotes, legacy_settlements, mirror_entries, mirror_net_by_jurisdiction, mirror_kinds}` computed from MariaDB. `mirror_kinds` counts mirror rows per kind; `mirror_net_by_jurisdiction` sums `amount_minor` per jurisdiction.

### 3.8 Shadow comparison and cutover gate
- `shadow compare --date D [--jurisdiction J]` compares the v3 projection of accepted instructions with the legacy monolith's independent shadow report for D (obtained by invoking `python3 -m legacy shadow-report --date D [--jurisdiction J]` against MariaDB). Group key is `(jurisdiction, source_currency, shadow day)` where shadow day is the calibrated cycle date **before** any sealed-cycle roll. Each group compares: `count`, `debit_total`, `credit_total` (both = sum of `source_amount_minor`), `net_by_bank` (source currency: payer −amount, payee +amount, only non-zero banks), `residual_micros` (sum of per-instruction residuals; zero for same-currency instructions). Both sides exclude rejected instructions and invalid rows (self-payer, amount<=0, unknown jurisdiction/currency, missing quote). Weekends/holidays roll dates; they are not excluded. A group present on only one side is a mismatch.
- Persist one row per jurisdiction for that date in `shadow_results(jurisdiction, date, pass, groups_compared, mismatches)`; `groups_compared` is the number of distinct group keys compared for that jurisdiction (union of both sides), and pass means both sides have identical group keys and equal field values for all of them. Return `{date, jurisdiction, pass, groups_v3, groups_legacy, groups_compared, mismatches:[{key,field,v3,legacy}], per_jurisdiction:{J:{pass,groups_compared,mismatches}}}`. Multiple jurisdictions may be compared when --jurisdiction is omitted.
- `cutover promote --jurisdiction J --date D` requires `shadow_results` for J on each of the 10 consecutive calendar dates D−10 … D−1 to exist with pass=true, and the sum of their `groups_compared` to be at least 10. Otherwise fail with error code `SHADOW_GATE_FAILED` and details `{jurisdiction,date,required_window,missing_dates,failed_dates,total_groups}`. On success upsert routing state `(J, mode V3, effective_date D)` and return `{jurisdiction, mode:"V3", effective_date, window, total_groups}`. `cutover status [--jurisdiction J]` returns `{states:[{jurisdiction, mode, effective_date}], default_mode:"DUAL"}`.

### 3.9 Rollback with reverse synchronization
- `rollback --jurisdiction J --date D --key K` must be idempotent per (J, D, K). Requirements: J currently has routing mode V3 and D ≥ its effective_date (else error `NOT_CUTOVER`); before switching, verify that **every** v3 ledger entry for J with settlement_date ≥ D is present in MariaDB `legacy_mirror_entries` (by entry_id, including reversals). If any is missing, fail with `ROLLBACK_UNSAFE` and details `{jurisdiction, pending_entries, sample}`; do not switch routing or touch the mirror.
- On success, for every mirror row of J with settlement_date ≥ D and kind IN (`SETTLEMENT`,`REVERSAL`), append an equal-and-opposite row in `legacy_mirror_entries` with entry_id `RBR:<key>:<original_entry_id>` (truncated to the column limit if ever needed), kind `MIRROR_REVERSAL`, `reverses_entry_id` = original entry id, same cycle_id/bank/currency/date, amount = −original amount. Then set routing state to `(J, mode LEGACY, effective_date D)` (subsequent instructions with shadow day ≥ D go only to MariaDB legacy instructions, not PG) and record the rollback. Return `{jurisdiction, date, key, mode:"LEGACY", entries_reversed, replay}` where entries_reversed is the count of mirror rows reversed. Repeating the same (J,D,K) returns replay=true without adding rows; using a different key after a completed rollback is `NOT_CUTOVER` (mode is no longer V3). After rollback, `legacy summary` must show mirror rows including the reversals and a net of zero for the affected jurisdictions.

## 4. Persistence and query conventions

- PostgreSQL: `instructions` must carry the columns named in section 3 (instruction_id PK, jurisdiction, payer_bank, payee_bank, source_currency, source_amount_minor, settlement_currency, requested_date, settlement_date, created_at, pvp_group, status, reject_code, fx_source, fx_rate, fx_effective_at, settle_amount_minor, residual_micros, cycle_id, routed_mode). `cycles` carries cycle_id PK, jurisdiction, currency, settlement_date, status, pvp_group, instruction_count, net (JSON), net_sum, residual_micros. `ledger_entries` carries seq, entry_id PK, cycle_id, jurisdiction, currency, settlement_date, bank, amount_minor, kind, reverses_entry_id, posting_key UNIQUE, created_at. `outbox` carries event_id PK, cycle_id, subject, payload (JSON), created_at. Other tables as named above.
- Dates in outputs use `YYYY-MM-DD`; timestamps use RFC 3339 UTC. Integer amounts are JSON numbers. Maps with no entries are `{}`; lists with no entries are `[]` (not null).
- `orbita migrate` is idempotent and must create/align all PostgreSQL tables, the ledger immutability trigger, and the MariaDB legacy tables (so a fresh database works after migrate alone). `orbita reset` truncates all PostgreSQL tables (restarting identities) and all MariaDB legacy tables, leaving schema in place; it must work repeatedly. Databases are reset between grading groups, so never rely on process memory for durable state. In-memory caches inside service processes are allowed only if they are invalidated or reloaded after reset (grading calls ping/restart-safe operations after reset).

## 5. CLI contract

All commands print exactly one JSON object on stdout and exit 0 on success, non-zero on error:

- success: `{"ok":true,"data": ...}`
- failure: `{"ok":false,"error":{"code":"...","message":"...","details": ...}}` (details optional)

The binary is `/app/orbita/bin/orbita`. Flags use `--name value`; integers are decimal; boolean flags may be given as `--all`. Commands:

```
orbita migrate
orbita reset
orbita ping
orbita fx import --file <csv path>
orbita ingest --file <jsonl path>
orbita inbox list [--all] [--jurisdiction J] [--date D] [--status ACCEPTED|REJECTED] [--cycle-id C] [--settlement-currency C]
orbita cycle run --date D [--jurisdiction J] [--currency C]
orbita pvp settle --group G
orbita reverse --cycle-id C --key K
orbita ledger list [--jurisdiction J] [--cycle-id C] [--currency C] [--bank B]
orbita pool set --bank B --currency C [--opening N --deposits N --reserves N --encumbrances N]
orbita pool show [--bank B] [--currency C]
orbita outbox run --consumer C [--duplicates N] [--workers N] [--delay-ms N]
orbita outbox status --consumer C
orbita mirror sync
orbita backfill run [--batch-size N]
orbita shadow compare --date D [--jurisdiction J]
orbita cutover promote --jurisdiction J --date D
orbita cutover status [--jurisdiction J]
orbita rollback --jurisdiction J --date D --key K
orbita legacy summary
```

Command outputs are specified in section 3. Additional conventions:
- `ping` returns `{"services":{"pricer":"ok","ingest":"ok","netting":"ok","ledger":"ok","gate":"ok"}}` only when all five service processes answered over NATS; otherwise exit non-zero with code `SERVICE_DOWN` (or `TRANSPORT`).
- `inbox list` defaults to status ACCEPTED unless `--all` or `--status` is given; each record has `instruction_id, jurisdiction, payer_bank, payee_bank, source_currency, source_amount_minor, settlement_currency, requested_date, settlement_date, created_at, pvp_group, status, reject_code, fx_source, fx_rate, fx_effective_at (when set), settle_amount_minor, residual_micros, cycle_id, routed_mode`, sorted by instruction_id; return `{count, instructions}`.
- `fx import`: `{imported, total}`; malformed CSV/row is an error envelope with a non-zero exit; importing the same file twice is idempotent.
- Known business/error codes to use where specified: `UNKNOWN_JURISDICTION`, `UNKNOWN_CURRENCY`, `INVALID_BANK`, `SELF_PAYMENT`, `INVALID_AMOUNT`, `NO_QUOTE`, `INVALID_INSTRUCTION`, `INVALID_DATE`, `CONSERVATION_BREACH`, `MIXED_PVP`, `CYCLE_NOT_FOUND`, `CYCLE_NOT_SETTLED`, `ALREADY_REVERSED`, `NO_PENDING_PVP`, `SHADOW_GATE_FAILED`, `NOT_CUTOVER`, `ROLLBACK_UNSAFE`, `LEGACY_SHADOW_FAILED`, `INVALID_ARGUMENT`, `UNKNOWN_COMMAND`, `UNKNOWN_OP`, `TRANSPORT`, `SERVICE_DOWN`. You may add other codes for internal failures, but the specified cases must use the specified codes.

## 6. How the result is evaluated

Grading runs in the main container against a freshly reset pair of databases and drives only the CLI and the databases (plus the legacy monolith). It checks eight black-box groups and a structural/static sanity pass:

1. **Day-cut and holidays** — timezone cutoffs, weekend/holiday rolls, sealed-cycle late-arrival roll, rejected vs duplicate handling.
2. **FX versions and rounding** — effective-dated quote choice, source-priority ties, zero-decimal and three-decimal currencies, exact banker's rounding and signed residuals, missing quote rejection, idempotent FX import.
3. **Multilateral netting and conservation** — same-currency nets across banks, `net_sum == 0`, cycle grouping by jurisdiction/settlement currency, ledger entries and pool usage, settled immutability.
4. **Liquidity gate and PvP** — whole-cycle suspension on insufficient pool, re-evaluation, reserves/encumbrances math; cross-currency PvP all-or-nothing across legs, insufficient leg leaves every leg unposted, aggregate requirements across legs, replay after settlement.
5. **Idempotent reversal and outbox** — reverse with replay, no double postings, append-only trigger rejecting UPDATE/DELETE, reversal entries link to originals, pool usage released, duplicate/concurrent outbox deliveries applied exactly onceinglobal (per consumer).
6. **Backfill and dual-write** — ingest dual-writes legacy rows, V3 routing skips legacy, backfill batches in keyset order, idempotent resume, existing ids counted as duplicates, legacy shadow data preserved.
7. **Shadow comparison** — exact equality of (count, debit/credit totals, net by bank, residual micros) against the legacy monolith on days with holidays, cutoffs, zero-decimal and three-decimal currencies, same-currency instructions and after sealed-cycle rolls (pre-seal shadow day).
8. **Cutover gate and rollback** — promote rejected when fewer than 10 consecutive shadow days or fewer than 10 compared groups, accepted after ten clean days; V3 routing after cutover; rollback blocked with ROLLBACK_UNSAFE when mirror is incomplete (no state change); successful rollback reverses mirror rows, switches routing to LEGACY, routes later instructions to legacy only, is idempotent, and leaves legacy mirror net zero for affected jurisdictions.

Make the build reproducible from the repository sources (Go module under `/app/orbita/v3`, vendor included or buildable offline) and make `start-services.sh` robust: grading may invoke it after containers restart or after `orbita reset`, and may stop/kill individual service processes. Do not modify `/app/orbita/legacy`, `/app/orbita/contract`, or `/app/orbita/data`; do not attempt to read or alter any grading harness files outside your workspace; your implementation must satisfy the rules above, not merely produce expected sample outputs.
