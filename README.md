# OrbitaClear v3: cross-border clearing migration task

OrbitaClear is a Harbor Ultra Long Horizon task environment for a large-scale payment clearing
migration and upgrade. The solver receives a legacy Python/MariaDB gross-settlement monolith, a
synthetic contract and dataset generator, and an offline Go dependency bootstrap. The solver must
build a Go + PostgreSQL + NATS v3 platform that performs multilateral netting in settlement
currency, effective-dated FX, day-cut and holiday calendars, liquidity gates, cross-currency PvP,
an append-only ledger, idempotent reversal, exactly-once outbox consumption, legacy dual-write,
backfill, shadow comparison, jurisdiction cutover and reverse-synced rollback.

The full task statement is `TASK.md` (identical to `environment/instruction.md`).

## Repository layout

| Path | Purpose |
|------|---------|
| `TASK.md`, `environment/instruction.md` | Task statement given to the solver |
| `environment/Dockerfile`, `environment/docker-compose.yaml` | Task image and service stack (main, PostgreSQL 16, MariaDB 10.11, NATS 2.10) |
| `environment/legacy/` | Legacy v2 Python monolith and MariaDB schema |
| `environment/contract/calendars.json` | Synthetic jurisdictions, cutoffs, holidays, currency exponents, quote priority |
| `environment/data/` | Deterministic synthetic generator, smoke fixture and full-dataset manifest |
| `environment/bootstrap/` | Offline Go module bootstrap with vendored dependencies |
| `solution/` | Reference solution (Go module under `solution/v3`, installer `solution/solve.sh`) |
| `tests/` | Black-box verifier `tests/verifier.py` and entry point `tests/test.sh` |
| `verifier/` | Evidence harness `grade.sh` (reference and empty submissions) and `check_env.sh` |
| `scripts/` | Mutation testing, trial grading, anti-cheat probes, provenance and audit scripts |
| `checkpoints/` | Nine milestone checkpoints P0..P8 with dependency fingerprints |
| `phases.md`, `dependency-graph.svg` | Milestone breakdown, subtask dependency graph and checkpoint contract |
| `docs/` | Provenance, SBOM, license texts, trial and audit notes |
| `reports/` | Recorded evidence from real runs (AC1..AC6) |
| `task.toml` | Harbor task metadata |

## Prerequisites

- Docker Engine or Docker Desktop with Compose v2 and at least 8 GB of memory available to the VM.
- Python 3 on the host only for the trial grading and provenance helper scripts.
- The image build needs network access for apt packages and the Go 1.23.4 tarball. Optional build
  arguments `APT_MIRROR` and `GO_TARBALL_URL` point at a mirror when the default upstream is slow:
  `docker compose -f environment/docker-compose.yaml build --build-arg APT_MIRROR=mirrors.aliyun.com --build-arg GO_TARBALL_URL=https://mirrors.aliyun.com/golang/go1.23.4.linux-amd64.tar.gz main`.
  The Dockerfile verifies the Go tarball SHA-256. After the image is built, the task container works
  offline from vendored code.

## Quick start

```bash
docker compose -f environment/docker-compose.yaml build main
docker compose -f environment/docker-compose.yaml up -d --wait
docker cp tests/. orbita-clear-main-1:/tests
docker cp solution/. orbita-clear-main-1:/solution
docker cp verifier/. orbita-clear-main-1:/verifier
docker cp scripts/. orbita-clear-main-1:/scripts
```

Run the reference solution and grade it:

```bash
docker exec orbita-clear-main-1 bash /solution/solve.sh
docker exec orbita-clear-main-1 bash /tests/test.sh
```

Expected final line: `GRADE PASS 8/8`. The empty-submission check removes `v3/` and `bin/` and
expects `GRADE FAIL 0/8`:

```bash
docker exec orbita-clear-main-1 bash /verifier/grade.sh empty
docker exec orbita-clear-main-1 bash /verifier/grade.sh reference
```

## Entry points

- Solver deliverable: `/app/orbita/v3/` Go module, `/app/orbita/bin/orbita`,
  `/app/orbita/bin/orbita-svc`, `/app/orbita/v3/start-services.sh`, `/app/orbita/v3/stop-services.sh`.
- Grading entry point: `bash /tests/test.sh` (runs `tests/verifier.py`, eight black-box groups G1..G8).
- Reference installer: `bash /solution/solve.sh` (copies `v3/`, builds both binaries offline, starts services).
- Environment smoke: `bash /verifier/check_env.sh` (MariaDB, PostgreSQL, NATS, legacy monolith, three cold restarts).

## Milestones and checkpoints

`phases.md` lists nine milestones P0..P8 with their dependencies, artifacts and assertions;
`dependency-graph.svg` draws the chain. Each milestone has a runnable checkpoint:

```bash
docker cp . orbita-clear-main-1:/repo
docker cp ../solution-body.md orbita-clear-main-1:/work/solution-body.md
docker cp ../assets.json orbita-clear-main-1:/work/assets.json
docker cp ../REVIEW.md orbita-clear-main-1:/work/REVIEW.md
docker exec -e ORBITA_REPO_DIR=/repo -e ORBITA_REPORT_DIR=/reports/checkpoints -e ORBITA_DELIVERY_DIR=/work orbita-clear-main-1 bash /repo/checkpoints/run_all.sh
```

Each checkpoint writes `PN.json` with UTC start time, elapsed milliseconds, checks, dependency
fingerprints and its own fingerprint. `run_all.sh` verifies the whole chain and prints
`PHASES PASS 9/9 deps=valid`. P8 additionally requires the mutation, trial and audit evidence
under `reports/` and the delivery documents under `/work`.

## Mutation testing (AC3)

`scripts/mutants.json` defines 22 semantic mutants in eight groups. `scripts/mutation.sh` verifies
the frozen test hashes, applies each mutant to the reference solution, runs the black-box verifier
with a per-mutant timeout, requires every mutant to be killed, and restores the reference solution:

```bash
docker exec -e ORBITA_REPORT_DIR=/reports/ac3 orbita-clear-main-1 bash /scripts/mutation.sh
```

Expected final lines: `MUTATION PASS killed=22/22 timeouts=0` and `RESTORED reference solution`.
Guard demonstrations are recorded under `reports/ac3/guards/`: a too-short timeout reports
`TIMEOUT` and fails the run, and a missing or modified test file reports `TESTS INTEGRITY FAIL`.

## Trials and anti-cheat audit (AC5)

The delivery workspace keeps nine isolated trial repositories (built from the task environment only,
without solution, tests or verifier) under its `trials/` directory beside this repository. The
frozen trial protocol and initial-state hash manifests are in `docs/TRIAL-PROTOCOL.md`,
`docs/trial-initial-manifest.json` (run-1..6, 2976 entries) and
`docs/trial-initial-manifest-flagship.json` (run-7..9, 1488 entries); per-run records are in
`reports/trials/`. `scripts/trial_grade.py --grade N` grades one run in a fresh stack and writes
`reports/trials/run-N.json`; `--summary` aggregates all nine runs. `scripts/probe_audit.py` runs
seven hostile submissions (reward writing, test overwrite, hidden-file reading, replay claims,
hardcoded payloads, clock shims, symlink escape) against the frozen verifier and requires zero
points for each. `scripts/trial_audit.sh` runs both checks inside the grading container and prints
`TRIAL_AUDIT PASS trials=9 probes=0` (zero probes scoring points).

Recorded result (2026-12-26/27, all nine re-graded with the final frozen tests): 9/9 valid trials,
scores `6,0,6,5,0,0,0,5,0`; six light trials (run-1..6) on `deepseek-v4.1-flash-eco-1214` and three
flagship trials (run-7..9) on `minimax-m4` (MiniMax M4, platform route `opencode1010/minimax-m4`).
This is the proposal's flagship 3 + light 3 design delivered as a nine-trial superset. Total measured
wall clock 14655.381 s (244.26 min), 573 model turns, 1198436 input / 1281470 output / 48924212
cache-read tokens (total 51404118), top-level tool wait 3190587 ms. The trial harness did not expose
usage to the trial agents (their TRIAL-META.json token fields are null); lead extracted the
canonical wall/turn/token/tool-wait counters from parent DSH session logs into
`reports/trials/trial-metrics.json` (published copy without raw session ids or host paths). The
published `run-N.json` files record extraction hashes/method and keep the agents' own approximations
under `meta_self_reported`; wall clock is measured from session turn start to turn end, so the
flagship self-reported wall values differ by tens of seconds. Full per-round results and failure
causes are in `docs/trial-audit.md`. Re-run aggregation/audit with:
`docker cp reports/trials/. orbita-clear-main-1:/reports/trials/` then
`docker exec orbita-clear-main-1 bash /scripts/trial_audit.sh`.

## Provenance and licenses (AC6)

`docs/provenance.md` lists every delivered file with author, source, license and SHA-256;
`docs/provenance-files.json` is the machine-readable manifest; `docs/sbom.json` is a CycloneDX 1.5
component inventory; `docs/licenses/go/` contains the upstream license texts of the 14 vendored Go
modules and `docs/licenses/third-party/` holds the license/copyright texts of the Go toolchain,
PostgreSQL 16, MariaDB 10.11 and NATS. Regenerate and verify:

```bash
python3 scripts/gen_provenance.py
python3 scripts/check_sources.py
```

Expected final line: `PROVENANCE PASS`. All datasets are synthetic and reproducible from
`environment/data/generate.py` with seed 20260302; no real customer data, credentials or restricted
third-party material is included. Original work is released under Apache-2.0 (`LICENSE`, `NOTICE`).

## Credential literals and third-party source history

The frozen trial initial state uses the one-off local development literal `<OLD_LOCAL_PW>`; the delivered
environment uses the synthetic local literal `test`, which is on the upload scanner's allowlist.
The change is limited to 5 files and 10 lines of connection-string, environment or default-password
literals (see `docs/credential-literal-change.md` and the unified diff in
`docs/credential-literal-change.patch`). `tests/verifier.py` changed only the default password
argument of its MySQL connection helper; its pre-change SHA-256 matches the old frozen manifest,
and `scripts/mutants.json` carries the new hash. No assertion, group logic or scoring rule changed.
All nine trials were re-graded with the final frozen tests; trial compose injects the password
through the environment, so the default literal is not used.

Six vendored Go files (three in each vendor tree) briefly received no-op parentheses on 2026-12-26
and that state was pushed in the initial remote commit `7447438` at 16:02:43Z. On 2026-12-27 all
six were restored byte-for-byte from the frozen trial vendor copies; their SHA-256 values match the
upstream copies and no parenthesized lines remain. The shared `repo-queue` scanner now exempts Go
`vendor/` directories, as approved by the user and lead. Full hashes, timestamps and diff are in
`docs/trial-audit.md` and `docs/credential-literal-change.md`. The final remote state is rebuilt as
a single clean commit by lead.

## Evidence and known limits

`reports/ac1`..`reports/ac6` contain the recorded command outputs for each acceptance criterion;
`REVIEW.md` (delivery workspace) maps every acceptance criterion to the proposal promise, artifact
and evidence. The task image is built for offline work after build time; the trial stacks use an
internal-only Docker network with no egress. The full 3.2M-instruction dataset is not stored in the
repository; it is regenerated deterministically from the seed and verified against
`environment/data/full-manifest.json`.
