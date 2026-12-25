#!/bin/bash
# Stores one secret in /opt/workshop/.env without showing it on screen, then restarts the app.
# Usage (on the server):  workshop-set-secret OPENROUTER_API_KEY
set -euo pipefail
NAME="${1:-}"
case "$NAME" in
  OPENROUTER_API_KEY) ;;
  *) echo "Usage: workshop-set-secret OPENROUTER_API_KEY"; exit 1 ;;
esac
ENV=/opt/workshop/.env
read -rsp "Paste the value for $NAME (nothing is shown) and press Enter: " VAL; echo
VAL="$(echo -n "$VAL" | tr -d '[:space:]')"
if [ -z "$VAL" ]; then echo "Empty. Nothing changed."; exit 1; fi
umask 077
grep -v "^$NAME=" "$ENV" > "$ENV.tmp" || true
printf '%s=%s\n' "$NAME" "$VAL" >> "$ENV.tmp"
mv "$ENV.tmp" "$ENV"
chmod 600 "$ENV"
cd /opt/workshop && docker compose up -d app >/dev/null
echo "Saved. The Workshop app restarted with the new $NAME."
