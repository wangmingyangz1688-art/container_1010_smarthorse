"""配置管理模块 - 本地活动规划与执行Agent"""

import os
from pathlib import Path
from typing import Any, Dict, List, Optional
from pydantic import Field
from pydantic_settings import BaseSettings
from dotenv import load_dotenv

# 加载环境变量
# 首先尝试加载当前目录的.env
load_dotenv()

# 然后尝试加载HelloAgents的.env(如果存在)
helloagents_env = Path(__file__).parent.parent.parent.parent / "HelloAgents" / ".env"
if helloagents_env.exists():
    load_dotenv(helloagents_env, override=False)  # 不覆盖已有的环境变量


class Settings(BaseSettings):
    """应用配置"""

    # 应用基本配置
    app_name: str = "本地活动规划助手"
    app_version: str = "1.0.0"
    debug: bool = False

    # 服务器配置
    host: str = "0.0.0.0"
    port: int = 8000

    # CORS配置 - 使用字符串,在代码中分割
    cors_origins: str = "http://localhost:8888,http://localhost:3000,http://127.0.0.1:8888,http://127.0.0.1:3000"

    # 高德地图API配置
    amap_api_key: str = ""

    # LLM配置 (从环境变量读取,由HelloAgents管理)
    openai_api_key: str = ""
    openai_base_url: str = "https://api.openai.com/v1"
    openai_model: str = "gpt-4"

    # Memory extraction is isolated from planning; disable to retain events without provider calls.
    memory_extraction_enabled: bool = True
    memory_extraction_model: str = ""

    # Mock 服务配置
    mock_success_rate: float = 0.9  # Mock 操作默认成功率 (0.0~1.0)
    mock_max_queue: int = 15        # Mock 排队最大组数
    mock_delivery_base_min: int = 30  # Mock 配送基础时间(分钟)

    # 2026-06-04: Neo4j 图谱记忆配置，未配置或未启动时不影响主流程
    neo4j_enabled: bool = False
    neo4j_uri: str = "neo4j://127.0.0.1:7687"
    neo4j_user: str = "neo4j"
    neo4j_password: str = ""
    neo4j_database: str = "neo4j"

    # 日志配置
    log_level: str = "INFO"

    # Agent 请求级协作式总体 deadline；不承诺强停已运行的线程/SDK 调用
    planner_run_deadline_enabled: bool = True
    planner_fast_deadline_seconds: float = Field(default=120.0, gt=0)
    planner_agent_deadline_seconds: float = Field(default=240.0, gt=0)

    # P4.5: Agent-only Validator-Repair canary，默认关闭且只允许一次协作式尝试
    planner_agent_repair_enabled: bool = False
    planner_agent_repair_min_remaining_seconds: float = Field(
        default=45.0,
        ge=0,
    )

    # 维护接口默认关闭；仅服务器管理员可通过专用 Header 临时使用
    maintenance_api_enabled: bool = False
    maintenance_api_token: str = ""

    # Trace 观测查看器；独立于维护令牌，默认关闭。
    # 前端监听 0.0.0.0，因此即使本地工具也必须用独立令牌保护。
    trace_viewer_enabled: bool = False
    trace_viewer_token: str = ""
    trace_viewer_max_runs: int = Field(default=200, ge=1)
    trace_viewer_max_events_per_run: int = Field(default=2000, ge=1)
    # 超出保留上限时把最老的运行导出为 JSONL 归档并标记 archived_at。
    # 关闭该开关只会"不导出"，仍会标记归档；任何情况下都不自动 DELETE。
    trace_viewer_archive_enabled: bool = True

    # 评测报告查看器：只读台账，默认开启，但出口只投影身份自由字段
    # （丢弃 plan 与 trace）。配置 EVAL_VIEWER_TOKEN 后必须携带
    # X-Eval-Viewer-Token；留空则按"只读投影面"开放。
    eval_viewer_enabled: bool = True
    eval_viewer_token: str = ""
    # 留空表示默认目录 <repo>/docs/current/eval-runs
    eval_reports_dir: str = ""

    class Config:
        env_file = ".env"
        case_sensitive = False
        extra = "ignore"  # 忽略额外的环境变量

    def get_cors_origins_list(self) -> List[str]:
        """获取CORS origins列表"""
        return [origin.strip() for origin in self.cors_origins.split(',')]

    def get_planner_run_deadline_seconds(
        self,
        execution_mode: str,
    ) -> Optional[float]:
        """Return the configured cooperative deadline for one Planner mode."""
        if not self.planner_run_deadline_enabled:
            return None
        if execution_mode == "fast":
            return self.planner_fast_deadline_seconds
        if execution_mode == "agent":
            return self.planner_agent_deadline_seconds
        raise ValueError(f"unsupported execution mode: {execution_mode}")


# 创建全局配置实例
settings = Settings()


def get_settings() -> Settings:
    """获取配置实例"""
    return settings


# 验证必要的配置
def validate_config():
    """验证配置是否完整"""
    errors = []
    warnings = []

    if not settings.amap_api_key:
        errors.append("AMAP_API_KEY未配置 — 场所搜索、天气查询等功能将不可用")

    llm_api_key = os.getenv("LLM_API_KEY") or os.getenv("OPENAI_API_KEY")
    if not llm_api_key:
        warnings.append("LLM_API_KEY或OPENAI_API_KEY未配置,LLM功能可能无法使用")

    if settings.maintenance_api_enabled and not settings.maintenance_api_token.strip():
        errors.append("MAINTENANCE_API_ENABLED=true 时必须配置 MAINTENANCE_API_TOKEN")

    if settings.trace_viewer_enabled and not settings.trace_viewer_token.strip():
        errors.append("TRACE_VIEWER_ENABLED=true 时必须配置 TRACE_VIEWER_TOKEN")

    if errors:
        error_msg = "配置错误:\n" + "\n".join(f"  - {e}" for e in errors)
        raise ValueError(error_msg)

    if warnings:
        print("\n[WARN] 配置警告:")  # 2026-06-03 修复：emoji 编码
        for w in warnings:
            print(f"  - {w}")

    return True


def get_readiness_report() -> Dict[str, Any]:
    """检查核心配置和本地写入条件，不调用 LLM、地图或 Neo4j 外部服务。"""
    llm_configured = bool(os.getenv("LLM_API_KEY") or os.getenv("OPENAI_API_KEY"))
    amap_configured = bool(settings.amap_api_key)
    backend_root = Path(__file__).resolve().parents[1]
    memory_dir = backend_root / "data"
    writable_target = memory_dir if memory_dir.exists() else backend_root
    memory_writable = os.access(writable_target, os.W_OK)
    maintenance_configured = (
        not settings.maintenance_api_enabled
        or bool(settings.maintenance_api_token.strip())
    )
    trace_viewer_configured = (
        not settings.trace_viewer_enabled
        or bool(settings.trace_viewer_token.strip())
    )

    checks = {
        "amap_configured": amap_configured,
        "llm_configured": llm_configured,
        "memory_storage_writable": memory_writable,
        "maintenance_config_valid": maintenance_configured,
        "trace_viewer_config_valid": trace_viewer_configured,
        "neo4j_optional_enabled": settings.neo4j_enabled,
    }
    required = (
        amap_configured,
        llm_configured,
        memory_writable,
        maintenance_configured,
        trace_viewer_configured,
    )
    ready = all(required)
    return {
        "ready": ready,
        "status": "ready" if ready else "not_ready",
        "checks": checks,
    }


# 打印配置信息(用于调试)
def print_config():
    """打印当前配置(隐藏敏感信息)"""
    # 2026-06-03 修复：Windows emoji 编码崩溃，替换为纯文本
    print(f"\n[CONFIG] 应用配置:")
    print(f"  应用名称: {settings.app_name}")
    print(f"  版本: {settings.app_version}")
    print(f"  服务器: {settings.host}:{settings.port}")
    print(f"  调试模式: {settings.debug}")
    print(f"  高德地图API Key: {'[OK] 已配置' if settings.amap_api_key else '[ERR] 未配置'}")

    # 检查LLM配置
    llm_api_key = os.getenv("LLM_API_KEY") or os.getenv("OPENAI_API_KEY")
    llm_base_url = os.getenv("LLM_BASE_URL") or settings.openai_base_url
    llm_model = os.getenv("LLM_MODEL_ID") or settings.openai_model

    print(f"  LLM API Key: {'[OK] 已配置' if llm_api_key else '[ERR] 未配置'}")  # 2026-06-03 修复：emoji 编码
    print(f"  LLM Base URL: {llm_base_url}")
    print(f"  LLM Model: {llm_model}")

    # Mock 服务配置
    print(f"  Mock成功率: {settings.mock_success_rate:.0%}")
    print(f"  Mock最大排队: {settings.mock_max_queue}组")
    print(f"  Mock配送基础时间: {settings.mock_delivery_base_min}分钟")
    print(f"  Neo4j图谱记忆: {'[ON] 已启用' if settings.neo4j_enabled else '[OFF] 未启用'}")
    if settings.neo4j_enabled:
        print(f"  Neo4j URI: {settings.neo4j_uri}")
        print(f"  Neo4j Database: {settings.neo4j_database}")

    print(f"  维护接口: {'[ON] 已启用' if settings.maintenance_api_enabled else '[OFF] 已关闭'}")
    print(
        "  Planner总体deadline: "
        + (
            f"[ON] fast={settings.planner_fast_deadline_seconds:g}s "
            f"agent={settings.planner_agent_deadline_seconds:g}s"
            if settings.planner_run_deadline_enabled
            else "[OFF] 已关闭"
        )
    )
    print(
        "  Agent Validator-Repair Canary: "
        + (
            "[ON] 单次尝试，最小剩余预算="
            f"{settings.planner_agent_repair_min_remaining_seconds:g}s"
            if settings.planner_agent_repair_enabled
            else "[OFF] 已关闭"
        )
    )
    print(f"  日志级别: {settings.log_level}")
    print(
        "  Trace观测查看器: "
        + (
            "[ON] 只读接口受 X-Trace-Viewer-Token 保护，"
            f"保留 {settings.trace_viewer_max_runs} 次运行"
            if settings.trace_viewer_enabled
            else "[OFF] 已关闭"
        )
    )
    print(
        "  评测报告查看器: "
        + (
            "[ON] 只读投影，"
            + (
                "受 X-Eval-Viewer-Token 保护"
                if settings.eval_viewer_token.strip()
                else "未设令牌（仅暴露投影后的报告）"
            )
            if settings.eval_viewer_enabled
            else "[OFF] 已关闭"
        )
    )
