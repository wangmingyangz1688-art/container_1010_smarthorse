#!/usr/bin/env bash
# Linux 首次配置：只检查环境并安装项目依赖，不修改系统软件源。
set -euo pipefail

ROOT="$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)"
BACKEND="$ROOT/backend"
FRONTEND="$ROOT/frontend"
VENV="$BACKEND/.venv"
PYTHON="$VENV/bin/python"
PIP="$VENV/bin/pip"
UVX="$VENV/bin/uvx"
AMAP_MCP_SERVER_PACKAGE="${AMAP_MCP_SERVER_PACKAGE:-amap-mcp-server==0.1.11}"

echo "[SmartHorse] Project root: $ROOT"

command -v python3 >/dev/null 2>&1 || {
  echo "[SmartHorse] ERROR: Python 3 is required."
  exit 1
}
command -v node >/dev/null 2>&1 || {
  echo "[SmartHorse] ERROR: Node.js 22+ is required; install it with your system administrator."
  exit 1
}
command -v npm >/dev/null 2>&1 || {
  echo "[SmartHorse] ERROR: npm is required."
  exit 1
}

NODE_MAJOR="$(node -p 'process.versions.node.split(".")[0]')"
if [ "$NODE_MAJOR" -lt 22 ]; then
  echo "[SmartHorse] ERROR: Node.js 22+ is required; current version is $(node -v)."
  echo "[SmartHorse] This script will not modify apt sources or install system packages."
  exit 1
fi

if [ ! -f "$BACKEND/.env" ]; then
  cp "$BACKEND/.env.example" "$BACKEND/.env"
  echo "[SmartHorse] Created backend/.env; fill the required keys before startup."
fi
if [ ! -f "$FRONTEND/.env" ]; then
  cp "$FRONTEND/.env.example" "$FRONTEND/.env"
  echo "[SmartHorse] Created frontend/.env; fill the AMap Web JS key before startup."
fi

if [ ! -x "$PYTHON" ]; then
  echo "[SmartHorse] Creating backend virtual environment..."
  python3 -m venv "$VENV"
fi

echo "[SmartHorse] Installing backend dependencies..."
"$PIP" install -r "$BACKEND/requirements.txt"

echo "[SmartHorse] Prewarming pinned AMap MCP package..."
AMAP_MAPS_API_KEY=smart-horse-prewarm \
  "$UVX" --from "$AMAP_MCP_SERVER_PACKAGE" \
  python -c 'import amap_mcp_server'

echo "[SmartHorse] Installing frontend dependencies from package-lock.json..."
cd "$FRONTEND"
npm ci

echo "[SmartHorse] Setup finished. Run ./start_all.sh after configuring .env files."
