#!/usr/bin/env bash
# Linux 服务器后端：单 worker、无 reload，仅监听容器回环地址。
set -euo pipefail

ROOT="$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)"
BACKEND="$ROOT/backend"
VENV="$BACKEND/.venv"
PYTHON="$VENV/bin/python"
UVX="$VENV/bin/uvx"
AMAP_MCP_SERVER_PACKAGE="${AMAP_MCP_SERVER_PACKAGE:-amap-mcp-server==0.1.11}"

# 后端、校园 LLM、高德 REST 和 MCP 子进程共享同一网络策略：
# 外网仍继承调用方设置的 HTTP(S)_PROXY，已确认可直连的地址则绕过代理。
SMART_HORSE_DIRECT_HOSTS="${SMART_HORSE_DIRECT_HOSTS:-localhost,127.0.0.1,::1,10.128.202.100,restapi.amap.com}"

merge_no_proxy_values() {
  local merged=""
  local source entry
  declare -A seen=()

  for source in "$@"; do
    while IFS= read -r entry; do
      entry="${entry#"${entry%%[![:space:]]*}"}"
      entry="${entry%"${entry##*[![:space:]]}"}"
      [ -n "$entry" ] || continue
      if [ -z "${seen[$entry]+present}" ]; then
        seen[$entry]=1
        merged="${merged:+$merged,}$entry"
      fi
    done < <(printf '%s\n' "$source" | tr ',' '\n')
  done

  printf '%s' "$merged"
}

[ -f "$BACKEND/.env" ] || { echo "[SmartHorse] backend/.env missing. Run ./setup.sh first."; exit 1; }
[ -x "$PYTHON" ] || { echo "[SmartHorse] backend/.venv missing. Run ./setup.sh first."; exit 1; }

# 固定从后端虚拟环境解析 python/uvx，避免继承已激活的外层环境。
export PATH="$VENV/bin${PATH:+:$PATH}"
export AMAP_MCP_SERVER_PACKAGE

# 同时写入大小写变量，兼容 httpx、urllib、uvx 及 MCP Server 的不同实现。
export NO_PROXY="$(merge_no_proxy_values "${NO_PROXY:-}" "${no_proxy:-}" "$SMART_HORSE_DIRECT_HOSTS")"
export no_proxy="$NO_PROXY"

# setup.sh 会预热固定版本的 MCP 包。缓存存在时让运行期 uvx 离线解析，
# 避免 10090 中断后 Agent 首次启动 MCP 又去访问包仓库。
if [ -x "$UVX" ] && \
  AMAP_MAPS_API_KEY=smart-horse-cache-check UV_OFFLINE=1 \
    "$UVX" --from "$AMAP_MCP_SERVER_PACKAGE" \
    python -c 'import amap_mcp_server' >/dev/null 2>&1; then
  export UV_OFFLINE="${UV_OFFLINE:-1}"
else
  echo "[SmartHorse] WARN: AMap MCP cache is not ready; run ./setup.sh while the external proxy is available."
fi

export HOST="${HOST:-127.0.0.1}"
export PORT="${PORT:-8000}"
export WORKERS="${WORKERS:-1}"

cd "$BACKEND"
echo "[SmartHorse] Starting backend at $HOST:$PORT (workers=$WORKERS)"
echo "[SmartHorse] Direct network targets: $SMART_HORSE_DIRECT_HOSTS"
exec "$PYTHON" run_prod.py
