#!/usr/bin/env python3
"""Trace 观测查看器自检脚本。

用途：一条命令确认 /trace 后端出口在真实服务上是否可用。它只读加一次规划请求，
不修改任何配置、不写入记忆库、不触碰前端。

用法：
    cd backend
    .venv/bin/python check_trace_viewer.py                 # 默认 127.0.0.1:8000
    .venv/bin/python check_trace_viewer.py --base-url http://127.0.0.1:8000
    TRACE_VIEWER_TOKEN=xxx .venv/bin/python check_trace_viewer.py --skip-plan

退出码：0 全部通过；1 有检查未通过（便于脚本化）。
"""

from __future__ import annotations

import argparse
import json
import os
import sys
import time
import urllib.error
import urllib.request
from typing import Any, Dict, List, Optional, Tuple

DEFAULT_TIMEOUT = 300.0


class CheckFailure(Exception):
    """一项自检未通过。"""


def _request(
    url: str,
    *,
    method: str = "GET",
    headers: Optional[Dict[str, str]] = None,
    payload: Optional[dict] = None,
    timeout: float = 30.0,
) -> Tuple[int, Any]:
    """绕过环境代理发一次请求，返回 (status, body)。"""
    opener = urllib.request.build_opener(urllib.request.ProxyHandler({}))
    data = None
    request_headers = dict(headers or {})
    if payload is not None:
        data = json.dumps(payload).encode("utf-8")
        request_headers.setdefault("Content-Type", "application/json")
    request = urllib.request.Request(
        url,
        data=data,
        headers=request_headers,
        method=method,
    )
    try:
        with opener.open(request, timeout=timeout) as response:
            body = response.read().decode("utf-8", errors="replace")
            return response.status, _parse(body)
    except urllib.error.HTTPError as error:
        body = error.read().decode("utf-8", errors="replace")
        return error.code, _parse(body)
    except Exception as error:  # noqa: BLE001 - 自检需要把失败原因原样报出来
        raise CheckFailure(f"请求失败：{type(error).__name__}: {error}") from error


def _parse(body: str) -> Any:
    try:
        return json.loads(body)
    except (TypeError, ValueError):
        return body


def check_ready(base_url: str) -> dict:
    status, body = _request(f"{base_url}/ready")
    if status != 200 or not isinstance(body, dict) or not body.get("ready"):
        raise CheckFailure(f"/ready 未就绪（HTTP {status}）：{str(body)[:200]}")
    checks = body.get("checks", {})
    if "trace_viewer_config_valid" not in checks:
        raise CheckFailure(
            "readiness 报告里没有 trace_viewer_config_valid —— "
            "说明运行中的后端还是旧代码，请先重启后端进程"
        )
    if not checks.get("trace_viewer_config_valid"):
        raise CheckFailure("TRACE_VIEWER_ENABLED=true 但 TRACE_VIEWER_TOKEN 为空")
    return body


def check_capability(base_url: str) -> dict:
    status, body = _request(f"{base_url}/api/observability/viewer")
    if status == 404:
        raise CheckFailure(
            "查看器未启用（404）。在 backend/.env 设置 TRACE_VIEWER_ENABLED=true "
            "与 TRACE_VIEWER_TOKEN=... 后重启后端进程"
        )
    if status != 200 or not isinstance(body, dict):
        raise CheckFailure(f"/api/observability/viewer 异常（HTTP {status}）：{str(body)[:200]}")
    if not body.get("enabled"):
        raise CheckFailure("能力位为 enabled=false，查看器仍未开启")
    return body


def check_token_required(base_url: str) -> None:
    status, _ = _request(f"{base_url}/api/observability/runs")
    if status == 404:
        raise CheckFailure("未带令牌时返回 404，说明查看器仍是关闭状态")
    if status != 403:
        raise CheckFailure(f"未带令牌时应返回 403，实际 HTTP {status}")


def check_runs(base_url: str, token: str) -> List[dict]:
    status, body = _request(
        f"{base_url}/api/observability/runs",
        headers={"X-Trace-Viewer-Token": token},
    )
    if status == 403:
        raise CheckFailure("令牌无效（403）：检查 TRACE_VIEWER_TOKEN 是否与后端一致")
    if status != 200 or not isinstance(body, dict):
        raise CheckFailure(f"/runs 异常（HTTP {status}）：{str(body)[:200]}")
    runs = body.get("runs")
    if not isinstance(runs, list):
        raise CheckFailure("/runs 响应缺少 runs 数组")
    return runs


def run_plan(base_url: str) -> str:
    """跑一次极速规划，只为产生一条真实 trace。"""
    status, body = _request(
        f"{base_url}/api/activity/plan",
        method="POST",
        payload={
            "message": "下午想找个安静的地方走走，然后吃个饭",
            "city": "南京",
            "execution_mode": "fast",
            "planning_mode": "precise",
            "group_type": "family",
        },
        timeout=DEFAULT_TIMEOUT,
    )
    if status != 200 or not isinstance(body, dict):
        raise CheckFailure(f"规划请求失败（HTTP {status}）：{str(body)[:200]}")
    data = body.get("data") or {}
    run_id = data.get("run_id") or body.get("run_id")
    if not run_id:
        raise CheckFailure("规划响应里没有 run_id，无法继续核对")
    return str(run_id)


def check_detail(
    base_url: str,
    token: str,
    run_id: str,
    *,
    attempts: int = 12,
    delay_seconds: float = 0.25,
) -> dict:
    """读取运行详情，并对终态事件做短暂重试。

    `run_finalized` 是在规划响应返回**之后**才 emit 的（`plan_activity` 先发
    `run_completed`，再调用 `finalize()`），而观测落盘走有界队列 + 单写线程，
    因此请求刚返回时立刻读取，终态事件可能尚未落盘。这不是缺陷，是异步写入
    的必然结果，所以这里重试而不是一次判定失败。
    """
    required = {"run_started", "run_finalized", "node_started", "node_completed"}
    missing: set = set()
    body: dict = {}

    for attempt in range(1, max(1, attempts) + 1):
        status, body = _request(
            f"{base_url}/api/observability/runs/{run_id}",
            headers={"X-Trace-Viewer-Token": token},
        )
        if status != 200 or not isinstance(body, dict):
            raise CheckFailure(f"运行详情异常（HTTP {status}）：{str(body)[:200]}")

        events = body.get("events") or []
        names = {event.get("event") for event in events}
        missing = required - names
        if not missing:
            timeline = (body.get("derived") or {}).get("node_timeline") or []
            if not timeline:
                raise CheckFailure("derived.node_timeline 为空，时间轴没有数据")
            return body
        if attempt < attempts:
            time.sleep(delay_seconds)

    raise CheckFailure(
        f"事件缺失 {sorted(missing)}（已重试 {attempts} 次）：节点与失败可见性没生效"
    )


def check_privacy(base_url: str, token: str, run_id: str, detail: dict) -> None:
    """接口响应里不得出现用户输入、城市或地点身份。"""
    serialized = json.dumps(detail, ensure_ascii=False)
    leaked = [
        needle
        for needle in ("走走", "吃饭", "南京", "安静")
        if needle in serialized
    ]
    if leaked:
        raise CheckFailure(f"响应里出现了疑似用户输入或地点信息：{leaked}")


def check_incremental(base_url: str, token: str, run_id: str, detail: dict) -> None:
    status, body = _request(
        f"{base_url}/api/observability/runs/{run_id}/events?after_seq=1",
        headers={"X-Trace-Viewer-Token": token},
    )
    if status != 200 or not isinstance(body, dict):
        raise CheckFailure(f"增量接口异常（HTTP {status}）：{str(body)[:200]}")
    tail = body.get("events") or []
    if len(tail) >= len(detail.get("events") or []):
        raise CheckFailure("增量接口没有按 after_seq 过滤")
    if tail and any((event.get("sequence") or 0) <= 1 for event in tail):
        raise CheckFailure("增量接口返回了 after_seq 之前的事件")


def main(argv: Optional[List[str]] = None) -> int:
    parser = argparse.ArgumentParser(description="Trace 观测查看器自检")
    parser.add_argument(
        "--base-url",
        default=os.getenv("SMART_HORSE_BASE_URL", "http://127.0.0.1:8000"),
        help="后端地址，默认 http://127.0.0.1:8000",
    )
    parser.add_argument(
        "--token",
        default=os.getenv("TRACE_VIEWER_TOKEN", ""),
        help="查看器令牌，默认读 TRACE_VIEWER_TOKEN",
    )
    parser.add_argument(
        "--skip-plan",
        action="store_true",
        help="跳过规划请求（只检查接口与已有运行）",
    )
    args = parser.parse_args(argv)

    steps: List[Tuple[str, str]] = []

    def run(label: str, fn) -> Any:
        try:
            result = fn()
        except CheckFailure as failure:
            steps.append((label, f"FAIL  {failure}"))
            raise
        steps.append((label, "OK"))
        return result

    base_url = args.base_url.rstrip("/")
    try:
        run("后端就绪与配置校验", lambda: check_ready(base_url))
        run("查看器能力位", lambda: check_capability(base_url))
        run("未带令牌应被拒绝", lambda: check_token_required(base_url))

        token = args.token.strip()
        if not token:
            steps.append(
                (
                    "令牌",
                    "SKIP  未提供令牌；用 --token 或 TRACE_VIEWER_TOKEN 提供以继续",
                )
            )
            _print_report(steps)
            return 1

        runs = run("运行摘要列表", lambda: check_runs(base_url, token))

        if args.skip_plan:
            steps.append(("真实规划", "SKIP  已按 --skip-plan 跳过"))
        else:
            run_id = run("一次真实规划请求", lambda: run_plan(base_url))
            detail = run(
                "运行详情与节点事件",
                lambda: check_detail(base_url, token, run_id),
            )
            run(
                "隐私扫描",
                lambda: check_privacy(base_url, token, run_id, detail),
            )
            run(
                "增量轮询接口",
                lambda: check_incremental(base_url, token, run_id, detail),
            )
            events = detail.get("events") or []
            print(
                f"      本次 run_id={run_id} 事件 {len(events)} 条，"
                f"节点 {len(detail.get('derived', {}).get('node_timeline') or [])} 个，"
                f"状态 {detail.get('run', {}).get('status')}"
            )
            print(
                "      打开页面核对渲染："
                f"{base_url.replace(':8000', ':3306')}/trace"
                "（前端地址按你的实际部署替换）"
            )

        print(f"      列表当前 {len(runs)} 条运行")
    except CheckFailure:
        _print_report(steps)
        return 1

    _print_report(steps)
    return 0


def _print_report(steps: List[Tuple[str, str]]) -> None:
    print()
    print("=" * 64)
    print("Trace 观测查看器自检结果")
    print("=" * 64)
    for label, outcome in steps:
        print(f"  [{outcome.split(' ', 1)[0]}] {label}: {outcome.split(' ', 1)[-1]}")
    print("=" * 64)


if __name__ == "__main__":
    sys.exit(main())
