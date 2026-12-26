#!/usr/bin/env bash
# Environment smoke and cold-restart check. Requires the reference binaries to be installed.
set -uo pipefail
ROOT="${ORBITA_WORKSPACE:-/app/orbita}"
ORBITA="$ROOT/bin/orbita"
fail() { echo "ENV FAIL $*"; exit 1; }
MYSQL_HOST="${MYSQL_HOST:-mariadb}" MYSQL_PORT="${MYSQL_PORT:-3306}" MYSQL_USER="${MYSQL_USER:-orbita}" MYSQL_PASSWORD="${MYSQL_PASSWORD:-test}" MYSQL_DATABASE="${MYSQL_DATABASE:-orbita}" python3 -c 'import os, pymysql; c=pymysql.connect(host=os.environ["MYSQL_HOST"], port=int(os.environ["MYSQL_PORT"]), user=os.environ["MYSQL_USER"], password=os.environ["MYSQL_PASSWORD"], database=os.environ["MYSQL_DATABASE"]); cur=c.cursor(); cur.execute("SELECT 1"); assert cur.fetchone()[0]==1; c.close()' || fail mariadb
psql "$ORBITA_PG_DSN" -X -q -At -v ON_ERROR_STOP=1 -c 'SELECT 1' >/dev/null || fail pg
python3 -c 'import os, socket, urllib.parse as u; p=u.urlparse(os.environ["ORBITA_NATS_URL"]); s=socket.create_connection((p.hostname, p.port or 4222), timeout=5); s.close()' || fail nats
PYTHONPATH="$ROOT" python3 -m legacy verify >/dev/null || fail legacy_monolith
[ -x "$ORBITA" ] && [ -x "$ROOT/bin/orbita-svc" ] || fail reference_binaries
[ -f "$ROOT/v3/start-services.sh" ] && [ -f "$ROOT/v3/stop-services.sh" ] || fail service_scripts
for i in 1 2 3; do
  bash "$ROOT/v3/stop-services.sh" >/dev/null 2>&1 || true
  sleep 1
  bash "$ROOT/v3/start-services.sh" >/dev/null 2>&1 || fail "cold start $i"
  "$ORBITA" ping >/dev/null || fail "ping after cold start $i"
done
for i in 1 2 3 4 5; do
  "$ORBITA" ping >/dev/null || fail "stable ping $i"
done
echo 'ENV PASS mariadb/pg/nats cold=3 stable=ok'
