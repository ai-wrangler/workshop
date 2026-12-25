# Deploy from the Windows PC: tests on the server first, then the new version goes live.
# Usage (PowerShell, in the repository folder):  .\deploy\deploy.ps1
# Optional: -SkipTests to deploy without running the tests.
param([switch]$SkipTests)
$ErrorActionPreference = "Stop"
$server = "root@164.68.121.237"
$key = "$HOME\.ssh\contabo_crewai"
$tar = Join-Path $env:TEMP "workshop-src.tar"

git archive --format=tar -o $tar HEAD
scp -i $key -q $tar "${server}:/tmp/workshop-src.tar"
$remote = @'
set -e
rm -rf /opt/workshop/src.new && mkdir -p /opt/workshop/src.new
tar -xf /tmp/workshop-src.tar -C /opt/workshop/src.new
chmod +x /opt/workshop/src.new/deploy/*.sh
if [ "$SKIP_TESTS" != "1" ]; then
  cd /opt/workshop/src.new
  docker compose -f docker-compose.test.yml up --build --abort-on-container-exit --exit-code-from tests 2>&1 | grep -E "tests-1 +\||passed|failed|error" | tail -n 40
  RC=${PIPESTATUS[0]}
  docker compose -f docker-compose.test.yml down -v --remove-orphans >/dev/null 2>&1 || true
  if [ "$RC" != "0" ]; then echo "TESTS FAILED - nothing deployed"; exit 1; fi
fi
rm -rf /opt/workshop/src.old
[ -d /opt/workshop/src ] && mv /opt/workshop/src /opt/workshop/src.old
mv /opt/workshop/src.new /opt/workshop/src
/opt/workshop/src/deploy/install.sh >/dev/null
cd /opt/workshop && docker compose up -d --build 2>&1 | tail -n 3
for i in $(seq 1 30); do curl -fsS http://127.0.0.1:18100/health >/dev/null 2>&1 && break; sleep 2; done
curl -fsS http://127.0.0.1:18100/health && echo " - deployed"
'@
$skip = if ($SkipTests) { "1" } else { "0" }
$script = Join-Path $env:TEMP "workshop-deploy.sh"
$text = ("export SKIP_TESTS=$skip`n" + $remote) -replace "`r", ""
[IO.File]::WriteAllText($script, $text)
scp -i $key -q $script "${server}:/tmp/workshop-deploy.sh"
ssh -i $key $server "bash /tmp/workshop-deploy.sh"
if ($LASTEXITCODE -ne 0) { throw "Deploy failed" }
