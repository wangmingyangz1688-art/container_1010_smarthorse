"""FastAPI主应用 - 本地活动规划与执行"""

import asyncio

from fastapi import FastAPI
from fastapi.middleware.cors import CORSMiddleware
from fastapi.responses import JSONResponse
from ..config import get_readiness_report, get_settings, validate_config, print_config
from .routes import activity, evaluation, planning_sessions, poi, map as map_routes, observability
from .routes import planning_workflow, memory_writes

# 获取配置
settings = get_settings()

# 创建FastAPI应用
app = FastAPI(
    title=settings.app_name,
    version=settings.app_version,
    description="基于 HelloAgents 的本地活动规划助手 API。"
                "当前预约、购票、配送和排队能力均为 Mock，不产生真实交易。",
    docs_url="/docs",
    redoc_url="/redoc",
)

# 配置CORS
app.add_middleware(
    CORSMiddleware,
    allow_origins=settings.get_cors_origins_list(),
    allow_credentials=True,
    allow_methods=["*"],
    allow_headers=["*"],
)

# ============================================================================
# 注册路由
# ============================================================================

# 核心：活动规划与执行
app.include_router(activity.router, prefix="/api")
app.include_router(planning_sessions.router, prefix="/api")
app.include_router(planning_workflow.router, prefix="/api")
app.include_router(memory_writes.router, prefix="/api")

# 辅助：POI 搜索、图片获取
app.include_router(poi.router, prefix="/api")

# 辅助：地图服务（天气、路线）
app.include_router(map_routes.router, prefix="/api")

# 只读：Trace 观测查看器（默认关闭，独立令牌）
app.include_router(observability.router, prefix="/api")

# 只读：评测报告台账（默认开启，出口投影，可选独立令牌）
app.include_router(evaluation.router, prefix="/api")


# ============================================================================
# 生命周期事件
# ============================================================================

@app.on_event("startup")
async def startup_event():
    """应用启动事件"""
    print("\n" + "=" * 60)
    print(f"[START] {settings.app_name} v{settings.app_version}")  # 2026-06-03 修复：Windows emoji 编码崩溃
    print("=" * 60)

    # 打印配置信息
    print_config()

    # 验证配置
    try:
        validate_config()
        print("\n[OK] 配置验证通过")  # 2026-06-03 修复：emoji 编码
    except ValueError as e:
        print(f"\n[ERR] 配置验证失败:\n{e}")  # 2026-06-03 修复：emoji 编码
        print("\n请检查.env文件并确保所有必要的配置项都已设置")
        raise

    if settings.memory_extraction_enabled:
        from ..services.memory_write_worker import start_memory_worker
        start_memory_worker()

    # 2026-06-04: Neo4j 图谱记忆为可选增强，连接失败不阻塞主服务启动
    try:
        from ..services.graph_memory_service import get_graph_memory_service
        graph_memory = get_graph_memory_service()
        graph_health = graph_memory.health()
        if graph_health["enabled"] and graph_health["available"]:
            # 2026-06-04: 启动时整理旧图谱显示名，让 UserScenario 显示为“约会场景/亲子场景”而不是用户ID
            graph_memory.normalize_display_names()
            print(f"[OK] Neo4j图谱记忆已连接: {graph_health['uri']} / {graph_health['database']}")
        elif graph_health["enabled"]:
            print(f"[WARN] Neo4j图谱记忆已启用但不可用: {graph_health['error']}")
        else:
            print("[INFO] Neo4j图谱记忆未启用")
    except Exception as e:
        print(f"[WARN] Neo4j图谱记忆检查失败: {e}")

    print("\n" + "=" * 60)
    print(f"[API] API文档: http://{settings.host}:{settings.port}/docs")
    print(f"[DOC] ReDoc文档: http://{settings.host}:{settings.port}/redoc")
    print("=" * 60)
    print()
    print("核心端点:")
    print("  POST /api/activity/plan          — 生成活动方案")
    print("  POST /api/activity/plan/stream   — 生成方案(流式进度)")
    print("  POST /api/activity/execute       — Mock 执行动作")
    print("  POST /api/activity/share         — 生成分享消息")
    print("  GET  /api/activity/deals         — 附近团购优惠")
    print("  POST /api/activity/check-queue   — 查询排队状态")
    print("=" * 60 + "\n")


@app.on_event("shutdown")
async def shutdown_event():
    """应用关闭事件"""
    print("\n" + "=" * 60)
    print("[STOP] 应用正在关闭,清理资源...")  # 2026-06-03 修复：emoji 编码

    from ..services.memory_write_worker import stop_memory_worker
    await stop_memory_worker()

    # 通过项目公开生命周期边界清理 MCP 客户端和子进程
    try:
        from ..services.amap_service import shutdown_amap_service
        await asyncio.to_thread(shutdown_amap_service)
        print("[OK] MCP工具已清理")
    except Exception as e:
        print(f"[WARN] MCP工具清理失败: {e}")

    # Trace 观测存储：排空写队列后再关闭，避免丢失最后一次运行的终态事件
    try:
        from ..services.trace_registry import shutdown_trace_store
        await asyncio.to_thread(shutdown_trace_store)
        print("[OK] Trace观测存储已关闭")
    except Exception as e:
        print(f"[WARN] Trace观测存储关闭失败: {e}")

    try:
        from ..skills.place_authenticity import (
            shutdown_place_authenticity_skill,
        )
        await asyncio.to_thread(shutdown_place_authenticity_skill)
        print("[OK] 地点真实性Skill已清理")
    except Exception as e:
        print(f"[WARN] 地点真实性Skill清理失败: {e}")

    # 重置全局单例
    try:
        import app.agents.activity_planner_agent as apa
        apa._activity_planner = None
    except Exception:
        pass

    try:
        import app.services.mock_service as ms
        ms._mock_service = None
    except Exception:
        pass

    try:
        import app.services.graph_memory_service as gms
        if gms._graph_memory_service is not None:
            gms._graph_memory_service.close()
            gms._graph_memory_service = None
            print("[OK] Neo4j图谱记忆连接已关闭")
    except Exception:
        pass

    print("=" * 60 + "\n")


# ============================================================================
# 根路径与健康检查
# ============================================================================

@app.get("/", summary="根路径", tags=["系统"])
async def root():
    """根路径 — 返回服务基本信息"""
    return {
        "name": settings.app_name,
        "version": settings.app_version,
        "status": "running",
        "description": "本地活动规划与 Mock 执行 Agent",
        "docs": "/docs",
        "redoc": "/redoc",
        "endpoints": {
            "plan": "/api/activity/plan",
            "plan_stream": "/api/activity/plan/stream",
            "execute": "/api/activity/execute",
            "share": "/api/activity/share",
            "deals": "/api/activity/deals",
            "check_queue": "/api/activity/check-queue",
            "check_availability": "/api/activity/check-availability",
            "poi_search": "/api/poi/search",
            "poi_photo": "/api/poi/photo",
            "weather": "/api/map/weather",
            "route": "/api/map/route",
        },
    }


@app.get("/health", summary="存活检查", tags=["系统"])
async def health():
    """只证明 FastAPI 进程能够响应，不探测外部依赖。"""
    return {
        "status": "healthy",
        "service": settings.app_name,
        "version": settings.app_version,
    }


@app.get("/ready", summary="就绪检查", tags=["系统"])
async def readiness():
    """检查核心配置和本地存储条件，不调用付费或外部服务。"""
    report = get_readiness_report()
    payload = {
        **report,
        "service": settings.app_name,
        "version": settings.app_version,
    }
    if not report["ready"]:
        return JSONResponse(status_code=503, content=payload)
    return payload


# ============================================================================
# 直接运行入口
# ============================================================================

if __name__ == "__main__":
    import uvicorn

    uvicorn.run(
        "app.api.main:app",
        host=settings.host,
        port=settings.port,
        reload=True,
    )
