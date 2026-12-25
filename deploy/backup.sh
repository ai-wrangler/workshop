#!/bin/bash
# Nightly backup: database dump + photo snapshot on the server (14 days), one copy on Google Drive.
# Run by workshop-backup.timer at 03:30. Manual run: systemctl start workshop-backup.service
set -uo pipefail
W=/opt/workshop
B=$W/backups
KEEP=14
TS=$(date +%Y-%m-%d)
STATUS=$W/data/status/backup.json
REMOTE=gdrive:workshop-backup
started=$(date -Is)

write_status() {   # status message offsite
  local db_size photos_size
  db_size=$(du -sh "$B/db/workshop-$TS.dump" 2>/dev/null | cut -f1)
  photos_size=$(du -sh "$W/data/photos" 2>/dev/null | cut -f1)
  cat > "$STATUS.tmp" <<EOF
{"started": "$started", "finished": "$(date '+%Y-%m-%d %H:%M')", "status": "$1", "message": "$2",
 "db_size": "${db_size:-?}", "photos_size": "${photos_size:-?}", "keep_days": $KEEP, "offsite": "$3"}
EOF
  chown 1000:1000 "$STATUS.tmp"; mv "$STATUS.tmp" "$STATUS"
}
fail() { echo "BACKUP FAILED: $1" >&2; write_status "error" "$1" "${OFFSITE:-}"; exit 1; }

cd $W || fail "no $W"
mkdir -p $B/db $B/photos

# 1. database
docker compose exec -T db pg_dump -U workshop -d workshop -Fc > "$B/db/workshop-$TS.dump.tmp" || fail "pg_dump failed"
docker compose exec -T db pg_restore -l < "$B/db/workshop-$TS.dump.tmp" > /dev/null || fail "dump is not readable"
mv "$B/db/workshop-$TS.dump.tmp" "$B/db/workshop-$TS.dump"

# 2. photos: a dated snapshot; unchanged files are hard links, so 14 snapshots cost little space
LINK=""
[ -d "$B/photos/latest" ] && LINK="--link-dest=$B/photos/latest"
rsync -a --delete $LINK "$W/data/photos/" "$B/photos/$TS/" || fail "photo snapshot failed"
ln -sfn "$TS" "$B/photos/latest"

# 3. keep 14 days
find "$B/db" -name 'workshop-*.dump' -mtime +$((KEEP - 1)) -delete
ls -1d $B/photos/20??-??-?? 2>/dev/null | sort | head -n -$KEEP | xargs -r rm -rf

# 4. off-site copy on Google Drive (rclone in a container; config made once with rclone config)
OFFSITE="not set up"
if [ -s "$W/rclone/rclone.conf" ]; then
  RC="docker run --rm -v $W/rclone:/config/rclone -v $B:/backups:ro rclone/rclone:1.69"
  $RC copy /backups/db "$REMOTE/db" --max-age 3d || fail "Google Drive copy of the database failed"
  $RC sync "/backups/photos/$TS" "$REMOTE/photos" --backup-dir "$REMOTE/photos-replaced/$TS" || fail "Google Drive copy of photos failed"
  $RC delete "$REMOTE/db" --min-age ${KEEP}d || true
  $RC delete "$REMOTE/photos-replaced" --min-age ${KEEP}d --rmdirs || true
  OFFSITE="Google Drive ($REMOTE)"
fi

write_status "ok" "" "$OFFSITE"
echo "Backup $TS done. Off-site: $OFFSITE"
