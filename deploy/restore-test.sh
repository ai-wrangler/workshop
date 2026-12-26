#!/bin/bash
# Restores the newest (or a given) backup into a separate test database and compares it with the live one.
# Nothing live is touched. Usage: /opt/workshop/src/deploy/restore-test.sh [/opt/workshop/backups/db/workshop-YYYY-MM-DD.dump]
set -euo pipefail
W=/opt/workshop
DUMP="${1:-$(ls -1 $W/backups/db/workshop-*.dump | sort | tail -n 1)}"
NAME=workshop-restore-test
echo "Restoring $DUMP into a temporary database container ($NAME)…"
docker rm -f $NAME >/dev/null 2>&1 || true
docker run -d --name $NAME -e POSTGRES_PASSWORD=test -e POSTGRES_DB=workshop -e POSTGRES_USER=workshop postgres:17-alpine >/dev/null
trap 'docker rm -f $NAME >/dev/null 2>&1 || true' EXIT
for i in $(seq 1 30); do docker exec $NAME pg_isready -U workshop -d workshop >/dev/null 2>&1 && break; sleep 1; done
sleep 2
docker exec -i $NAME pg_restore -U workshop -d workshop --no-owner < "$DUMP"
Q="SELECT (SELECT count(*) FROM items) AS items, (SELECT count(*) FROM history) AS history, (SELECT count(*) FROM photos) AS photos, (SELECT count(*) FROM allocations) AS allocations, (SELECT max(at) FROM history) AS last_change"
echo "Restored copy:"; docker exec $NAME psql -U workshop -d workshop -c "$Q"
echo "Live database:"; cd $W && docker compose exec -T db psql -U workshop -d workshop -c "$Q"
SNAP=$(readlink -f $W/backups/photos/latest)
MISSING=0
HAS_VN=$(docker exec $NAME psql -U workshop -d workshop -At -c "SELECT to_regclass('public.voice_notes') IS NOT NULL")
SQL_PATHS="SELECT path FROM photos"
[ "$HAS_VN" = "t" ] && SQL_PATHS="SELECT path FROM photos UNION SELECT path FROM voice_notes"
for p in $(docker exec $NAME psql -U workshop -d workshop -At -c "$SQL_PATHS"); do
  [ -f "$SNAP/$p" ] || { echo "missing file in snapshot: $p"; MISSING=$((MISSING+1)); }
done
echo "Files referenced by the restored database but missing from snapshot $SNAP: $MISSING"
echo "Done. The temporary container is removed."
