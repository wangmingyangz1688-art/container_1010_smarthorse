#!/usr/bin/env bash
# Linux 服务器前端：监听容器 3306，由外部环境负责映射宿主端口。
set -euo pipefail

ROOT="$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)"
FRONTEND="$ROOT/frontend"

[ -f "$FRONTEND/.env" ] || { echo "[SmartHorse] frontend/.env missing. Run ./setup.sh first."; exit 1; }
[ -d "$FRONTEND/node_modules" ] || { echo "[SmartHorse] frontend/node_modules missing. Run ./setup.sh first."; exit 1; }

FRONTEND_HOST="${FRONTEND_HOST:-0.0.0.0}"
FRONTEND_PORT="${FRONTEND_PORT:-3306}"

cd "$FRONTEND"
echo "[SmartHorse] Starting frontend at $FRONTEND_HOST:$FRONTEND_PORT"
exec npm run dev -- --host "$FRONTEND_HOST" --port "$FRONTEND_PORT"
