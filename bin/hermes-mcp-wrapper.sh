#!/usr/bin/env bash
# 动态定位 Hermes 活跃 Python 3.14 环境（避免硬编码升级后会变化的哈希路径），按需启动 stdio MCP Bridge（闲置 0 MB）
set -euo pipefail

PY_BIN=""
for facts in /home/sammier/.hermes/installs/*/facts.json; do
  [ -f "$facts" ] || continue
  env_dir="$(python3 -c 'import json,sys; d=json.load(open(sys.argv[1])); print((d.get("packages") or {}).get("venv",{}).get("environment",""))' "$facts" 2>/dev/null || true)"
  if [ -n "$env_dir" ] && [ -x "${env_dir}/bin/python" ]; then
    PY_BIN="${env_dir}/bin/python"
    break
  fi
done

if [ -z "$PY_BIN" ]; then
  PY_BIN="$(find /home/sammier/.hermes/installs -maxdepth 6 -path '*/venv/bin/python' 2>/dev/null | head -n 1 || true)"
fi

if [ -z "$PY_BIN" ]; then
  echo "hermes-mcp-wrapper: cannot locate Hermes Python venv" >&2
  exit 1
fi

exec "$PY_BIN" -u /srv/sam-trader/bin/hermes_mcp_bridge.py
