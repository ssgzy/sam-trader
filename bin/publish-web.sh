#!/usr/bin/env bash
set -Eeuo pipefail

export PATH="/home/sammier/.local/bin:${PATH}"
cd /srv/sam-trader/dashboard-web
NODE_OPTIONS="--max-old-space-size=1024" npm run build

rm -rf /srv/sam-trader/dashboard/dist
cp -a /srv/sam-trader/dashboard-web/dist /srv/sam-trader/dashboard/dist

docker compose -f /srv/sam-trader/dashboard/compose.yaml build dashboard
docker compose -f /srv/sam-trader/dashboard/compose.yaml up -d --no-deps --force-recreate dashboard
echo "SUCCESS: Sam Trader V2 web published to sam-dashboard (:8088)"
