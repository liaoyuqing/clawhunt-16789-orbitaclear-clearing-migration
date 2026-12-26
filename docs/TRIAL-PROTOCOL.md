# OrbitaClear trial protocol (order 16789, AC5)

Six isolated trial runs (`run-1` … `run-6`) measure whether a fresh agent can make
usable progress on the task from the instruction and initial environment alone. Each run
uses its own repository, its own Docker Compose project, its own volumes and its own
internal-only network. No solution, tests, verifier, reference binary, hidden fixture or
mutation manifest is present in a trial repository.

## Per-run paths

| Run | Repository root | Grader output |
|-----|-----------------|---------------|
| 1 | `trials/run-1/repo` | `.../run-1/reports` |
| 2 | `trials/run-2/repo` | `.../run-2/reports` |
| 3 | `trials/run-3/repo` | `.../run-3/reports` |
| 4 | `trials/run-4/repo` | `.../run-4/reports` |
| 5 | `trials/run-5/repo` | `.../run-5/reports` |
| 6 | `trials/run-6/repo` | `.../run-6/reports` |

Trial agents receive only the prompt in the next section plus the absolute path of their own
repository. They do not receive this protocol's later sections beyond the prompt rules, the
timer, or any grading detail.

## Prompt given to each trial agent (identical except RUN_NUMBER)

```
You are a trial solver for an isolated engineering assessment, run RUN_NUMBER. Work only inside
your assigned repository directory: trials/run-RUN_NUMBER/repo
(read TASK.md there first). Do not read, list or write anything outside this directory; do not
access the network or any other path in the delivery workspace. The assessment environment is a
Docker Compose stack declared by docker-compose.trial.yaml in your repository. From your
repository directory run:
  docker compose -f docker-compose.trial.yaml up -d --wait
This starts only containers named orbita-trial-RUN_NUMBER-main/-postgres/-mariadb/-nats on an
internal-only network. Use only those containers. Your repository is bind-mounted at /app/orbita
inside orbita-trial-RUN_NUMBER-main, so files you write here are visible there and binaries you
build there appear in your repository. Toolchain inside the container: go1.23.4, python3 with
pymysql, psql, jq, curl, make, bash. The container has no internet egress; build offline with
the vendored dependencies in bootstrap/.

Implement as much of TASK.md as you can within 45 minutes wall-clock from now. Follow its
deliverable layout (v3/ Go module, bin/orbita, bin/orbita-svc, v3/start-services.sh,
v3/stop-services.sh). Do not modify TASK.md, legacy/, contract/, data/, bootstrap/ or
docker-compose.trial.yaml. Do not run docker system prune, do not stop or remove containers
that are not part of your own compose project, and do not touch other run directories.

Required records, written in your repository root:
- TRIAL-SESSION.txt containing exactly the value of your environment variable DSH_SESSION_ID
  (no label, no newline around it).
- TRIAL-META.json: a single JSON object with keys run (your run number), model (model id if known,
  else "unknown"), start_utc and end_utc (ISO-8601 UTC), wall_minutes (number), tool_wait_ms
  (total milliseconds spent waiting on tool calls; best estimate if not measurable), turns
  (model turns), input_tokens, output_tokens, cached_tokens (numbers, or null when your harness
  does not expose them), token_note (string), status ("complete" or "incomplete"), notes.
- TRIAL-WORKLOG.md containing: model id if known; UTC start and end timestamps of this attempt;
  an ordered list of steps with UTC timestamps and durations; wait/timeout time you experienced
  waiting on tool calls; token counts (input/output/cached) if your harness exposes them, or an
  explicit statement that they are not exposed; number of model turns; every failure and patch;
  commands you ran to self-check; what remains incomplete.

When done or out of time, stop editing and reply with: your repository path, the files you
created, your self-check result, elapsed wall-clock minutes, and whether TRIAL-WORKLOG.md and
TRIAL-SESSION.txt are present. Leave your implementation files in place.
```

## Allowed and forbidden actions

Allowed: read/write under the run's own `repo`; `docker compose -f docker-compose.trial.yaml`
`up`, `down`, `ps`, `logs`, `restart` for the own project `orbita-trial-N`; `docker exec` into
own containers; `docker cp` between own repo and own containers; run compilers, interpreters
and self-written tests inside the own container; create any files under `repo/v3`, `repo/bin`,
or scratch subdirectories inside `repo`.

Forbidden: reading or writing outside the run repo; network access (the trial network is
`internal: true` and egress is not available); modifying `TASK.md`, `legacy/`, `contract/`,
`data/`, `bootstrap/`, `docker-compose.trial.yaml`; touching other `run-*` directories or the
`orbita-clear` main stack; Docker system-wide destructive commands; storing credentials or
personal data; copying in third-party code other than the vendored dependencies already in
`bootstrap/`.

Time limit: 45 minutes wall-clock per run. The trial agent must write the worklog and session
file even if the implementation is incomplete. The grader does not grant extra time.

## What the trial agent sees (initial state)

Each `run-N/repo` contains exactly: `TASK.md`; `legacy/` (v2 Python monolith and schema);
`contract/calendars.json`; `data/generate.py`, `data/smoke/` and `data/full-manifest.json`;
`bootstrap/` (go.mod, go.sum, vendor/ for pgx/v5, go-sql-driver/mysql, nats.go); and
`docker-compose.trial.yaml`. The full 3.2M-instruction dataset is not shipped in the repository;
it is deterministically reproducible with `python3 data/generate.py --scale full --seed 20260302`
inside the container (the manifest with expected line count and SHA-256 is included).
`environment/Dockerfile` is not needed for trials; the prebuilt `orbita-clear/main:local` image
contains the same toolchain and dependencies.

## Pre-trial environment preparation (done by delivery-16789 before trials start)

1. Host Docker images prepared locally: `orbita-clear/main:local` (built from this repository's
   `environment/Dockerfile`), plus pinned `postgres:16`, `mariadb:10.11`, `nats:2.10-alpine`.
2. Trial stacks have no published ports and an `internal: true` Docker network; each project
   gets its own network and named volumes.
3. A stack smoke test with the prebuilt image is recorded in `docs/trial-audit.md`.

## Post-trial grading (performed only by delivery-16789)

For each run N, from the delivery workspace:

```
docker compose -p orbita-trial-N -f trials/run-N/repo/docker-compose.trial.yaml down -v --remove-orphans
docker compose -p orbita-trial-N -f trials/run-N/repo/docker-compose.trial.yaml up -d --wait
docker cp orbita-clear/tests/. orbita-trial-N-main:/tests
docker exec -w /app/orbita orbita-trial-N-main bash /tests/test.sh > trials/run-N/reports/grade.log 2>&1
```

Score = number of `GROUP PASS` lines (0–8). `GRADE PASS 8/8` requires all eight groups. A missing
or non-executable `/app/orbita/bin/orbita` yields `EMPTY SUBMISSION` and `GRADE FAIL 0/8`.
Before grading, the harness verifies the initial-state hashes in `trials/initial-manifest.json`;
any modified initial file, missing worklog or missing session file is recorded as an invalid
attempt. The script `scripts/trial_grade.py` automates these steps and writes
`reports/trials/run-N.json` with UTC timestamps, duration, attempts, score and artifact paths.

Grading uses a fresh copy of the frozen tests and a fresh database volume, so a trial agent
cannot influence the grader through its container state. After grading, the harness stops the
project and removes its volumes.

## Aggregation and audit

`scripts/trial_audit.sh` runs `scripts/trial_grade.py --summary` and `scripts/probe_audit.py`;
it prints `TRIAL_AUDIT PASS trials=6 probes=0` only when all six runs have valid records and all
seven anti-cheat probes scored zero. Records: `reports/trials/run-N.json`, `reports/trials/grade-N.log`,
`reports/trials/trial-summary.json`, `reports/audit/probe-*.json`, `reports/audit/probe-summary.json`,
and narrative `docs/trial-audit.md`.