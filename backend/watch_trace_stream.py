#!/usr/bin/env python3
"""实时跟随一次运行的事件流（终端版，用于验证增量推送）。

它在终端里轮询 `/runs/{id}/events?after_seq=N`，只打印**新到达**的事件，
因此可以直接看出"事件是逐条增量到来的"还是"每次全量重传"。

用法：
    cd backend
    # 跟随最新一次运行（会自动每 0.5 秒检查有没有新运行）
    .venv/bin/python watch_trace_stream.py --token <TRACE_VIEWER_TOKEN>

    # 跟随指定运行
    .venv/bin/python watch_trace_stream.py --token <TOKEN> --run-id run_xxx

    # 换后端或换轮询间隔
    .venv/bin/python watch_trace_stream.py --token <TOKEN> --base-url http://127.0.0.1:8000 --interval 0.3

退出：Ctrl+C。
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

from check_trace_viewer import _request  # 复用同一套绕过代理的请求封装


def fetch_runs(base_url: str, token: str, limit: int = 20) -> List[dict]:
    status, body = _request(
        f"{base_url}/api/observability/runs?limit={limit}",
        headers={"X-Trace-Viewer-Token": token},
    )
    if status != 200 or not isinstance(body, dict):
        raise SystemExit(f"取运行列表失败（HTTP {status}）：{str(body)[:200]}")
    return body.get("runs") or []


def fetch_events(base_url: str, token: str, run_id: str, after: int) -> List[dict]:
    status, body = _request(
        f"{base_url}/api/observability/runs/{run_id}/events?after_seq={after}",
        headers={"X-Trace-Viewer-Token": token},
    )
    if status != 200 or not isinstance(body, dict):
        raise SystemExit(f"取增量事件失败（HTTP {status}）：{str(body)[:200]}")
    return body.get("events") or []


def describe(event: dict) -> str:
    """一行摘要：与面板 Raw 表的 detail 列同一套信息，不打印任何用户内容。"""
    metadata = event.get("metadata") or {}
    parts: List[str] = []
    if metadata.get("node"):
        parts.append(f"node={metadata['node']}")
    if metadata.get("kind"):
        parts.append(f"kind={metadata['kind']}")
    if metadata.get("provider"):
        parts.append(f"provider={metadata['provider']}")
    if metadata.get("operation"):
        parts.append(f"op={metadata['operation']}")
    if metadata.get("passed") is not None:
        parts.append(f"passed={metadata['passed']}")
    if metadata.get("score") is not None:
        parts.append(f"score={metadata['score']}")
    if metadata.get("issue_count") is not None:
        parts.append(f"issues={metadata['issue_count']}")
    if metadata.get("tool_error_detail"):
        parts.append(f"detail={metadata['tool_error_detail']}")
    if event.get("duration_ms") is not None:
        parts.append(f"dur={round(float(event['duration_ms']), 1)}ms")
    return " · ".join(parts)


def track(
    base_url: str,
    token: str,
    run_id: str,
    *,
    interval: float,
    until_done: bool,
) -> int:
    print(f"跟随 {run_id}")
    print("（只打印新到达的事件；原样反映后端增量接口的行为）")
    print("-" * 78)

    cursor = 0
    total = 0
    idle_rounds = 0
    started = time.monotonic()

    while True:
        try:
            events = fetch_events(base_url, token, run_id, cursor)
        except SystemExit as failure:
            print(str(failure))
            return 1

        if events:
            idle_rounds = 0
            for event in events:
                sequence = event.get("sequence")
                if isinstance(sequence, int):
                    cursor = max(cursor, sequence)
                total += 1
                elapsed = event.get("elapsed_ms")
                stamp = f"{float(elapsed):>9.1f}ms" if isinstance(elapsed, (int, float)) else " " * 11
                status = event.get("status") or "ok"
                mark = "!!" if status in {"error", "degraded"} else "  "
                print(
                    f"[{total:>3}] {stamp}  {mark} {event.get('event', ''):<26}"
                    f" {event.get('component', ''):<32} {status:<9} {describe(event)}"
                )
        else:
            idle_rounds += 1
            # 连续无新事件时打一个心跳，便于区分"没有新事件"与"进程卡住"
            if idle_rounds % 10 == 0:
                runs = fetch_runs(base_url, token)
                row = next((r for r in runs if r["run_id"] == run_id), None)
                state = row.get("status") if row else "unknown"
                print(
                    f"     … 等待中（已收 {total} 条，运行状态 {state}，"
                    f"已跟随 {time.monotonic() - started:.0f}s）"
                )
                if until_done and row and row.get("status") != "running":
                    print("-" * 78)
                    print(f"运行已结束（{row.get('status')}），共 {total} 条事件。")
                    return 0

        time.sleep(interval)


def main(argv: Optional[List[str]] = None) -> int:
    parser = argparse.ArgumentParser(description="实时跟随一次 Trace 运行")
    parser.add_argument(
        "--base-url",
        default=os.getenv("SMART_HORSE_BASE_URL", "http://127.0.0.1:8000"),
    )
    parser.add_argument("--token", default=os.getenv("TRACE_VIEWER_TOKEN", ""))
    parser.add_argument("--run-id", default="", help="缺省跟随最新一次运行")
    parser.add_argument("--interval", type=float, default=0.5, help="轮询间隔秒，默认 0.5")
    parser.add_argument(
        "--wait-for-new-run",
        action="store_true",
        help="先等到出现比当前最新更新的一次运行再开始跟随",
    )
    args = parser.parse_args(argv)

    base_url = args.base_url.rstrip("/")
    token = args.token.strip()
    if not token:
        print("缺少令牌：用 --token 或环境变量 TRACE_VIEWER_TOKEN 提供。")
        return 1
    if args.interval <= 0:
        print("--interval 必须大于 0。")
        return 1

    run_id = args.run_id.strip()
    if not run_id:
        runs = fetch_runs(base_url, token)
        if not runs:
            print("当前没有任何运行记录。先跑一次规划，或用 --wait-for-new-run。")
            return 1
        newest = runs[0]["run_id"]
        if args.wait_for_new_run:
            print(f"当前最新为 {newest}，等待一次更新的运行…")
            while True:
                time.sleep(args.interval)
                latest = fetch_runs(base_url, token)[0]["run_id"]
                if latest != newest:
                    run_id = latest
                    break
        else:
            run_id = newest

    try:
        return track(
            base_url,
            token,
            run_id,
            interval=args.interval,
            until_done=not args.wait_for_new_run,
        )
    except KeyboardInterrupt:
        print("\n已停止。")
        return 0


if __name__ == "__main__":
    sys.exit(main())
