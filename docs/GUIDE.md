# Workshop – one-page guide

**App:** https://workshop.viitols.lv · **Connector:** https://workshop.viitols.lv/mcp · **Server:** `ssh root@164.68.121.237`, files in `/opt/workshop`

## Photos that count well
- **One subject per photo:** one item, one pack or one mixed box. Fill the frame, good light, no flash glare.
- **Few parts:** lay them apart so none touch. They are counted one by one and each is marked on the photo.
- **Many small parts** (resistors, screws, headers): spread them in **one layer on plain white paper**, phone straight above. Then two counts are made (AI close-up + image segmentation); if they differ you see both.
- **Bags, reels, tubes:** make the printed label readable. Answer "was it opened?" on the review screen.
- **Filament, solder, glue:** weigh instead. On the item page: *Count by weight* subtracts the empty spool.
- **Lots of identical small parts in a bag:** *Count by weight*: weigh 10, then all of them.
- **Chips and modules:** add a close-up of the markings; the AI never invents part numbers.
- **Assortment boxes & multi-angle items:** on *Add*, switch to **2+ photos of same item** (e.g. front label, then back / open compartments) and tap *Upload N photos as one item*. The AI analyses all views together without double-counting, and attaches every photo to the item. You can also add a second photo right from any item's Review screen.
- **A jar of mixed screws:** keep it as one "mixed lot" with a contents list. Don't sort it for the app.
- Counting by AI is reliable up to about 20–30 clearly separate parts. Above that, treat the number as an estimate.

## Every day
- **Add:** *Add* → optionally tap *Record voice note* (English or Latvian; say shelf/box code like `W-S2-B05`, count, or whether a bag is opened) → *Take photo* (repeat; uploads run in the background) → *Review* → check number, location → *Accept*. You can also play back or add a voice note on any photo's Review screen.
- **Already have it?** The review asks: *add as new stock* or *recount (replace)*.
- **Not free:** reserve for a project, *built in*, *lent* or *broken*: they stay listed but never count as free.
- **Undo:** item page → History → *Undo*, or *More → History* for everything (me / photo analysis / each AI).
- **Labels:** `W-S2-B05` = room W, shelf 2, box 05. Page for each box: `https://workshop.viitols.lv/l/W-S2-B05` (put that in a QR code on the label).
- **Spreadsheet:** *More → Export to spreadsheet*.
- **AI cost:** *Settings* shows per photo and per month; the monthly limit (start 20 €) pauses analysis when reached.

## Secrets (only on the server, never in a chat)
```
ssh root@164.68.121.237
workshop-set-secret OPENROUTER_API_KEY                 # paste key, nothing is shown, app restarts
cd /opt/workshop && docker compose exec app python -m app.cli set-password
```
Personal keys for Claude Code: *Settings → Personal access keys* (shown once; *Revoke* stops it at once).

## Backup
- Every night at 03:30: database dump + photo snapshot in `/opt/workshop/backups` (14 days) and a copy on
  Google Drive in folder `workshop-backup` (database dumps 14 days; photos mirrored, replaced files kept 14 days).
- Status: *Settings → Backups*. Run now: `systemctl start workshop-backup.service`, log: `journalctl -u workshop-backup -n 50`.
- Google Drive connection (once): see "Connect Google Drive" below.

## Restore
Test first (touches nothing live): `/opt/workshop/src/deploy/restore-test.sh`

Real restore (replaces the live data with a backup):
```
cd /opt/workshop
docker compose stop app
docker compose exec -T db dropdb -U workshop workshop
docker compose exec -T db createdb -U workshop workshop
docker compose exec -T db pg_restore -U workshop -d workshop --no-owner < backups/db/workshop-YYYY-MM-DD.dump
rsync -a --delete backups/photos/YYYY-MM-DD/ data/photos/
docker compose start app
```
From Google Drive (server lost): set up a new server with the update steps below, then copy back with
`docker run --rm -v /opt/workshop/rclone:/config/rclone -v /opt/workshop/backups:/b rclone/rclone:1.69 copy gdrive:workshop-backup/db /b/db`
and `... copy gdrive:workshop-backup/photos /opt/workshop/data/photos`, then restore as above.

## Update
On the Windows PC, in the repository folder (`git pull` first if you changed it elsewhere):
```
.\deploy\deploy.ps1          # runs all tests on the server; deploys only if they pass
```
The previous version stays in `/opt/workshop/src.old`. Roll back: `cd /opt/workshop && rm -rf src && mv src.old src && docker compose up -d --build`.

## Connect Google Drive (once)
1. From your Windows PC, open an SSH session with port `53682` forwarded:
   `ssh -L 53682:127.0.0.1:53682 -i $HOME\.ssh\contabo_crewai root@164.68.121.237`
2. On the server, run (`>/dev/null` keeps the auth link visible while hiding the saved token stanza):
   `docker run --rm -it --network host -v /opt/workshop/rclone:/config/rclone rclone/rclone:1.69 config create gdrive drive scope=drive.file >/dev/null`
3. Open the `http://127.0.0.1:53682/auth?state=…` link in Chrome on your PC, sign in to Google and click **Allow** (`drive.file` scope limits rclone to files it creates itself).
4. `systemctl start workshop-backup.service` and check that *Settings → Backups* says "Google Drive".

## Connect an AI
- **Claude:** Settings → Connectors → *Add custom connector* → name `Workshop`, URL `https://workshop.viitols.lv/mcp` → *Connect* → sign in → check the page says **Claude** → *Allow*.
- **ChatGPT:** Settings → Apps & Connectors → Advanced → *Developer mode* on → *Create* → name `Workshop`, URL as above, OAuth → sign in → *Allow*.
- **Claude Code:** `claude mcp add --transport http workshop https://workshop.viitols.lv/mcp --header "Authorization: Bearer wsk_…"`
- Remove an app: *Settings → Connected apps → Remove access*.
