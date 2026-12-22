#!/usr/bin/env bash
# One command to run the whole app locally with synthetic demo data (no bank, no AI, no accounts).
# 一条命令在本机跑起整个应用，用合成演示数据（不连银行、不调 AI、不需要任何账号）。
set -euo pipefail
cd "$(dirname "$0")/.."
command -v uv >/dev/null || { echo "Need uv: https://docs.astral.sh/uv/  /  需要先装 uv"; exit 1; }
command -v npm >/dev/null || { echo "Need Node.js 22+: https://nodejs.org  /  需要先装 Node.js 22+"; exit 1; }
API_PORT="${API_PORT:-8000}"
WEB_PORT="${WEB_PORT:-3000}"
uv run --project apps/api finance-api dev --port "$API_PORT" &
API_PID=$!
trap 'kill $API_PID 2>/dev/null || true' EXIT
[ -d apps/web/node_modules ] || (cd apps/web && npm ci)
echo
echo "Open / 打开  http://127.0.0.1:$WEB_PORT"
echo
cd apps/web && FINANCE_API_ORIGIN="http://127.0.0.1:$API_PORT" NEXT_PUBLIC_DEMO_FROZEN=1 npx next dev --hostname 127.0.0.1 --port "$WEB_PORT"
