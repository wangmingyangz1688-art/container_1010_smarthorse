# SmartHorseKnowWay：本地活动规划与 Mock 执行 Agent

SmartHorseKnowWay 是一个面向附近生活场景的活动规划原型。系统使用命令式 Python 编排、HelloAgents 子 Agent、高德 MCP/REST、SQLite 三层记忆和规则 Validator，将自然语言需求转换为带真实 POI 依据的活动建议。

当前能力边界：

- 预约、购票、配送和排队均为 Mock，不产生真实交易；
- 地图展示地点顺序和点位预览，不是真实导航路线；
- 规划前记忆检索来自 SQLite，Neo4j 仅用于可选图投影和展示；
- Validator 当前只报告问题，不会自动 Repair；
- 通用 fallback 未经过真实 POI grounding，不会再作为成功方案交给前端。

项目长期路线、当前事实与学习记录分别见：

- [Agent 更新路线](./docs/Agent更新路线.md)
- [项目现状与启动基线](./docs/项目现状与启动基线.md)
- [王明阳项目学习手册](./docs/王明阳项目学习手册.md)

## 展示

<p align="center">
  <b>前端表单提交页</b><br>
  <img src="docs/pic/1.png" alt="前端表单提交页" width="70%" />
</p>

| 结果页 1 | 结果页 2 |
| :---: | :---: |
| <img src="docs/pic/2.png" width="100%" /> | <img src="docs/pic/3.png" width="100%" /> |

<p align="center">
  <b>可选 Neo4j 记忆图投影</b><br>
  <img src="docs/pic/6.png" alt="知识图谱1" width="45%" />
  <img src="docs/pic/7.png" alt="知识图谱2" width="45%" />
</p>

<p align="center">
  <a href="https://www.bilibili.com/video/BV1XCEx6yE7X/" target="_blank">
    <img src="docs/pic/video_cover.png" alt="SmartHorseKnowWay 演示视频" width="80%" />
  </a>
</p>

## 规划链路

项目支持两种界面入口和两条后端执行路径：

- 附近快排：自然语言 + 当前定位；
- 精细规划：城市、区域、时间、预算和群体条件；
- `fast`：轻量 LLM + 高德 REST 候选 + 规则兜底 + 固定模板排程；
- `agent`：HelloAgents 子 Agent + 高德 MCP + Planner LLM + 真实 POI 再绑定。

共同链路：

```text
Vue 页面
→ 同源 /api
→ FastAPI
→ Planner fast/agent
→ 高德证据 + SQLite Memory RAG
→ 规则 Validator
→ SSE/JSON
→ 结果页地图与 Mock 执行
```

## 环境要求

- Python 3.10 及以上；
- Node.js 22 及以上；
- npm；
- LLM OpenAI 兼容接口；
- 高德 Web 服务 Key 和 Web JS Key；
- Neo4j 可选。

真实 `.env`、数据库、虚拟环境、`node_modules` 和构建产物均受 Git 忽略。

## 首次配置

Windows PowerShell：

```powershell
cd D:\Code\project\apps\smart-horse
Set-ExecutionPolicy -Scope Process -ExecutionPolicy Bypass
.\setup.ps1
```

Linux：

```bash
cd /root/project/apps/smart-horse
chmod +x setup.sh start_backend.sh start_frontend.sh start_all.sh
./setup.sh
```

配置脚本会：

1. 检查 Python、Node 22+ 和 npm；
2. 在缺失时复制 `.env.example`；
3. 创建 `backend/.venv`；
4. 安装后端依赖；
5. 预热固定版本的高德 MCP 包，避免运行时临时下载；
6. 使用 `npm ci` 按锁文件安装前端依赖。

Linux 脚本不会执行 `curl | bash`、修改 apt 软件源或全局安装 Node。系统软件由服务器管理员单独准备。

## 环境变量

后端 `backend/.env` 至少配置：

```env
LLM_MODEL_ID=your-model-name
LLM_API_KEY=your-api-key
LLM_BASE_URL=your-api-base-url
LLM_TIMEOUT=600

AMAP_API_KEY=your-amap-web-service-key

HOST=127.0.0.1
PORT=8000
WORKERS=1
LOG_LEVEL=INFO

MAINTENANCE_API_ENABLED=false
MAINTENANCE_API_TOKEN=

TRACE_VIEWER_ENABLED=false
TRACE_VIEWER_TOKEN=
TRACE_VIEWER_MAX_RUNS=200
TRACE_VIEWER_MAX_EVENTS_PER_RUN=2000
TRACE_VIEWER_ARCHIVE_ENABLED=true

NEO4J_ENABLED=false
NEO4J_URI=neo4j://127.0.0.1:7687
NEO4J_USER=neo4j
NEO4J_PASSWORD=
NEO4J_DATABASE=neo4j
```

前端 `frontend/.env`：

```env
# 留空表示浏览器使用同源 /api，由 Vite 代理到后端
VITE_API_BASE_URL=
VITE_AMAP_WEB_KEY=your-amap-web-service-key
VITE_AMAP_WEB_JS_KEY=your-amap-js-key
VITE_AMAP_SECURITY_CODE=your-security-code
```

不要把服务器密钥、维护令牌或完整联系人信息复制到文档、提交或问题反馈中。

## Windows 本地启动

```powershell
cd D:\Code\project\apps\smart-horse
.\start_all.ps1
```

组合脚本会先打开后端窗口，轮询 `http://127.0.0.1:8000/ready`，后端就绪后再打开前端窗口。

默认地址：

- 前端：`http://127.0.0.1:8888`
- 后端存活检查：`http://127.0.0.1:8000/health`
- 后端就绪检查：`http://127.0.0.1:8000/ready`

分别在两个窗口按 `Ctrl+C` 停止服务。

## Linux 服务器启动

```bash
cd /root/project/apps/smart-horse
./start_all.sh
```

仓库固化的容器内链路是：

```text
前端 0.0.0.0:3306
→ 同源 /api
→ Vite proxy
→ 后端 127.0.0.1:8000
```

已验证的外部链路为：

```text
宿主机 10.129.20.61:1013
→ 容器前端 3306
→ 同源 /api
→ 容器后端 127.0.0.1:8000
```

`1013 → 3306` 由容器或宿主机配置负责，不由仓库脚本创建。`start_all.sh` 会等待后端 `/ready`，前端退出时只清理本次脚本启动的后端进程。

也可分别启动：

```bash
./start_backend.sh
./start_frontend.sh
```

Linux 后端使用 `run_prod.py`，默认单 worker、关闭 reload。当前共享 Planner、SQLite 和 MCP 尚未完成多 worker 验证，不要仅为提高吞吐量直接增加 workers。

启动脚本会保留已有的 `HTTP_PROXY`/`HTTPS_PROXY`，并将以下已确认可直连的目标合并到大小写两套 `NO_PROXY` 中：

```text
localhost,127.0.0.1,::1,10.128.202.100,restapi.amap.com
```

因此外部网络仍可使用 `127.0.0.1:10090` 代理，校园 LLM 与高德 Web 服务不依赖该代理。可在启动脚本外通过 `SMART_HORSE_DIRECT_HOSTS` 覆盖直连名单。

后端固定优先使用 `backend/.venv/bin` 中的 Python 和 `uvx`；MCP 缓存准备完成后，运行期 `uvx` 使用离线解析，代理中断不会触发临时下载。

## 健康与降级语义

- `GET /health`：liveness，只证明 FastAPI 进程可响应；
- `GET /ready`：检查 LLM/高德配置、维护配置和本地记忆写入条件，不调用外部付费服务；
- 普通方案：SSE `complete` 或非流式成功响应；
- 通用 fallback：非流式 HTTP 503，流式发送 `PLAN_DEGRADED` error，不进入结果页。

Neo4j 是可选增强，关闭或不可用不会阻止 SQLite 主链启动。

## Trace 观测查看器

默认关闭的只读观测面，用于按 run 排查“后端这一次到底做了什么”。它独立于维护接口，刻意不复用 `MAINTENANCE_API_TOKEN`：查看 Trace 与重建记忆属于不同权限。

启用步骤：

1. 设置 `TRACE_VIEWER_ENABLED=true`；
2. 设置高强度 `TRACE_VIEWER_TOKEN`（未设置时 readiness 不通过，与维护接口一致）；
3. 请求携带 `X-Trace-Viewer-Token` Header，令牌不进 URL；
4. 排查完成后重新关闭。

接口（全部只读 `GET`）：

- `GET /api/observability/viewer`：只返回能力位布尔值，不需要令牌，供前端决定是否显示入口；
- `GET /api/observability/runs`：最近的运行摘要列表（状态、模式、耗时、事件数、错误数）；
- `GET /api/observability/runs/{run_id}`：该次运行的脱敏事件序列与服务端算好的结构摘要；
- `GET /api/observability/runs/{run_id}/events?after_seq=N`：增量轮询。

除 `/viewer` 外，关闭时以上接口返回 404，避免把默认关闭的观测面暴露为可探测能力。

自检脚本：

```bash
cd backend
.venv/bin/python check_trace_viewer.py                          # 只检查接口与已有运行
TRACE_VIEWER_TOKEN=xxx .venv/bin/python check_trace_viewer.py   # 含一次真实规划请求
.venv/bin/python check_trace_viewer.py --skip-plan              # 强制跳过规划请求
```

依次核对：后端就绪与配置校验、查看器能力位、未带令牌是否 403、运行列表、运行详情里是否存在 `node_started` / `node_completed` / `run_finalized`、隐私扫描（响应中不得出现用户输入或城市）、增量轮询是否按 `after_seq` 过滤。退出码 0 表示全部通过，便于脚本化。

如果它报告 `readiness 报告里没有 trace_viewer_config_valid`，说明**运行中的后端进程仍是改动之前的代码**，需要重启后端（后端以 `run_prod.py` 启动且已关闭 reload）；这种情况下即使 `.env` 已配置，接口仍会返回 404。

数据与隐私：

- 事件写入独立 SQLite `backend/data/trace_viewer.db`（WAL），不写入记忆库；
- 库文件、WAL 边车文件与 `trace-archive.jsonl` 已加入 `backend/.gitignore`；观测数据不应提交进仓库。注意记忆库在项目根 `data/activity_memory.db`，而观测库在 `backend/data/`，两者目录不同（沿用各自模块的既有解析方式，未在本功能内统一，以免移动已有数据路径）；
- 出口只保留身份自由的标量：不含用户消息、联系人、POI 身份、地址与坐标；上游 metadata 经显式白名单投影，未登记的字段一律丢弃；
- 工具失败除稳定错误码外还带一个**安全子分类**（如 `READ_TIMEOUT` / `PROVIDER_REJECTED` / `PROCESS_START_FAILED`）。子分类只由异常类型与 HTTP 状态码推导，**不解析异常文本**，因此完整请求 URL、API Key、供应商原始响应不会进入 Trace；
- 归档：超出 `TRACE_VIEWER_MAX_RUNS` 时，收尾期间（写线程内，不阻塞请求）把最老的运行整段导出为 `backend/data/trace-archive.jsonl` 并标记 `archived_at`，该运行随后不再出现在默认列表中。**任何情况下都不自动 DELETE**，原始事件始终留在库里；清理只通过 `TraceStore.purge_archived_runs()` 显式调用；
- `TRACE_VIEWER_ARCHIVE_ENABLED=false` 只关闭"导出 JSONL"这一步，仍会标记归档（即仍会从默认列表隐去），不会变成无上限保留。若需要完全无人值守的保留控制，请关闭 `TRACE_VIEWER_ENABLED`；
- `TRACE_VIEWER_MAX_EVENTS_PER_RUN` 限制单次运行的事件数，但**只约束中间态事件**：失败与终态事件永远写入。被丢弃的中间态会计入 `dropped_event_count` 并由接口如实返回；
- 既有数据库无需人工处理：启动时会做幂等迁移（例如为旧库补 `archived_at` / `duration_ms` 列），旧库继续可用，不会因为新增列而报错；
- 只有显式注入 sink 的请求级 Trace 进入查看器，评测与 probe 的 Trace 不受影响。

`RunTrace` 的 `node/llm/tool` 三类 span 计数口径未改变：节点状态、状态机转换与降级事件都是非 span 事件，因此 `Nodes`、`LLM Calls`、`Tool Sessions` 等既有评测字段保持原值。

## 记忆维护接口

以下管理型路由默认关闭：

- `POST /api/activity/memory/cleanup-technical-tags`
- `POST /api/activity/memory/rebuild-graph`
- `POST /api/activity/memory/rebuild-memories`

如确需维护：

1. 在服务器设置 `MAINTENANCE_API_ENABLED=true`；
2. 设置高强度 `MAINTENANCE_API_TOKEN`；
3. 请求携带 `X-Maintenance-Token` Header；
4. 显式提供非空 `user_id`；
5. 完成后重新关闭维护接口。

该令牌只保护维护路由，不等于完整用户登录或多用户授权系统。

## 本地验证

前端：

```powershell
cd D:\Code\project\apps\smart-horse\frontend
npm.cmd test
npm.cmd run build
```

后端：

```powershell
cd D:\Code\project\apps\smart-horse\backend
$env:PYTHONDONTWRITEBYTECODE='1'
.\.venv\Scripts\python.exe -m unittest discover -s tests -p 'test_*.py' -v
```

## 当前未完成边界

- 服务端计划快照、确认令牌、执行幂等和真实审计；
- SSE 断连取消和总体 deadline；
- 多 worker 与并发压力验证；
- Docker Compose、systemd、Nginx 和日志轮转；
- 真实路线矩阵、营业时间和 Validator—Repair；
- 完整用户认证、用户隔离和记忆删除/导出。

## 许可

仅用于课程、比赛和学习展示。真实商户预约、支付、库存和交易需要后续接入合规平台并补齐认证、授权、幂等和审计。