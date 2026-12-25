#!/bin/bash
# First-time setup on the server (idempotent). Creates /opt/workshop, a .env with random internal secrets,
# data folders and the nightly backup timer. Does not touch Caddy, nginx or any other app.
set -euo pipefail
W=/opt/workshop
mkdir -p $W/data/postgres $W/data/photos $W/data/status $W/backups/db $W/backups/photos $W/rclone
chown -R 1000:1000 $W/data/photos $W/data/status
chmod 700 $W/rclone $W/backups

if [ ! -f $W/.env ]; then
  umask 077
  cat > $W/.env <<EOF
POSTGRES_PASSWORD=$(openssl rand -hex 24)
SECRET_KEY=$(openssl rand -hex 32)
PUBLIC_URL=https://workshop.viitols.lv
OPENROUTER_API_KEY=
EOF
  echo "Created $W/.env with random internal secrets."
fi
chmod 600 $W/.env

cp $W/src/docker-compose.yml $W/docker-compose.yml
install -m 755 $W/src/deploy/set-secret.sh /usr/local/bin/workshop-set-secret
install -m 644 $W/src/deploy/workshop-backup.service /etc/systemd/system/workshop-backup.service
install -m 644 $W/src/deploy/workshop-backup.timer /etc/systemd/system/workshop-backup.timer
systemctl daemon-reload
systemctl enable --now workshop-backup.timer
echo "Installed. Backup timer: $(systemctl list-timers workshop-backup.timer --no-pager | sed -n 2p)"
