#!/usr/bin/env bash
# Linux 组合启动：后端 ready 后启动前端，退出时清理本次后端进程。
set -euo pipefail

ROOT="$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)"
BACKEND_PYTHON="$ROOT/backend/.venv/bin/python"
BACKEND_PORT="${PORT:-8000}"
BACKEND_PID=""

cleanup() {
  if [ -n "$BACKEND_PID" ] && kill -0 "$BACKEND_PID" 2>/dev/null; then
    echo "[SmartHorse] Stopping backend process $BACKEND_PID"
    kill "$BACKEND_PID" 2>/dev/null || true
    wait "$BACKEND_PID" 2>/dev/null || true
  fi
}
trap cleanup EXIT INT TERM

bash "$ROOT/start_backend.sh" &
BACKEND_PID=$!

echo "[SmartHorse] Waiting for backend readiness..."
READY=0
for _ in $(seq 1 60); do
  if ! kill -0 "$BACKEND_PID" 2>/dev/null; then
    echo "[SmartHorse] ERROR: backend exited before readiness."
    exit 1
  fi
  if "$BACKEND_PYTHON" -c "import urllib.request; urllib.request.build_opener(urllib.request.ProxyHandler({})).open('http://127.0.0.1:$BACKEND_PORT/ready', timeout=1).read()" >/dev/null 2>&1; then
    READY=1
    break
  fi
  sleep 1
done

if [ "$READY" -ne 1 ]; then
  echo "[SmartHorse] ERROR: backend did not become ready within 60 seconds."
  exit 1
fi

echo "[SmartHorse] Backend is ready; starting frontend."
bash "$ROOT/start_frontend.sh"
