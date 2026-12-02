#!/usr/bin/env bash
# Canonical Netra deploy wrapper (claim-vgate / deploy-vgate).
# Syncs a git SHA to the VPS with rsync --delete (NOT tar -x overlay — that leaves
# moved/deleted files behind, which silently ran a dirty tree in prod on 2026-07-05),
# rebuilds netra-app + the scorer image, and PROVES served==built before printing SUCCESS.
#
# Usage:  ops/ship-netra.sh [<sha>]        (default: origin/main)
# Requires: gh/git locally, ssh alias `ops_host` to the VPS.
set -euo pipefail
cd "$(dirname "$0")/.."

SHA="${1:-origin/main}"
FULL="$(git rev-parse "$SHA")"
SHORT="$(git rev-parse --short "$SHA")"
VPS=ops_host
APP=netra-app
HEALTH="https://app.example.org/netra/healthz"

echo "[ship-netra] deploying $SHORT ($FULL) to $VPS"

# 1. Sync the tree with --delete so the VPS matches the SHA EXACTLY (no stale moved files).
#    Preserve runtime data, secrets and the installed Scheduler-login environment.
git archive "$FULL" | ssh "$VPS" '
  set -e
  rm -rf /tmp/netra-fresh && mkdir -p /tmp/netra-fresh
  tar -x -C /tmp/netra-fresh -f -
  rsync -a --delete --exclude="data/" --exclude=".env*" --exclude="*.db*" \
    --exclude=".venv-tools/" --exclude="report-slack.env" /tmp/netra-fresh/ /opt/netra/
  echo "[vps] tree synced (rsync --delete)"
'

# 2. Build both images, apply additive migrations, then expose the new app.
ssh "$VPS" "
  set -e
  cd /opt/voc-control-tower
  docker compose -f docker-compose.yml -f /opt/netra/web/deploy/voc-ct-netra.compose.yml -f /opt/netra/web/deploy/voc-ct-netra-scorer.compose.yml build netra-app netra-scorer
  docker compose -f docker-compose.yml -f /opt/netra/web/deploy/voc-ct-netra.compose.yml run --rm --no-deps netra-app python -m web.dbmig.migrate
  NETRA_BUILD_ID=$SHORT docker compose -f docker-compose.yml -f /opt/netra/web/deploy/voc-ct-netra.compose.yml up -d --no-deps --no-build --force-recreate $APP
"
# Netra's nginx upstream resolves Docker DNS dynamically; no shared proxy restart.

# 3. V-gate: served == built. Read the build stamp from the PUBLIC endpoint AND from
#    inside the running container — both must equal $SHORT.
served=""
for i in $(seq 1 15); do
  served="$(ssh "$VPS" "curl -sk $HEALTH" | grep -oE '"build":"[^"]+"' | cut -d'"' -f4 || true)"
  [ -n "$served" ] && break
  sleep 3
done
incontainer="$(ssh "$VPS" "docker exec $APP python -c 'import os;print(os.environ.get(\"NETRA_BUILD_ID\",\"UNSET\"))'" 2>/dev/null || echo UNSET)"

echo "[ship-netra] served=$served  in-container=$incontainer  intended=$SHORT"
if [ "$served" = "$SHORT" ] && [ "$incontainer" = "$SHORT" ]; then
  echo "SUCCESS · netra=$SHORT (served==built, verified public + in-container)"
else
  echo "FAIL · served/in-container != intended ($SHORT). Container may be crash-looping — check: ssh $VPS docker logs $APP --tail 20" >&2
  exit 1
fi
