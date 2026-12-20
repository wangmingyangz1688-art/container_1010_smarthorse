"""评测报告只读接口。

设计边界：

- 全部为 GET，不提供任何写入、删除或"触发一次评测"的入口；
- 出口做显式字段投影，**丢弃 plan 与 trace**（见 ``eval_report_store`` 的隐私契约）；
- 若配置了 ``EVAL_VIEWER_TOKEN``，则必须通过 ``X-Eval-Viewer-Token`` Header 提供，
  令牌不进 URL；未配置令牌时按设计开放（报告已投影，不含用户消息与地点身份）；
- ``/viewer`` 能力位无需令牌，只返回布尔与计数，供前端决定是否显示入口；
- 关闭（``EVAL_VIEWER_ENABLED=false``）时数据接口返回 404，避免把默认关闭的
  观测面暴露为可探测能力。
"""

import secrets
from typing import Optional

from fastapi import APIRouter, Header, HTTPException, Query

from ...config import get_settings
from ...evaluation.diff import compute_diff
from ...services.eval_report_store import (
    EVAL_PRIVACY_CONTRACT,
    build_case_flow,
    list_reports,
    load_report,
    load_report_raw,
    resolve_reports_dir,
)

router = APIRouter(prefix="/evaluation", tags=["评测报告"])


def require_eval_viewer_access(
    x_eval_viewer_token: Optional[str] = Header(
        default=None,
        alias="X-Eval-Viewer-Token",
    ),
) -> None:
    settings = get_settings()
    if not settings.eval_viewer_enabled:
        raise HTTPException(status_code=404, detail="接口不存在")

    configured_token = settings.eval_viewer_token.strip()
    if not configured_token:
        # 未配置令牌 = 只读投影面，按设计开放
        return

    candidate = (x_eval_viewer_token or "").strip()
    if not candidate or not secrets.compare_digest(candidate, configured_token):
        raise HTTPException(status_code=403, detail="评测查看器令牌无效")


@router.get(
    "/viewer",
    summary="评测报告查看器能力位",
    description="只返回开关、是否需要令牌与报告数量，不返回报告内容。",
)
async def viewer_capability() -> dict:
    settings = get_settings()
    reports_dir = resolve_reports_dir()
    report_count = 0
    if settings.eval_viewer_enabled and reports_dir.is_dir():
        report_count = len(list_reports(limit=200))
    return {
        "enabled": bool(settings.eval_viewer_enabled),
        "token_required": bool(settings.eval_viewer_token.strip()),
        "reports_dir_exists": reports_dir.is_dir(),
        "reports_dir": str(reports_dir),
        "report_count": report_count,
        "privacy_contract": EVAL_PRIVACY_CONTRACT,
    }


@router.get(
    "/reports",
    summary="列出可用的评测报告",
    description="按修改时间倒序返回报告元信息，含该报告属于哪种评测。",
)
async def list_eval_reports(
    limit: int = Query(50, ge=1, le=200),
    x_eval_viewer_token: Optional[str] = Header(
        default=None,
        alias="X-Eval-Viewer-Token",
    ),
) -> dict:
    require_eval_viewer_access(x_eval_viewer_token)
    reports_dir = resolve_reports_dir()
    reports = list_reports(limit=limit)
    return {
        "reports": reports,
        "reports_dir_exists": reports_dir.is_dir(),
        "reports_dir": str(reports_dir),
        "privacy_contract": EVAL_PRIVACY_CONTRACT,
    }


@router.get(
    "/reports/{name}",
    summary="读取一份评测报告",
    description="返回报告元信息与该报告的投影内容（不含 plan 与 trace）。",
)
async def get_eval_report(
    name: str,
    x_eval_viewer_token: Optional[str] = Header(
        default=None,
        alias="X-Eval-Viewer-Token",
    ),
) -> dict:
    require_eval_viewer_access(x_eval_viewer_token)
    payload = load_report(name)
    if payload is None:
        raise HTTPException(status_code=404, detail="评测报告不存在或名称非法")
    return {
        "report": payload["descriptor"],
        "data": payload["data"],
        "privacy_contract": EVAL_PRIVACY_CONTRACT,
    }


@router.get(
    "/reports/{name}/flow/{case_id}/{mode}",
    summary="单用例教学链路",
    description=(
        "把一个用例从「题目 → 固定 fixture → 实际运行 → 产出方案 → 逐门判定 → 状态归因」"
        "一路走完。**保留完整 plan**（评测数据为人工编写的合成数据），"
        "响应中显式标注 contains_plan 与 data_scope。"
    ),
)
async def get_case_flow(
    name: str,
    case_id: str,
    mode: str,
    x_eval_viewer_token: Optional[str] = Header(
        default=None,
        alias="X-Eval-Viewer-Token",
    ),
) -> dict:
    require_eval_viewer_access(x_eval_viewer_token)
    if mode not in {"fast", "agent"}:
        raise HTTPException(status_code=400, detail="mode 必须是 fast 或 agent")
    payload = build_case_flow(name, case_id, mode)
    if payload is None:
        raise HTTPException(status_code=404, detail="找不到该用例在这次报告中的运行")
    return payload


@router.get(
    "/diff",
    summary="对比两份评测报告",
    description="返回逐 case 变化与按 mode 汇总；只读标量，不含 plan 与 trace。",
)
async def diff_eval_reports(
    baseline: str = Query(..., description="基线报告名"),
    change: str = Query(..., description="变更后报告名"),
    validator_tolerance: float = Query(5.0, ge=0, description="validator 容忍度"),
    x_eval_viewer_token: Optional[str] = Header(
        default=None,
        alias="X-Eval-Viewer-Token",
    ),
) -> dict:
    require_eval_viewer_access(x_eval_viewer_token)
    base_report = load_report_raw(baseline)
    change_report = load_report_raw(change)
    if base_report is None or change_report is None:
        raise HTTPException(status_code=404, detail="报告不存在或名称非法")
    diff = compute_diff(
        base_report,
        change_report,
        validator_tolerance=validator_tolerance,
    )
    return {
        "diff": diff,
        "privacy_contract": EVAL_PRIVACY_CONTRACT,
    }
