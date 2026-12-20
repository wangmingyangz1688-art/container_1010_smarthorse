### P6.0 第一批：Trace 观测数据层、失败可见性与 /trace 页面

新增默认关闭的只读观测面，用于按 run 排查“后端这一次到底做了什么”。本批完成后端数据层、失败可见性与 `/trace` 页面；工具错误细分类与归档轮转策略留后续批次。

关键发现是先纠正了一个错误判断：`run_state.py` 与 `run_control.py` 此前 **0 print、0 trace emit**，整个状态机（六个节点名、依赖顺序校验、`active_node`/`completed_nodes`、五种生命周期状态、14 个 checkpoint 位点）从未进入 Trace；节点只在 `observability_summary()` 里被计成一个数字。同时 `activity_planner_agent.py` 的 `except Exception` 会把规划失败静默转成 fallback 方案（只打终端 traceback），导致该次 run 在 Trace 上看起来是正常的。因此“节点状态可见”此前并不存在，不是显示问题。

本批实现：

- `RunTrace` 新增**显式注入**的 `event_sink`，未注入的 Trace（评测、probe）不受影响；`span()` 支持调用方在 `details` 里声明失败，异常语义不变；
- `AgentRunState` 新增**注入式 observer**，把 `mark_node_started/completed`、生命周期转换、以及被拒绝的节点转换（`NODE_DEPENDENCY_MISSING` / `NODE_MODE_NOT_SUPPORTED` 等）投影为非 span 事件；
- 三处静默降级改为如实 emit：fallback 提前返回（记录被跳过的 `poi_grounding`/`validation`）、`RunControlInterrupted`、通用 `except Exception`（只留异常类型名，不留原文）；
- 规则质检结论进 Trace：`planner_quality_checked` 带 `passed/score/issue_count/error_codes/error_category`，**只取 issue 的 category 与 severity，不写入可能含地点名称的 message**；
- 新增 `trace_registry.py`：独立 SQLite（WAL，不碰 `activity_memory.db`）、单写线程、有界队列（满队列丢弃中间态，失败与终态事件永不丢）、超出保留上限时**归档而非删除**；
- 新增 `trace_viewer_access.py` 与只读路由 `/api/observability/{viewer,runs,runs/{id},runs/{id}/events}`，独立令牌 `X-Trace-Viewer-Token`，默认关闭时 404；出口再执行一次字段白名单。

隐私契约（对齐既有 `probe_agent_evidence.py` 的 identity-free allowlist 口径）：只保留身份自由标量，不含用户消息、联系人、POI 身份、地址、坐标；上游 metadata 按键名白名单投影，未登记字段一律丢弃；含控制字符或超长字符串直接丢弃。真实请求端到端验证中，`玄武湖`/`爸妈`/`南京`/`13800138000` 均未出现在存储与接口响应中。

契约不变（本批硬约束）：节点、状态机与降级事件都是**非 span 事件**，`observability_summary()` 的 `node/llm/tool` kind 集合未修改。真实 fast 请求实测 span 计数为 `node=4 / llm=2 / tool=10`，节点事件族不参与计数，`Nodes 40/50`、`LLM Calls 19/20`、`Tool Sessions 0` 口径保持原值。

验证：新增后端定向测试 24 项（`tests/test_trace_viewer.py`），完整后端 unittest 540 项通过，`app + tests` AST 126 文件通过；默认关闭时 `_trace_event_sink()` 返回 `None` 且**不创建数据库文件**，即零副作用。真实 fast 请求一次 35.26s、事件 45 条、`DROPPED=0`，并首次记录到一次此前在终端不可见的 `TOOL_PROVIDER_REJECTED` 工具失败。

前端：新增 `/trace` 路由与 `views/TraceViewer.vue`，顶部运行摘要、左侧运行列表、中间节点时间轴（含 0s 起算的刻度与未完成节点的斜纹条）、右侧诊断（错误码直方图 + 失败调用 provider/operation 分布 + 未收尾 span 提示）、Raw Events 默认折叠。令牌只存页面内存，不写 localStorage、不进 URL；提交前用 `GET /api/observability/viewer` 能力位区分“后端未启用”与“令牌错误”两种状态，未启用时页面直接显示需要打开的开关而不是空白。纯函数层 `utils/trace.ts` 只做几何与文案（语义仍由服务端 `derived` 计算，避免"什么算错误"出现两份实现），新增 33 项 vitest；前端全量 71 项通过，`vue-tsc && vite build` 通过且 `TraceViewer` 独立成块。

补充：新增 `src/utils/trace.real.test.ts` + `src/utils/__fixtures__/real_trace_run.json`，用一次真实 fast 规划请求的原始接口响应（45 条事件、4 个节点）驱动前端真实模块，避免几何与分组只在构造样本上成立。实测确认：intent ≈12.5s、plan_generation ≈25.5s、context ≈0.66s 构成真实耗时结构，横条有序且不越界，`scenario_match` 被正确归因为唯一的质检失败，工具 span 构成为 4×`search_poi` + 1×`get_weather` + 4 个项目边界工具。测试同时写明「工具 span 总数」与评测口径「Tool Sessions（仅 provider_call）」不是同一个数，避免两者被互相替代。

再补充：新增 `src/views/TraceViewer.test.ts`（jsdom + `@vue/test-utils`）挂载真实组件，覆盖令牌闸门、查看器关闭提示、令牌 403 提示、解锁后的运行列表/时间轴/诊断/折叠 Raw、以及渲染出的 DOM 不含用户输入与地点身份。这一步是必要的：`vue-tsc` 与纯函数测试都发现不了模板绑定错、computed 引用错这类缺陷，而组件测试能。本批因此发现并修掉一个真实缺口：列表项只显示错误计数与错误码，没有用 `summarizeRun()` 的结论行，等于把「一眼看出问题」的信息留在了工具函数里没渲染出来——已补为列表内的加粗结论行。顺带修掉 `formatDuration(0)` 输出 `0.0ms`（轴起点应显示 `0ms`）。

环境限制（如实记录）：尝试用真实浏览器做视觉验证未能完成。本机无浏览器，装 Playwright 后 Chromium 渲染进程在挂载 Vue 应用时必崩（`/dev/shm` 仅 64M，`--disable-dev-shm-usage`/`--single-process`/旧 headless 等参数组合均无效），Firefox 缺 GTK 系列依赖。已确认崩溃发生在**所有路由**的同一时点，属容器环境限制而非页面缺陷。因此「像素级视觉确认」仍待用户在浏览器中完成。

### P6.0 第四批：旧库迁移、事件上限与仓库卫生

本批不新增功能，处理三个"新功能会放大既有问题"的健壮性缺口：

1. **旧库无法使用（真实缺陷）**。`CREATE TABLE IF NOT EXISTS` 不会给已存在的表补列，因此任何在新代码之前创建的观测库，执行 `SELECT ... archived_at` 都会抛 `OperationalError`，导致 `/api/observability/runs` 与归档路径直接 500。新增幂等 `_migrate_schema()`：按 `PRAGMA table_info` 判断后补 `trace_runs.archived_at` 与 `trace_events.duration_ms`，并补归档列索引；重复打开不重复加列。实测旧库（无 `archived_at`）迁移前 `list_runs` 抛错、迁移后可正常列出并归档。
2. **`TRACE_VIEWER_MAX_EVENTS_PER_RUN` 从未生效**。该配置被声明并传入 `TraceStore`，但没有任何代码路径使用它——单次运行的事件数实际上无上限。新增强制检查：超过上限时**只丢弃中间态事件**，失败与终态事件永远写入（与队列压力丢弃同一原则），被丢弃的中间态计入 `dropped_event_count` 并由接口如实返回。
3. **仓库卫生**。`backend/.gitignore` 原先没有忽略 `data/` 与 `*.db`，而 README 声称数据库受 Git 忽略；一旦启用观测查看器，`backend/data/trace_viewer.db`（实测 69KB）就会成为未忽略的脏文件。已补 `data/`、`*.db`、`*.db-wal`、`*.db-shm`、`trace-archive.jsonl`，并确认仓库内没有合法文件会被这些规则误伤。

同时如实记录一处**未统一的目录差异**：记忆库在项目根 `data/activity_memory.db`（`memory_service` 自身解析到根 `data/`），而观测库在 `backend/data/trace_viewer.db`（`trace_registry` 解析到 backend 下）。两者都能正常写入，但目录不一致；本批不移动已存在的数据路径（避免为整洁制造迁移风险），仅在 README 中写明。

验证：定向测试由 36 项增至 40 项（旧库迁移、迁移幂等、旧列不丢、事件上限只丢中间态、上限按 run 隔离）；完整后端 unittest **556 项通过**（批次三 552 + 4）。上一轮用于验证的临时观测库已清理，记忆库（103 条事件）未受影响。

### P6.0 第五批：一命令自检脚本

新增 `backend/check_trace_viewer.py`：在真实运行的服务上一条命令核对查看器是否可用，不必手工敲多条 curl 再逐项比对。它依次检查后端就绪与配置校验、查看器能力位、未带令牌是否 403、运行列表、运行详情里是否存在 `node_started`/`node_completed`/`run_finalized`、隐私扫描（响应中不得出现用户输入或城市）、增量轮询是否按 `after_seq` 过滤，并用退出码表达结果以便脚本化。默认只读；加令牌时附带一次极速规划请求以产生真实 trace。

本批最有价值的产出是脚本**立刻暴露了一个用别的方法不容易发现的事实**：用户 8000 端口上的后端虽然当天 16:31 重启过，但 `/ready` 里没有 `trace_viewer_config_valid` 字段，说明该进程仍是不含本次改动的旧代码（本会话 17:36 启动的临时实例响应里是有这个字段的）。

验证：新增脚本测试 22 项（全部 mock，不启动服务、不发真实请求），完整后端 unittest **578 项通过**（556 + 22），`app + tests + 脚本` AST 128 文件通过。在用户真实后端（查看器关闭状态）实跑一次，脚本正确以退出码 1 报出"需重启后端"。

### P6.0 第六批：修正一处自己引入的口径误标

页面顶部摘要原先把 `kind == "tool"` 的已完成的 span 数标成「工具会话」。这**与评测口径冲突**：`evaluation/runner.py:268` 的 `tool_session_count` 取的是 `observability_summary()["tool"]["call_count"]`，虽然过滤条件相同（`span_completed` + `kind` 匹配），但「Tool Sessions」在本项目里是评测报告中的固定术语（固定回放时恒为 0），拿它当 span 计数的标签会让两个数字被错误地互相替代。

已改为「工具 span」/「LLM span」/「节点完成」，并在摘要下方写明"与评测报告同一口径（只计已完成的 span，节点生命周期事件不计入）"。同时把这条契约固化为测试：在真实 fixture 上用后端的过滤条件重算一遍，逐项比对前端 `spanCounts()`，并断言 `span_started` 与 `span_completed` 数量一致、节点生命周期事件不影响计数。任一侧将来改动过滤条件，该测试会失败。

验证：`src/utils/trace.real.test.ts` 由 16 项增至 17 项，前端全量 **98 项通过**，`vue-tsc && vite build` 通过。

### P6.0 第七批：真实服务上的端到端验收通过

用户按 README 启用 `TRACE_VIEWER_ENABLED` / `TRACE_VIEWER_TOKEN` 并重启后端后，`check_trace_viewer.py` 在**真实服务**上八项全过、退出码 0：后端就绪与配置校验、查看器能力位、未带令牌应被拒绝（403）、运行摘要列表、一次真实规划请求、运行详情与节点事件、隐私扫描、增量轮询接口。本次 `run_id=run_20260912T112054281926Z_fc06f843`，事件 45 条、节点时间轴 8 条、状态 success。

验收过程暴露并修掉一个**自检脚本自身的过强假设**：`run_finalized` 是在规划响应返回**之后**才 emit 的（`plan_activity` 先发 `run_completed`，再调用 `finalize()`），而观测落盘走有界队列 + 单写线程，因此请求刚返回就立刻读取时终态事件可能尚未落盘。首次运行即在第 6 步报 `事件缺失 ['run_finalized']`。这是异步写入的必然结果而非功能缺陷，已改为对终态事件做短暂重试（默认 12 次 × 250ms），并在失败信息里带上重试次数。

验证：自检脚本测试由 22 项增至 24 项（新增"重试到终态事件落盘"与"用尽重试后报错"两项），完整后端 unittest **580 项通过**，`app + tests + 脚本` AST 128 文件通过；前端全量 98 项通过，构建通过。

仍未由我完成的验证：浏览器中的**像素级视觉确认**（时间条位置、字体、滚动、响应式断点）。本容器无法渲染真实浏览器，故该项留待用户肉眼确认。

### P6.0 第八批：修掉"测试污染生产观测库"

用户在页面里看到 6 条可疑运行（agent 模式、1.6–2.5 秒、5–6 个事件、0 个完成节点、含 `PLAN_DEGRADED` 与 `RUN_CANCELLED`），排查后确认：**这是测试套件写进生产观测库的伪造运行**。

根因：`tests/test_degraded_routes.py` **直接调用路由函数**（`asyncio.run(activity.plan_activity_stream(request))`），不经过任何 API 层 mock；而路由构造 `RunTrace` 时读 `get_settings().trace_viewer_enabled`。用户按 README 打开 `TRACE_VIEWER_ENABLED=true` 后，该测试就读到 true，于是走真实注册表、创建真实 SQLite 并写入伪造运行。这是**功能与宿主机配置耦合**导致的设计缺陷：只有"打开了观测查看器"的开发机上才会出现，之前一直没暴露。实测：跑一次 `tests.test_degraded_routes` 会让运行数 +6。

修复：
1. 新增 `tests/trace_isolation.py`，提供 `start_trace_isolation(test_case)`（显式 patch `activity._trace_event_sink` 为 None 并交给 `addCleanup` 还原）与 `isolated_trace_store(store)`（需要断言写入内容时指向临时库）。注意 Python 3.10 的 `TestCase` 没有 `enterContext`（3.11 才有），因此用显式 start/stop。
2. `tests/test_degraded_routes.py` 的 `setUp` 调用该工具。导入写成 `try: from .trace_isolation … except ImportError: from trace_isolation …`，因为 `tests/` 不是包，`discover` 与包导入两种加载方式都要能用。
3. 新增 `TraceStore.delete_runs(run_ids)`：**按 run_id 精确删除**运行及其事件，用于清理指定目标（如测试产物）。它不参与任何自动轮转——自动路径只标记归档、永不删除，这一点保持不变量。
4. 清理既有的 24 条测试产物：先用启发式（无耗时或耗时 < 1 秒）做 dry run 列出目标，确认保留的 3 条真实运行（31.0s / 41.9s / 一条 37.6s 进行中的 agent 运行）后才执行删除。

验证：完整后端套件 **581 项通过**，且跑完整套件后运行数 **3 → 3（新增 0）**，污染已消除；`delete_runs` 的定向性、孤儿事件清理、未知 run_id 与空输入的空操作均有测试覆盖。前端全量 98 项通过。

经验记录：只要测试直接调用路由函数，就必须显式关闭观测出口。新增此类的测试时，记得在 `setUp` 里加 `start_trace_isolation(self)`。

### P6.0 第九批：保留供应商业务错误码

用户的一条 fast 运行出现 `TOOL_PROVIDER_REJECTED ×1`，面板只能表示"被高德业务层拒绝"，无法定性。排查发现 `amap_service.py` 只读取响应体的 `status` 字段，**直接丢弃了 `info` 与 `infocode`** —— 而 `info` 正是写着 `INVALID_USER_KEY` / `CUQPS_HAS_EXCEEDED_THE_LIMIT` / `DAILY_QUERY_OVER_LIMIT` 的地方。这块数据本来就在响应里，是项目自己扔掉的，属于观测能力的真实缺口。

修的时候有一个必须先解决的隐私风险：`info` 是供应商生成的文本，在某些错误下会回显请求参数（含用户搜索关键词与城市）。用真实高德 Key 请求确认了形状：`{"status":"0","info":"INVALID_USER_KEY","infocode":"10001"}`，即错误码是纯大写加下划线。

实现（`tool_gateway.py`）：

- `extract_provider_code(info)`：**只在整段文本严格匹配 `^[A-Z][A-Z0-9_]{2,39}$` 时保留**，不做子串搜索，因此"关键词 + 码"这类拼接文本整体被丢弃；中文、空格、标点、URL、超长串、小写、含连字符一律拒绝。
- `resolve_error_detail(provider_code=, detail=)`：供应商码优先于通用子分类，两者互斥而非拼接，下游只需处理一个字段（展示与白名单都不用改）。
- `ToolOperationError` 新增可选 `provider_code` 参数；`amap_service` 的两处 REST `status != "1"` 分支传入 `data.get("info")`。

真实验证（用无效高德 Key 走项目自己的适配器）：span 记录 `error_code=TOOL_PROVIDER_REJECTED`、`tool_error_detail=INVALID_USER_KEY`，且事件序列中**不出现**用户关键词"玄武湖"与城市"南京"（均为 False）。前端 `detailLabel` 登记了常见高德码的中文说明（Key 无效 / QPS 超限 / 当日额度用尽），未登记的码原样展示而不是隐藏。

验证：后端定向测试由 41 项增至 45 项（形状过滤 14 例、优先级、span 到派生统计的端到端、回显关键词不落库），完整后端 unittest **587 项通过**；前端全量 **102 项通过**，构建通过；AST 129 文件通过。

### P6.0 第十批：实时性（增量跟随 + 自适应轮询）

用户反馈"实时性很差"。排查出三层原因，其中一层是真 bug：

1. **取数方式**：`refreshAll()` 每 2 秒**重拉全量运行详情**。一次 91 条事件、102 秒的运行，等于每秒都在重传同一批数据，新事件被淹没在重复数据里。
2. **增量接口是死代码**：`getTraceRunEvents()`（`?after_seq=N`）早已实现并有测试，但**前端从未调用**。
3. **轮询对象错误（真 bug）**：启动条件是"列表里存在任意 running"。后果是：正在看的那条运行一结束就停止轮询，**终态事件与摘要可能永远补不上**；反过来别处有 running 时又会持续全量刷新。这是"抓拍"而不是"跟随"。

改动：

- 新增 `mergeRunEvents(existing, incoming)` 与 `lastSequence(events)` 两个纯函数：按 sequence 去重排序**累加**（不能用赋值替换，否则每轮轮询都会把已渲染的历史事件抹掉），缺失 sequence 的事件追加到末尾。
- `followRun(runId)`：只取 `after_seq=已有最大 sequence` 之后的新事件并合并；收到 `run_finalized` 时同步刷新列表摘要行。
- 轮询改为**跟随当前选中的运行**：运行中 600ms 高频跟随；检测到结束后转入 4 轮 ×1.5s 收尾轮询，把终态事件补齐再停；空闲时不轮询。
- 摘要栏新增**运行时长秒表**（仅进行中显示，带脉冲点标记"正在跟随"）：进行中的运行服务端没有 `duration_ms`（收尾才写入），因此以"拿到详情的本地时刻"为基准，每次轮询重算。数字在走 = 前端确实在跟随，同时也是"卡了多久"的直接读数。
- 新增 `backend/watch_trace_stream.py`：终端侧跟随工具，只打印**新到达**的事件，用于不依赖浏览器验证增量行为（`--wait-for-new-run` 可先等一次新运行再跟随）。

实测（终端工具跟随一次真实运行）：事件逐条增量到达，`planner.llm.intent` 的 `span_started` 与 `span_completed` 分别在 2.5ms / 11207.7ms 出现，中间的时间差即该次 LLM 调用的真实耗时。

一个过程教训：组件测试首次跑出 `getTraceRunEvents` 调用数为 0，我据此判断"功能没生效"，实际是**测试写法问题**（`vi.advanceTimersByTimeAsync(700)` 在假定时器下推进不足），改用 2000ms 后立即正常。加插桩（打印 `vi.getTimerCount()` 与关键 ref）比反复猜测更快定位。

验证：前端全量 **109 项通过**（新增 `mergeRunEvents`/`lastSequence` 6 项与"跟随进行中的运行"组件测试 1 项），构建通过；后端完整 unittest **642 项通过**（新增 watch 工具测试 5 项），`watch_trace_stream.py` AST 通过。

### P6.0 第十一批：两级时间轴（节点内部可见）

用户的核心抱怨不是轮询太慢，而是**粒度太粗**："上下文节点不能是意图解析完成后卡几十秒、一点没动，然后直接变绿"。

排查结论：数据一直都在，是前端没画。真实 agent 运行的 `context_collection` 时间窗是 43.5 秒、内部有 38 条事件（5 次并发 `planner.llm.search`、5 次 `tool.amap.mcp.agent_maps_text_search`、天气、可用性、venue/restaurant 汇总），但时间轴**只画 5 个节点**：一条节点横条要等 `node_completed` 才出现，所以那 43 秒里界面上什么都不动，节点结束时"瞬间变绿"。最早的取舍——"子步骤不上主时间轴，避免与 `Nodes 40/50` 口径打架"——牺牲掉的正是用户最需要的东西。

改动（**纯前端，后端零改动**，全部复用已有事件）：

- `buildNodeLanes(timeline, events, totalMs)`：两级时间轴。子任务归属**通过 span 的 parent 链回溯**，不靠时间窗猜测（时间窗会把并发节点的子任务算错），并处理多层嵌套（`planner.context_collection` → `planner.llm.search` → `tool.amap.mcp.agent_maps_text_search`）。
- 节点条在进行中显示**斜纹并随时间生长**，`node_completed` 后才变实心；始终给节点条加 `进行中` 文案。
- 子泳道**逐条**绘制（不聚合），LLM 用紫色、工具用天蓝色区分"在等模型"还是"在等外部接口"；未结束的子任务按轴末端截断并标记 running；失败的子任务直接显示错误码与子分类。
- 交互：**进行中的节点默认展开**（最需要看的就是它此刻在干什么），已完成的默认折叠，点节点名可展开；另加"全部展开 / 全部折叠"。节点标签上提示"N 次内部调用"。

新增两份真实 fixture 作为测试输入：`real_trace_run.json`（fast，45 事件）与 `real_agent_run.json`（agent，75 事件、最短节点 43 秒）。后者是关键——fast 的上下文节点只有几百毫秒，无法证明"节点内部逐条可见"。

验证：前端全量 **128 项通过**（`buildNodeLanes` 纯函数 9 项 + agent 真实数据 8 项 + 组件展开交互 3 项），`vue-tsc && vite build` 通过；后端完整 unittest **650 项通过**（未改动后端，仅确认未被牵连）。

仍未做：fast 模式的上下文节点本身就只有 476ms，无可渐进——这是真实耗时，不是显示问题。SSE 推送仍不做，理由见上一批。

未做：SSE 推送。浏览器原生 `EventSource` 不支持自定义 Header，令牌只能进 URL，与既有"令牌不进 URL"的约束冲突；走 `fetch` + 流式读取可以带头，但断线重连、心跳与连接上限都要自己实现且无测试覆盖。考虑到 600ms 相对 30–100 秒的规划已足够，暂不引入。

过程中修掉三个真实缺陷：`_clip_string` 漏判 NUL 控制字符；`finalize()` 只写摘要行导致运行状态永远停在 `running`；写线程 `get(timeout=…)` 与 `flush()` 判定不一致导致“跑完立刻查”读到空数据；另有一处 `_apply_event` 的 `SELECT` 缺列触发 `IndexError` 并被写线程兜底 `except` 静默吞掉。

未做：归档文件的轮转策略。`/trace` 页面已可用，但只有把后端重启并打开查看器后才能看到真实数据。

### P6.0 第二批：工具错误安全子分类

把 `TOOL_UNAVAILABLE` / `TOOL_TIMEOUT` / `TOOL_PROVIDER_REJECTED` 这类聚合错误细化为可排查的原因，**不改变对外契约**：`ToolResult.error_code` 仍是原来六个稳定顶层码，子分类只作为附加诊断进入 Trace metadata。

分类闭集（`tool_gateway.py`）：`CONFIG_MISSING`、`AUTH_REJECTED`、`ENDPOINT_NOT_FOUND`、`RATE_LIMITED`、`PROVIDER_UNAVAILABLE`、`CONNECT_TIMEOUT`、`READ_TIMEOUT`、`WRITE_TIMEOUT`、`POOL_TIMEOUT`、`TLS_FAILURE`、`DNS_FAILURE`、`HTTP_STATUS_ERROR`、`INVALID_JSON`、`INVALID_SCHEMA`、`PROCESS_START_FAILED`、`DISCOVERY_INCOMPLETE`、`PROVIDER_REJECTED`。

安全约束：子分类**只能由异常类型与 HTTP 状态码推导，绝不解析异常文本**。异常消息常包含完整请求 URL（含 API Key 查询参数）、供应商原始响应或地点名称，一旦进入 Trace 就会随观测存储落盘。`ToolOperationError.detail` 经 `normalize_error_detail()` 只放行闭集值，自由文本被静默丢弃。

接入点：两个 REST 入口（同步/异步）的 timeout、transport、JSON、schema、配置缺失与 `status != "1"` 分支各自带上子分类；MCP 客户端把 `_ensure_client` 拆成「启动/initialize」与「工具发现」两段，分别记为 `PROCESS_START_FAILED` 与 `DISCOVERY_INCOMPLETE`（此前两者都落进同一个 `TOOL_UNAVAILABLE`，无法排查）。网关把 `detail` 作为 `tool_error_detail` 写入 span metadata，注册表与只读接口各加一次白名单，`derived` 新增 `error_detail_histogram`。

已知限制：httpx 的 DNS 解析失败与 TLS 握手失败共用 `ConnectError`，不解析异常文本就无法区分，因此统一记为 `DNS_FAILURE`（文案已写明是「连接建立失败」而不是断言 DNS）。高德对无效 Key 返回 HTTP 200 + body `status != 1`，无法在不额外探测的前提下区分「Key 无效 / 额度用尽 / 参数错误」，因此统一记为 `PROVIDER_REJECTED`。

验证：定向测试由 24 项增至 29 项（新增状态码映射、异常类型分类、自由文本拒绝、span 泄漏回归、`derived` 直方图）；完整后端 unittest **545 项通过**（基线 540 + 5）。真实链路验证用无效高德 Key 触发鉴权/业务拒绝：`TOOL_PROVIDER_REJECTED ×5 → └ PROVIDER_REJECTED ×5`，provider 维度为 `amap: search_poi×4 / get_weather×1`，隐私扫描确认 API Key、城市、用户输入均未出现在接口响应中。

前端：诊断栏改为「顶层错误码 → 子分类」两级展示并附中文说明（`utils/trace.ts` 的 `detailBreakdown` / `detailLabel`），纯函数测试由 33 项增至 37 项。

### P6.0 第三批：归档与保留策略

`RunTrace.finalize()` 现在会在写线程内触发一次保留检查，超出 `TRACE_VIEWER_MAX_RUNS` 时把最老的运行整段导出为 `data/trace-archive.jsonl`（一行一个 JSON，含 run 摘要字段与全部事件）并标记 `archived_at`；被归档的运行随后从默认列表隐去，但事件与运行行都留在库里。**任何情况下都不自动 DELETE**——清理只通过 `TraceStore.purge_archived_runs()` 显式调用，且只作用于已导出归档的运行。

两个开关刻意分开，避免"关掉导出"被误读成"关掉保留策略"：

- `auto_archive_enabled`：收尾后是否自动检查保留上限（测试与手动管理时关闭）；
- `archive_export_enabled`（配置项 `TRACE_VIEWER_ARCHIVE_ENABLED`）：归档前是否先导出 JSONL。关闭它仍会标记归档，因此库不会无上限增长。

导出未完整成功时只归档已成功落盘的那些，避免留下"已归档但归档文件里没有"的空洞。

本批修正了一个真实的设计歧义：初版只有一个 `archive_enabled` 开关，同时承担"是否自动归档"和"是否导出"两个含义，导致关闭导出的场景语义不明；拆成两个开关后才可精确表达。

验证：定向测试由 29 项增至 35 项（显式归档、自动归档、`events` 完整性、归档后仍在表中、导出关闭时不留文件、purge 只作用于已归档、purge 在无归档记录时是空操作）；完整后端 unittest **551 项通过**（批次二 545 + 6）。测试文件本身也修正了两处错误假设：把 7 次运行配 `max_runs=1000` 却期望有 2 次超限，以及把"关闭导出"当成"关闭归档"。

### P5.2：项目介绍与面试问答（2026-08-15）

新增 `docs/P5.2项目介绍与面试问答.md`，把 P5.0/P5.1 的事实底稿转为可口述材料。文档提供 30 秒、3 分钟和 10 分钟三层介绍，要求所有追问使用“问题—设计—代码—证据—边界”结构；专题题库覆盖 State/Harness、Fast/Agent、Place Skill、Tool Gateway、MCP 生命周期、Grounding、PlanningProblem、Greedy Shadow、路线可比漏斗、Repair v1/v2、fixed replay、Trace、case stability、隐私和现实边界。

材料选取四个真实失败案例作为深挖故事：Probe 的 `StringIO` 破坏 MCP stdio、上游 MCP POI identity 缺少坐标、协作式 deadline 无法硬取消阻塞调用、Repair 候选被二次 Validator 安全拒绝。每个案例都记录现象、排查证据、根因、修复/取舍和学习结论，避免只讲 happy path。文档还提供反问面试官问题、三轮模拟面试和 20 分自评表。

本批没有修改前后端、配置、依赖、测试或运行行为，也没有调用真实外部服务。P5 求职包装主线至此完成；下一步优先把推荐四条版放入真实简历排版，并通过口述练习找出仍无法解释的内容。只有练习暴露明确代码事实缺口且岗位收益足够时，才考虑新的开发阶段。

### P5.1：Agent 工程岗位简历项目经历（2026-08-15）

基于 P5.0 事实底稿和用户原始简历第一稿，新增 `docs/P5.1Agent工程岗位简历项目经历.md`。本批完全重写原来的功能罗列式项目描述，把主叙事调整为请求级 State/Harness 编排、类型化 Place Skill、Tool Gateway/MCP、真实 POI Grounding、fixed-replay/Trace 自动评测、Shadow 可比漏斗和 fail-closed Repair，提供推荐一页简历四条版、完整五条版、偏模型优化岗位的保守评测版、源码/验证证据映射、岗位要求匹配表和高频面试追问。

简历日期保留显式真实性条件：只有 2026 年 4 月确为真实启动时间时才使用 `2026.04—2026.08`；“美团黑客松项目”可以沿用用户原稿，但不得追加未取得的排名、官方采用或商业生产。材料主动删除或限制旧稿中的 Graph Memory RAG、正常链路线调用和执行闭环表述：当前是 SQLite Memory RAG、Neo4j 可选投影、walking route Probe-only、真实交易 Mock。

本批没有修改前后端、配置、依赖、测试或运行行为，也没有调用 Qwen、高德、MCP 或 Linux。下一步进入 P5.2，准备 30 秒、3 分钟和 10 分钟项目介绍，并围绕 State/Harness、MCP Gateway、Replay、Shadow、Repair rejected 和现实边界构建面试问答；没有明确求职收益时不恢复功能开发。

### P5.0：架构与求职证据复盘（2026-08-15）

P4 正式关闭后，项目不再默认追加功能或算法，而先把现有实现转化为可审计、可复述、可用于简历和面试的架构资产。新增 `docs/P5项目架构与求职证据地图.md`，统一记录一句话定位、现实能力边界、Production/Selectable/Shadow/Probe/Default-off/Mock 六级运行词典、系统架构图、Agent 主链时序、Fast/Agent 关系、模块源码映射、前后端技术栈、P0—P4 演进、关键 Windows/Linux 证据、测试分层解释和求职表述边界。

本批没有修改后端、前端、配置、依赖、API/SSE、Planner、Tool Gateway、Evaluation、数据库或测试，也没有调用 Qwen、高德、MCP 或 Linux 服务器。复盘仍以 `docs/P4最终消融与启用决策.md` 为发布事实源：Agent/Grounding/Validator 属于当前正常请求链，Fast 为可选快速路径，Greedy 继续 Shadow，walking 路线继续 Probe-only，Repair 继续 Default-off，交易执行继续 Mock。文档明确“项目 Production path”不等于商业生产部署，也不把跨阶段机制证据包装成严格因果消融。

P5.0 完成后，下一步依次为：根据目标 Agent 工程岗位编写定制简历项目经历；准备 30 秒、3 分钟和 10 分钟项目介绍以及架构追问；最后根据岗位差距决定是否开启一个独立、可评测的小范围补强任务。没有明确求职收益和验收指标时，不恢复功能开发。

### P4.2 第五批坐标契约修正 Handoff（2026-08-13）

第五批需求/耗时修正的 Linux fixed-replay smoke 已通过：fast/agent 各 10 次全部 success、acceptance 均为 0.70，replay miss 与 run-id mismatch 为空，20 个 run_id 全部唯一，Shadow policy/status 均保持预期。真实 Agent 双运行也证明前两类问题已解决：两轮均 success，venue 搜索从三次降到一次，requirements 为 venue=1/restaurant=1，无 unordered append；首轮实时/REST 来源、第二轮两次 cache replay 均正常。冷运行约 175 秒、缓存运行约 79 秒，最大耗时转为 plan LLM 的约 128/70 秒，首轮没有再跨越 240 秒 deadline。

严格 Probe 没有被“请求 success”掩盖：两轮 venue 都有 20 个候选、provider ID 和具体名称，但 `grounded=0 / invalid_coordinates=20`；公园 requirement 匹配 16 条却 `grounded_matching=0`，所以 Shadow 合理地以 `UNGROUNDED_CANDIDATE` infeasible。restaurant 的 8 条 REST 候选全部 grounded。来源与数量已经提示 MCP/REST 解析差异；随后审计 PyPI 官方 `amap-mcp-server==0.1.11` 源码确认，`maps_text_search` 只返回 `id/name/address/typecode`，不返回原始 POI location，`maps_search_detail` 才包含 location。项目旧 `_parse_mcp_pois` 对缺失 location 构造 `Location(0,0)`，因此问题是供应商契约适配，不是高德没有地点、ContextVar 丢失或 grounded 门槛过严。

修正对 Agent 算法证据坚持 fail closed：共享解析器暂时保留公共 POI 接口既有的必填 Location 响应形状，避免本批静默破坏 API；但 `AmapAgentTool` 只把坐标有效的 POI写入请求级结构证据。0.1.11 identity-only 列表仍供 Agent 阅读，collector 得到 parsed-empty 后触发现有一次 REST fallback，并缓存最终带坐标证据。没有逐一对 20 个 POI 调 `maps_search_detail`，避免把首轮再增加大量 MCP 调用；没有放宽 grounded、增加 deadline、修改 Planner/Production/greedy/API/SSE/前端/数据库。类型字段同时兼容上游 `typecode`。公共 POI schema 将未知坐标表示为 0,0 是既有兼容债务，后续若改为 Optional 必须作为独立 API 迁移处理，不能夹带在 Shadow 修正中。

Windows 通过 63 项地图/Context 直接边界、125 项 P4.2 扩展、420 项完整后端 unittest、104 文件 AST 和 diff check；均为 fake/mock/offline，外部 Qwen、高德和 MCP 调用为 0。Linux 尚需重跑 fixed smoke 与真实双运行。真实验收预期首轮 venue evidence 同时出现一次 MCP 尝试与一次 REST fallback，第二轮为 cache replay；venue/restaurant candidate admission 均应出现 grounded 候选，两个 requirements 都应有 grounded matching，Shadow 应 feasible、selection count=2，类别关系为 exact 或 shadow subsequence。真实结果前不得宣称第五批完全关闭。

Linux 最终验收已完成。fixed-replay smoke 20 次无 replay miss 或 run-id mismatch，fast/agent 各 10 次均为对应 policy 的 evaluated。真实双运行均 success、error code 为空、evidence AVAILABLE；首轮来源 `amap_mcp_same_call=2 / amap_rest_existing_fallback=2`，第二轮 `process_cache_replay=4`。venue/restaurant 各 8 个候选，missing ID、generic name、invalid coordinates 均为 0，grounded 均为 8；两个有序 requirements 分别有 8 个 matching/grounded matching。Shadow 两轮均 feasible、violation 为空、selection count=2，Production/Shadow 类别关系均为 `EXACT_MATCH`。隐私扫描为空，严格脚本输出 `p4_2_batch_5_coordinate_live_validation = OK`。P4.2 第五批坐标契约修正正式关闭。

### P4.2 第二批 Completion Handoff

P4.2 第二批已完成 Windows 编码与本地验证，Linux 真实链路尚待王明阳执行。本批为第一批留下的关键不确定性建立可运行证据：真实 HelloAgents + 高德 MCP 是否能把请求级 `ContextVar` 穿过项目线程边界带到 `AmapAgentTool`，以及同一进程第二次相同搜索是否能从复合缓存重放结构化 POI 证据。

首次 Linux probe 两轮均在 `context_collection` 以 `TOOL_UNAVAILABLE` 降级。分层诊断确认 LLM intent 成功、MCP 包与密钥正常、同一 Adapter 可发现 16 个工具；真正根因是 probe 用 `redirect_stderr(StringIO())` 隐藏日志，而 FastMCP stdio transport 会把当前 `sys.stderr` 交给 uvx 子进程，`StringIO` 没有 `fileno()`，导致探针自己破坏了 MCP 启动环境。修复改用 OS-backed `TemporaryFile`，既保留真实文件描述符又不输出内部日志；失败投影增加 active/completed node 与稳定 error event allowlist，不包含异常原文。修复后 Windows 定向仍为 77 项、完整后端 384 项、AST 102 文件通过；Linux 真实双运行需在补丁推送后重验，旧失败不得作为 ContextVar 或生产 MCP 故障证据。

实现新增三类稳定来源：`amap_mcp_same_call` 表示同一次 MCP 返回同时产生文本和结构化 POI；`amap_rest_existing_fallback` 表示既有 REST 降级；`process_cache_replay` 表示复合缓存向当前请求重放证据。Agent Context 汇总 `source_counts`，节点 Trace 新增 `planning_context_evidence_collected`，但只允许 evidence status、来源计数和 venue/restaurant 的 attempt/parsed/candidate 数量，禁止记录用户消息、Agent 文本、POI ID、名称、地址或坐标。

新增服务器 CLI `backend/probe_agent_evidence.py`，在一个进程内运行 1～3 次相同语义的 agent 请求，默认两次。它屏蔽 Planner、HelloAgents、MCP 的内部 stdout/stderr，只输出 allowlist JSON，并在 finally 中关闭 Place Skill 与 Amap MCP 客户端。该工具不是新 HTTP API，不修改生产请求响应；第一次运行用于观察真实同调用或既有 REST 来源，第二次用于观察进程缓存回放。Windows 使用 mock/fake 完成隐私、关闭、来源聚合和节点 Trace 契约测试，没有调用 Qwen、高德或外部 MCP。

Windows 证据为：P4.2 第二批定向 77 项通过，完整后端 unittest 384 项通过，`app + tests + probe` AST 102 个文件通过。当前不得声称 Linux 真实传播成立；服务器验收至少要求两次运行均有唯一 run_id、Context Trace 每次恰好一条、Agent Shadow 为 `agent-shadow-v1 / evaluated`、结构化候选非空、第一轮出现实时/既有降级来源、第二轮至少出现一次 `process_cache_replay`，且 JSON 无地点身份和内部日志。若第二轮没有 cache replay，应先检查两轮搜索关键词是否稳定；若第一轮 evidence unavailable，应检查 HelloAgents 内部是否另起未继承上下文的线程，禁止退回进程级全局 collector。

Linux 修复后真实双运行已通过自动验收：两轮 status 均为 success、error/event error 均为空、五个 Planner 节点全部完成、Context evidence Trace 各一条、run_id 唯一。首轮来源为 `amap_mcp_same_call=1`，第二轮为 `process_cache_replay=1`，证明真实工具同调用捕获与同进程复合缓存重放均成立；两轮 Shadow 均为 `agent-shadow-v1 / evaluated`。探针捕获 6707 个内部日志字符而未输出内容，隐私 key 检查通过，MCP/Skill finally 关闭未报错。P4.2 第二批技术链路至此完成 Windows/Linux 验证。

该结果不等于质量通过：restaurant 每轮有 1 次解析、20 个候选，venue 每轮为 attempt=0/candidate=0，因此总体 evidence 仅 PARTIAL；Shadow 只有 20 个餐饮候选，requirement=1，因 `MISSING_REQUIRED_CANDIDATE` 判 infeasible；production selection count 也为 0，双方不可比较。下一步应把 venue Agent 为什么未调用 `maps_text_search`、公园硬需求如何进入 requirement，以及 production Grounding 为什么没有稳定选择作为独立质量诊断，不能通过放宽验收或让 greedy 接管生产来掩盖。

### P4.2 第一批 Completion Handoff

P4.2 第一批已完成 Windows/Linux 固定回放验证并正式关闭。本批把 Agent 主链路原本只存在于搜索 Agent 文本中的 POI 事实前移为请求级结构化证据：`AmapAgentTool` 对同一次 `maps_text_search` 返回值同时保留原始文本和类型化 `POIInfo`，不解析 Agent 自然语言、不追加一次高德或 REST 搜索，也不改变 Prompt。请求级 collector 使用 `ContextVar`、线程安全容器和显式线程上下文传播，venue/restaurant 并发与其内部关键词并发不会共享证据；进程级搜索缓存升级为“文本 + 证据”复合项，命中缓存时向当前请求重放结构化证据，避免文本命中后证据消失。

`PlanningContextArtifacts` 新增 additive `poi_candidate_evidence`，状态区分 `AVAILABLE`、`PARTIAL`、`UNAVAILABLE`，并保存分类型的尝试数、解析数和候选数。Agent 仍用原来的文本生成方案；只有 Grounding 完成、production timeline 获得稳定 POI ID 后，才由共享 PlanningProblem adapter 将“生成前采集的结构化候选”映射成约束问题并运行 `agent-shadow-v1`。Solver 输入不从最终方案反推；最终方案只用于既有 production ID 比较。fast 仍在原生成节点运行 `fast-shadow-v2`，两条生产链路与 API/SSE 响应均未切换。

Fixed replay 的 agent Context 现在从同一 fixture 候选目录物化结构化候选和稳定 replay ID，因此离线评测可以测 Agent Shadow，而不会启动地图/MCP。该目录只代表版本化测试证据，不代表实时营业、价格、库存或可预订性。Windows/Linux 均通过 106 项 P4.2 定向、380 项完整后端 unittest 和 100 个 `app + tests` Python AST；Windows smart-horse 限域 diff check 通过。Linux 20 次 smoke 的 fast/agent success 均为 1.0、acceptance 均为 0.70，P50 为 15961.643/31588.745 ms，P95 为 44873.033/60670.236 ms；Nodes 40/50、LLM Calls 19/20，无 degraded、error、LLM/tool error、Tool Session 或 observed retry。

Linux 严格检查得到 `replay_misses=[]`、`run_id_mismatches=[]`、runs=20、unique_run_ids=20。fast 10 次均以 `fast-shadow-v2` evaluated；agent 10 次均以 `agent-shadow-v1` evaluated，reason 全为 `None`，不再出现 `STRUCTURED_CANDIDATES_UNAVAILABLE` skipped。两种模式在同一 fixed-replay 候选目录下均为 feasible=8、infeasible=2、comparable=8、exact-match rate=0，违反各为预算超限 1 和必选候选缺失 1，comparison 分布也一致。该一致性证明共享证据/adapter/solver 接线对称，不证明两条生产链相同或 greedy 更优。本批仍为 shadow-only；真实 HelloAgents/MCP 同调用捕获和 ContextVar 传播尚未通过一次真实 Agent 请求验证，应作为 P4.2 第二批最小任务，而不是把 fixed replay 结果冒充实时工具证明。

### P4.1 Batch 5 Completion Handoff

P4.1 第五批已完成 Windows/Linux 验证并正式关闭。新增纯 `case_stability` 聚合，将已有 `--repetitions` 产生的 run 按 `(case_id, mode)` 分组，并以脱敏语义签名区分 `INSUFFICIENT_REPETITIONS`、`STABLE` 与 `VARIABLE`。签名只包含 production status/error、acceptance 及失败码、shadow status/reason/policy/solve/comparison、双方选择数量、overlap 和 violation；run_id、plan_id、延迟、完整 plan、候选身份、名称、地址、坐标和消息均不参与且不写入报告。

`EvalReport` 新增默认空字典的 additive `case_stability` 字段，旧 schema 1.0 构造保持兼容。mode 摘要同时报告 run/case/assessable/stable/variable/insufficient 与 stable rate；case 明细报告语义变体数、主导变体比例、production acceptance/status/failure、shadow status/reason/policy/solve/comparison/violation 分布。新增中性 evidence state，将 production acceptance 与 shadow feasible/infeasible/unavailable 组合成调查线索，但不输出 winner、better 或 uplift。Markdown 只列 mode 摘要、中性 evidence state 和 VARIABLE case；JSON 保留全部 case 明细。

本批不修改 Planner、PlanningProblem、greedy、State、API/SSE、acceptance、Prompt、Grounding、Validator、前端、数据库或执行。Windows 使用本地 fixture/fake planner 通过直接 21 项、P4/Evaluation 扩展回归 172 项、完整后端 unittest 375 项、`app + tests` AST 99 个文件和 smart-horse 限域 `git diff --check`；没有调用 Qwen、高德或外部 MCP。Linux 已复跑原 smoke，并执行 `full + fast + repetitions=3` 的 150 次评测，确认 50 个 case 各有 3 轮、case stability 计数守恒、policy 为 `fast-shadow-v2`、replay/run_id 完整且稳定性报告不含候选身份。重复性不是质量，evidence state 也不是 solver 胜负；在完成质量归因前 greedy 继续 shadow-only。

Linux 首轮验证确认原 20 次 smoke 正常，单轮 fast/agent 各 10 个 case 均为 `INSUFFICIENT_REPETITIONS`；full fast 三轮的 4.2MB JSON 完整保存，runs=150、unique run_id=150、case_count/assessable=50/50、stable/variable=48/2、insufficient=0、每 case 三轮且 policy 仅 `fast-shadow-v2`。随后 Markdown 在 VARIABLE case 格式化分支因 `.format(mode=mode, **case)` 重复传入 `mode` 而退出；核心 JSON 未受损。修复提交删除重复参数并补真实 VARIABLE 表格回归断言，Windows 直接 21 项与完整 375 项通过；Linux 已从原 JSON 成功重建 Markdown，无需重跑 150 次。

最终严格检查得到 `replay_misses=[]`、`run_id_mismatches=[]`、`privacy_hits=[]` 和 `p4_1_batch_5_final_validation=OK`。两个 VARIABLE case 分别是：`generic_attraction_bj` 三轮 production 全部成功且 acceptance=1.0，shadow 也全部 feasible，但双方选择关系在 `SHADOW_SUBSEQUENCE_OF_PRODUCTION` 两次与 `PARTIAL_OVERLAP` 一次之间变化；`sparse_multi_stop_bj` 三轮 production 都以 success 返回但因期望 degraded 而 acceptance=0，shadow 两次因 `MISSING_REQUIRED_CANDIDATE` infeasible、一次 feasible 且不可比较。前者是选择结构波动，后者是稀疏候选充分性波动；两者都不是 solver 胜负证据。下一步必须先设计双方对称的质量归因口径，greedy 继续保持 shadow-only。

### P4.1 Batch 4 Completion Handoff

P4.1 第四批已完成 Windows/Linux 验证并正式关闭。新增纯确定性 `constraint_shadow_comparison`，将旧的“shadow 等于 production 前缀”布尔比较替换为完整有序序列的严格比较，并输出 `EXACT_MATCH`、同集合异序、双方子序列、部分重叠、完全不相交和不可比较七类稳定诊断。比较结果只保存双方选择数量、重叠数量、稳定代码和 exact-match 布尔值，不保存或输出候选 ID。

shadow policy 从 `fast-shadow-v1` 升级为 `fast-shadow-v2`，防止新旧 match rate 口径静默混合。请求级 `ConstraintShadowArtifacts` 保留完整 ID 仅供当次内存比较，Evaluation 白名单投影和 Trace 只暴露安全诊断字段；mode/tag 聚合与 Markdown 新增 comparison code 分布。生产计划、greedy 选择、API/SSE、acceptance、Prompt、Grounding、Validator、前端、数据库和执行均未改变，agent 仍按结构化候选缺失明确 skipped。

Windows/Linux 均通过直接 37 项、P4/Planner/Place Evidence/Evaluation 扩展回归 167 项、完整后端 unittest 366 项和 `app + tests` AST 97 个文件；Windows smart-horse 限域 `git diff --check` 通过。Linux 20 次 smoke 的 fast/agent success 为 1.0/1.0、acceptance 为 0.70/0.60，P50 为 18192.417/32910.208 ms，P95 为 47873.535/54899.123 ms；Nodes 40/50、LLM Calls 19/20，无 degraded、error、LLM/tool error、Tool Session 或 observed retry。`replay_misses=[]`、`run_id_mismatches=[]`，20 个 run_id 全部唯一。

fast shadow 10 次全部 evaluated、无 skipped/failed，其中 8 次 feasible、2 次 infeasible；8 个可比较样本在 v2 严格口径下没有 exact match，分类为 `SHADOW_SUBSEQUENCE_OF_PRODUCTION=4`、`PARTIAL_OVERLAP=1`、`DISJOINT_SELECTIONS=3`。`friends_barbecue_sh` 属于 shadow 是 production 的有序子序列，`solo_museum_sz` 完全不重叠，`nearby_tianhe_gz` 部分重叠；另外 2 次 infeasible 分别为 `MISSING_REQUIRED_CANDIDATE=1` 和 `BUDGET_EXCEEDED=1`。agent 仍为 10 次 `STRUCTURED_CANDIDATES_UNAVAILABLE` skipped。旧 v1 的 0.5 match rate 与 v2 的 0.0 exact-match rate 口径不同，不能解释为质量下降；本轮 feasible 数量变化也受未被 fixed replay 消除的 LLM 方差影响。下一步先设计重复/full 评测和差异质量归因，仍不让 greedy 接管生产。

### P4.1 Batch 3 Completion Handoff

P4.1 第三批已完成 Windows/Linux 验证并正式关闭。固定回放现在通过 `materialize_replay_context()` 深拷贝 fast Context，并为缺少记录 ID 的候选生成与 POI catalog 完全一致的 `replay:<fixture_id>:<group>:<index>` 身份；fixture 模型和 baseline_v2 JSON 不会被原地修改，已有显式记录 ID 也不会被覆盖。

PlanningProblem adapter 现在保留 `replay:*` 命名空间，真实供应商原始 ID 仍映射为 `amap:*`，已经规范化的 `amap:*` 不会重复加前缀，真正缺少 ID 的非回放候选继续使用 `derived:*` 且 `grounded=False`。使用回放身份时新增 `EVALUATION_REPLAY_ID_USED` 映射披露码；评测限制同时明确 replay identity 只能证明版本化 fixture 来源，不能证明实时高德可用性、当前营业或现实可进入。

本批没有修改 fixture JSON、生产高德数据、API/SSE、Prompt、fast/agent 选择算法、Grounding、Validator、acceptance、前端、数据库或执行，也没有让 greedy 接管生产。Windows/Linux 均通过身份链路定向 51 项、P4/Planner/Place Evidence/Evaluation 扩展回归 162 项、完整后端 unittest 361 项和 `app + tests` AST 95 个文件；Windows `git diff --check` 通过。

Linux 20 次 smoke 的 fast/agent success 为 1.0/1.0、acceptance 为 0.70/0.60，P50 为 16656.398/30046.841 ms，P95 为 31389.78/49599.61 ms；Nodes 40/50、LLM Calls 19/20，无 degraded、error、LLM/tool error、Tool Session 或 observed retry。fast shadow 10 次全部 evaluated、无失败，feasible 从第二批的 0 增至 6，comparable=6、selection match=3/6；`EVALUATION_REPLAY_ID_USED=9`，`DERIVED_CANDIDATE_ID` 与 `UNGROUNDED_CANDIDATE` 不再出现。剩余 infeasible 由 `BUDGET_EXCEEDED=1` 和 `MISSING_REQUIRED_CANDIDATE=3` 构成；agent 仍为 10 次 `STRUCTURED_CANDIDATES_UNAVAILABLE` skipped。`replay_misses=[]`、`run_id_mismatches=[]`，20 个 run_id 全部唯一。该结果证明回放身份链修复，不证明 greedy 质量更高；延迟变化也不能与更换密钥后的单次 LLM 运行分离。

### P4.1 Batch 2 Completion Handoff

P4.1 第二批已完成 Windows/Linux 验证并正式关闭。新增 `app.evaluation.constraint_shadow`，只从请求级 `AgentRunState.constraint_shadow` 生成脱敏评测投影；Evaluation 不解析 Trace，也不序列化完整 `PlanningProblem`、候选/生产 POI ID、名称、地址、坐标或用户消息。`EvalRunResult` 增加默认空字典的 additive 字段，旧构造仍能按 schema 1.0 解析。

单次摘要只保存 shadow status、policy version、reason、requirement/candidate/selection 数量、solve status、选择一致布尔值和稳定 violation/mapping code。模式与标签切片共享同一聚合函数，新增 reported/evaluated/skipped/failed、evaluation rate、feasible/infeasible、comparable、selection match、policy/reason/violation/mapping 分布。`feasible_rate` 只以 evaluated 为分母，`selection_match_rate` 只以可比较样本为分母；agent 全部 skipped 时两者为 `None`，不会误报为 0。每个稳定代码每次 run 最多计数一次。

Markdown 新增 `Constraint Shadow` 与代码分布表，详细 tag slice shadow 仍保留在 JSON，避免摘要膨胀。shadow 数据是诊断证据，不进入 acceptance failure，不修改生产选择、API/SSE、节点、Prompt、Grounding、Validator、前端或数据库。Windows 已通过 P4.1/P4/State/Nodes/Evaluation 定向 71 项、Planner/Place Evidence/Evaluation 扩展回归 194 项、完整后端 unittest 357 项、`app + tests` AST 95 个文件和 `git diff --check`；Runner 集成测试额外连续 5 次通过。测试使用本地 fixture，没有调用 Qwen、高德或外部 MCP。

Linux 同样通过 71/194/357/95，王明阳确认其他约定结果符合预期。20 次 smoke 的 fast/agent success 与 acceptance 均为 1.0/0.70，P50 为 25986.818/62276.213 ms，P95 为 33426.865/72369.051 ms；Nodes 40/50、LLM Calls 19/20，无 LLM/tool error、Tool Session 或 observed retry。expected status 均为 0.8，hard constraints、budget、grounding 均为 1.0，timeline 为 0.9/1.0，Validator 均为 0.5；两种模式各有 2 个 expected_status 和 1 个 Validator failure。

新增 shadow 报告符合契约：fast 10 次全部 reported/evaluated、无 skipped/failed，但 feasible rate 为 0、comparable 为 0、match rate 为 `None`；agent 10 次全部 `skipped / STRUCTURED_CANDIDATES_UNAVAILABLE`，feasible/match 均为 `None`。fast 主要 violation 为 `UNGROUNDED_CANDIDATE` 7 次、`MISSING_REQUIRED_CANDIDATE` 3 次和 `BUDGET_EXCEEDED` 1 次；9 次出现 `DERIVED_CANDIDATE_ID` 与 `DISTANCE_UNAVAILABLE`。本地审计确认 baseline_v2 的 8 个 fixture 中所有 fast 候选均缺少供应商 ID，因此 0 feasible 是严格证据政策成功暴露的回放数据盲区，不等于 greedy 生产质量为零。下一步必须先解决评测 fixture 身份/来源语义，不能据此切换生产 solver，也不能简单填造高德 ID。

### P4.1 Batch 1 Completion Handoff

P4.1 第一批已经完成 Windows/Linux 验证并正式关闭。新增 `app.agents.planning_problem_adapter`，把 fast Context 中的结构化高德候选、请求时间窗、预算、用户有序硬行程、其余硬关键词、偏好与场景信息适配为 P4.0 的冻结 `PlanningProblem`。适配器是纯函数，不调用 LLM、地图、MCP 或数据库，也不修改 Planner 原始字典。

显式 `hard_trip_items` 保持用户顺序；未被有序行程覆盖的硬活动/餐饮关键词在别名去重后追加。没有显式硬要求时只应用现有 fast 行程契约的通用 `venue → restaurant` 类别要求，不写死麻将、火锅、KTV 等具体业务。候选标签只采信供应商 name/type/address；Context 的搜索 `keyword` 不参与证据判断。真实高德 ID 映射为 `amap:<id>`；缺失 ID 使用稳定摘要但必须 `grounded=False`。费用和时长沿用 fast 当前固定估算并标记 `deterministic_estimate`；只有家庭坐标与候选坐标都有效时才计算直线距离估算。API 没有数值距离上限，因此不能把 5km 检索半径或“别太远”冒充 `max_distance_m`。

`AgentRunState` 新增请求级 `ConstraintShadowArtifacts`。fast 在旧方案生成完成后旁路运行 greedy baseline，保存问题、结果、旧方案 POI ID、选择是否一致、映射披露码和 `fast-shadow-v1` 政策版本；旧方案仍是唯一 API/SSE 返回。agent Context 没有同等结构化候选，明确记录 `skipped / STRUCTURED_CANDIDATES_UNAVAILABLE`，不解析 LLM 文本、不重复搜索、不用 Grounding 后成品倒推候选。适配或求解异常只记录 `CONSTRAINT_SHADOW_FAILED`，不会改变旧方案。新增 `constraint_shadow_completed` 非 span Trace，只记录模式、计数、状态、违反码和映射码，不记录消息、地点、地址、坐标或原始 POI ID，因此 Nodes、LLM Calls 与 Tool Sessions 口径应保持不变。

Windows/Linux 均通过 P4.1/P4/State/Nodes 定向 54 项、Planner/Context/Intent/Quality/Place Evidence 相关回归 126 项、完整后端 unittest 352 项和 `app + tests` AST 93 个文件；Windows `git diff --check` 通过。Linux fixed-replay smoke 的 fast/agent 各运行 10 次，success 与 acceptance 均为 1.0/0.70，P50 为 28240.628/65498.651 ms，P95 为 52366.305/84446.125 ms。Nodes 为 40/50、LLM Calls 为 19/20，LLM/tool error、observed retry 与 Tool Sessions 均为 0；expected status 均为 0.8，hard constraints、budget、grounding 均为 1.0，timeline 为 0.9/1.0，Validator 均为 0.5。fast/agent 各有 2 个 expected_status 和 1 个 Validator failure；王明阳确认 shadow 事件、replay/run_id 完整性与其他约定结果均符合预期。

本批没有让 solver 接管生产选择，没有修改 API/SSE Schema、Prompt、Grounding、Validator、Evaluation、前端、数据库或执行，也没有实现 agent 结构化 Context、真实价格/营业状态/路线距离、数值“附近”约束、Repair、Beam/DP/OR-Tools、retry、缓存、熔断或工具预算。下一步先汇总 shadow 的 feasible rate、主要 violation、selection match rate 与 mapping issue 分布，再设计 P4.1 后续批次；不能仅凭单次 smoke acceptance 切换生产算法。

### P4.0 Batch 1 Completion Handoff

P4.0 第一批已完成 Windows/Linux 验证并正式关闭。项目新增独立的 `PlanningProblem` 类型化领域契约和 `solve_greedy()` 确定性基线，但没有接入 fast/agent 生产路径、AgentRunState、节点 Trace、Validator 或 Evaluation。它的职责是先固定约束求解语言和算法对照组，避免在输入语义、线上接线和复杂优化器同时变化时失去可诊断性。

类型化模型用 `MeasuredInt(value, source)` 明确区分 `provider_fact`、`deterministic_estimate` 与 `unknown`；未知费用、时长和距离不会被默认为零。规划问题包含绝对分钟时间窗、有序必选项、候选、预算、距离上限、偏好和场景标签；求解结果包含可行/不可行状态、选择、总量、逐项软评分与稳定违反代码。贪心基线先按地点证据、时长、预算和距离执行硬过滤，再用偏好、场景和已知距离评分，最后用费用、时长、距离与稳定 candidate ID 破平局。它明确不是全局最优算法，后续才能以同一问题契约比较 Beam、DP 或 OR-Tools。

Windows/Linux 均通过新增模型与求解器直接 unittest 19 项、fast/Validator/Evaluation/地点证据相关回归 58 项、完整后端 unittest 341 项和 `app + tests` AST 91 个文件。现有 FastAPI/Starlette/Authlib warning、FastMCP worker INFO、离线 fallback 和稳定错误样例日志属于既有测试预期。

Linux fixed-replay smoke 的 fast/agent 各运行 10 次，success 均为 1.0、acceptance 均为 0.70，P50 为 27083.08/62266.023 ms，P95 为 46286.533/78229.967 ms；Nodes 40/50、LLM Calls 19/20，LLM/tool error、observed retry 与 Tool Sessions 均为 0。两种模式 expected status 均为 0.8，hard constraints、budget、grounding 均为 1.0，timeline 为 0.9/1.0，Validator 均为 0.6；各有 2 个 expected_status 和 1 个 Validator failure。replay misses 与 run_id mismatches 为空，20 个 run_id 全部唯一，其余约定输出符合预期。Acceptance/Validator 较前次变化属于现有 LLM 方差，不能归因于尚未接线的 greedy baseline。

### P3.1 Batch 3 Completion Handoff

P3.1 第三批已完成 Windows/Linux 验证并正式关闭。地点证据规则的唯一所有者现在是 `app.domain.place_evidence`：关键词别名、泛化名称、坐标合法性和避让等价判断由 domain 公开函数负责，`planner_poi_rules` 只保留兼容包装与 Planner 特有的搜索、排序、标签和计划项同步职责。修正后的坐标语义允许合法的本初子午线点 `(0, 39.9)`，但拒绝 `(0, 0)`、越界值和非有限值；短真实品牌名不再被“影院/影城”等子串误判为泛化占位符。

`PlaceAuthenticitySkill` 已作为显式依赖接入 **agent Grounding**，fast 主路径不调用它。已有完整 POI 与搜索候选只在存在硬关键词时进入类型化证据评估：有 accepted 才进入旧排序；成功但零 accepted 会继续下一个搜索词；真实工具失败才对当前节点切换一次确定性兼容规则，后续搜索不重复调用失败 Skill。无硬关键词节点保持旧 Grounding 行为。生产组合根新增懒加载、进程级线程安全 singleton，FastAPI shutdown 显式关闭；固定评测使用进程内 `ReplayPlaceAuthenticitySkill` 执行同一 domain 政策，不启动 stdio MCP，回放目录为缺少供应商 ID 的旧 fixture 生成稳定、可追溯的 replay record ID，所以 smoke 的 Tool Sessions 仍应为 0。

Windows 未调用 Qwen、高德、外部 MCP 或真实 stdio，直接契约 68 项、P3 扩展回归 128 项、完整后端 unittest 322 项、`app + tests` AST 87 个文件和 `git diff --check` 均通过。Linux 同样通过 68/128/322/87，王明阳确认真实本地 Skill 生命周期与预期一致。FastMCP worker INFO、Authlib/Pydantic/FastAPI deprecation warning、离线 fallback 和稳定错误样例日志均为既有测试预期。

Linux fixed-replay smoke 的 fast/agent 各运行 10 次，success 均为 1.0，acceptance 为 0.70/0.60；Nodes、LLM Calls、Tool Sessions、错误与 observed retry 等其他约定口径均符合预期。fast 有 2 个 expected_status 和 1 个 Validator failure；agent 有 2 个 expected_status、1 个 budget_limit 和 1 个 Validator failure。`replay_misses=[]`、`run_id_mismatches=[]`、runs=20、unique_run_ids=20，仓库状态也符合约定。本批没有记录未提供的 P50/P95 原始数值，不能用本次较高 acceptance 声称 Skill 接线提升了模型质量。

### P3.1 Batch 2 Completion Handoff

P3.1 第二批已完成 Windows/Linux 验证并正式关闭。项目新增运行时 `PlaceAuthenticitySkill`，以 `PlaceEvidenceRequest → ToolResult[PlaceEvidenceBatchResult]` 为公开内部契约，经 `ToolGateway(provider=smart_horse, transport=mcp, operation=assess_place_candidates)` 和项目 `MCPClientAdapter` 调用第一批自有 Server。Skill 对 MCP 文本执行 JSON 与 Pydantic 双重校验，保留 `TOOL_TIMEOUT`、`TOOL_UNAVAILABLE`、`TOOL_INVALID_RESPONSE` 等稳定失败；成功但 `accepted_count=0` 仍是有效领域结论，不会与工具故障混淆。

本地 Server 使用当前后端 `sys.executable -m app.mcp_servers.nearby_life_server`、固定 backend cwd 和 keep-alive stdio session；仅在首次调用时懒启动，`close()` 幂等释放 Client/session/进程/loop/thread。Server 与 Skill 共享无副作用 `nearby_life_contract.py`，避免客户端导入 Server 实现时在主进程构造 FastMCP 对象。本批没有建立全局 Skill singleton、修改 FastAPI shutdown，或接入 Planner、Grounding、AmapService、API、Prompt、Validator、前端和数据库。

Windows/Linux 均通过地点证据、Server 与 Skill 直接 unittest 24 项、P3 扩展回归 150 项、完整后端 unittest 313 项和 `app + tests` AST 87 个文件。Linux 真实 Skill stdio 生命周期得到 `success=True`、`error_code=None`、`accepted_count=1`、`policy_version=place-evidence-v1` 和 `skill_closed=True`。Linux fast/agent 各 10 次 smoke 全部成功，acceptance 为 0.40/0.60，P50 为 27855.116/63816.621 ms，P95 为 34502.306/73604.609 ms；Nodes 40/50、LLM Calls 19/20，无 degraded、error、LLM/tool error 或 observed retry。expected status 均为 0.8，hard constraints、budget、grounding 均为 1.0，timeline 为 0.9/1.0，Validator 为 0.1/0.3；fast 有 2 个 expected_status 和 4 个 Validator failure，agent 有 2 个 expected_status 和 2 个 Validator failure。其余 replay/run_id 完整性检查符合预期。固定回放尚未接入 Skill，因此 Tool Sessions=0 正常；下一批先统一旧 POI 规则与新 domain 的所有权，再以显式依赖将 Skill 接入 agent Grounding。

### P3.1 Batch 1 Completion Handoff

P3.1 第一批已完成 Windows/Linux 验证并正式关闭。项目新增无框架依赖的 `app.domain.place_evidence`，以 `place-evidence-v1` 类型化契约判断供应商候选是否具备稳定 ID、具体名称、地址、合法坐标、关键词匹配、避让、半径和去重证据；`accepted` 只表示通过确定性供应商证据政策，不承诺商户当前营业或现实可进入。`app.mcp_servers.nearby_life_server` 将该领域函数发布为唯一的 `assess_place_candidates` 工具，工具只读、非破坏、幂等且不访问开放世界。Planner、AmapService、MCPClientAdapter、Tool Gateway、API、Prompt、Validator、前端和数据库均未接入或改变。

Windows/Linux 均通过地点证据与自有 MCP 直接 unittest 14 项、P3 扩展回归 140 项、完整后端 unittest 303 项和 `app + tests` AST 83 个文件。Linux 真实 stdio 子进程发现唯一工具 `assess_place_candidates`，结构化调用得到 `is_error=False`、`accepted_count=1`，最终 `stdio_closed=True`。测试中的 Docket worker、ListToolsRequest/CallToolRequest 日志是 FastMCP 启动隔离 worker 和处理真实 MCP 协议请求的 INFO，不是失败；`offline` warning 是定向验证既有规则 fallback。

Linux fast/agent 各 10 次 smoke 全部成功，无 degraded、error、LLM/tool error 或 observed retry；acceptance 为 0.50/0.40，P50 为 27016.541/62414.522 ms，P95 为 34122.093/95202.148 ms，Nodes 40/50、LLM Calls 19/20。fast/agent expected status 均为 0.8，hard constraints 与 grounding 均为 1.0，timeline 为 0.9/1.0，Validator 均为 0.1；agent budget 为 0.9，其余 budget 为 1.0。fast 有 2 个 expected_status 和 3 个 Validator failure；agent 有 2 个 expected_status、1 个 budget_limit 和 3 个 Validator failure。replay misses、run_id mismatches 为空，20 个 run_id 全部唯一。固定回放没有接入新 Server，所以 Tool Sessions=0 和既有 acceptance/Validator 波动符合预期；下一批必须先设计地点真实性 Skill，再决定本地 Server Client、Gateway policy 与 Grounding 的兼容接线。

### P3.0 Batch 4 Completion Handoff

P3.0 第四批已完成 Windows 实现、Linux/Qwen3.7-Max smoke 和真实高德 MCP 生命周期验证并正式关闭。项目不再通过 HelloAgents 0.2.9 的 `MCPTool` 私有字段管理高德进程，而是新增项目自有 `MCPClientAdapter`，只使用 FastMCP 公开 `Client`、`UvxStdioTransport`、`list_tools`、`call_tool_mcp(timeout=...)` 和 `close` 接口。Adapter 在专用事件循环线程中复用一个 keep-alive session，同时提供同步/异步门面、调用方取消传播、幂等关闭和稳定 `TOOL_*` 错误；`AmapService` 继续向现有 Agent 暴露名为 `amap` 的兼容 Tool，并让搜索、天气、地理编码、详情和步行路线通过 Tool Gateway 执行。API/Planner/前端公开契约和 fast 不启动 MCP 的边界没有改变。

依赖固定为 `hello-agents==0.2.9`、`fastmcp==2.14.7`、`mcp==1.28.1`、`uv==0.11.31` 和 `amap-mcp-server==0.1.11`。timeout 按真实生命周期分层：冷启动/initialize 为 90 秒，工具发现仍为 20 秒，供应商调用继续使用各 operation 的 30/45 秒原生 MCP timeout，跨线程 bridge 只提供有限 grace。Linux 首次暴露了两个有价值的兼容问题：Python 3.10 的 `asyncio.TimeoutError` 分类，以及 FastMCP session 的默认 read timeout 同时约束 initialize；后续修正既没有把普通工具调用放宽到 90 秒，也没有用返回后子进程继续运行的伪 timeout。实现与修正提交为 `1ceb869`、`53bd50f`、`ef4d71a`、`614b558`。

Windows 与 Linux 均通过 MCP/Gateway/Amap/API 60 项、扩展回归 126 项、完整后端 unittest 289 项和 `app + tests` AST 77 个文件；Windows `git diff --check` 通过。Linux fast/agent 各 10 次 smoke 全部成功，acceptance 均为 0.50，P50 为 29536.688/66835.427 ms，P95 为 47369.745/87595.823 ms；Nodes 40/50、LLM Calls 19/20，无 degraded、error、LLM/tool error 或 observed retry。expected status 均为 0.8，hard constraints、budget、grounding 均为 1.0，timeline 为 0.9/1.0，Validator 均为 0.2；两种模式各有 2 个 expected_status 和 3 个 Validator failure。replay misses 与 run_id mismatches 为空，20 个 run_id 全部唯一。

真实 Linux 生命周期进一步验证固定 server package、16 个已发现工具、五个必需工具无缺失、真实天气调用返回非空以及关闭后 `client_closed=True`。`uvx` 报告 `Installed 25 packages in 51ms` 表示从本地缓存装配隔离环境，不是重复联网下载；独立验证脚本主动关闭进程，所以每次脚本会重新启动 uvx，而生产后端在同一进程内复用 singleton/keep-alive session。本批没有建立自有 MCP Server、Skills、自动 retry、退避、缓存、熔断、工具调用预算或 Validator-Repair，也没有修改规划算法、前端、数据库和真实执行。下一步进入 P3.1 前应先完成自有附近生活 MCP Server 最小边界的知识讲解、六问和工程方案确认，再以契约测试保护工具 Schema 与失败边界。

### P3.0 Batch 3 Completion Handoff

P3.0 第三批已完成 Windows 实现和 Linux/Qwen3.7-Max smoke 验证并正式关闭。`ToolGateway` 新增与同步契约一致的 `execute_async`：仍由 Adapter 接收并应用原生 timeout，只执行一次 attempt，把已知 `ToolOperationError` 和未知普通异常归一为类型化 `ToolResult`；`asyncio.CancelledError` 不会被转换成普通工具失败，而是继续向上传播。`AmapService.get_photos_by_name` 成为首个异步接入点，继续公开返回 `List[str]`/空列表，保留名称清洗、城市约束、图片字典/列表兼容和最多五张图片，同时使用 httpx 原生 10 秒 timeout。

图片 REST 现在以 `tool.amap.rest.get_poi_photos` 记录安全 Tool span。缺 Key、timeout、网络/HTTP、供应商拒绝和无效 JSON/Schema 分别进入既有稳定错误；`status=1` 且 `pois=[]` 仍是成功空结果。Trace 与日志不记录名称、城市、params、Key 或供应商原始错误。本批没有使用外层线程等待伪造异步 timeout，也没有改动 API/前端公开响应。Windows 通过 Gateway/Amap 直接 35 项、工具与 Planner 扩展 101 项、完整后端 unittest 264 项、`app + tests` AST 74 个文件和 `git diff --check`，未访问真实外部服务。实现提交为 `73a0de3 feat(smart-horse): add async tool gateway coverage`。

Linux 同样通过 35/101/264/74。20 次 smoke 的 fast/agent success 均为 1.0、acceptance 为 0.50/0.60，P50 为 35505.947/72569.128 ms，P95 为 42491.708/84452.708 ms；Nodes 为 40/50、LLM Calls 为 19/20，无 degraded、error、LLM error、tool error 或 observed retry。expected status 均为 0.8，hard constraints、budget、grounding 均为 1.0，timeline 为 0.9/1.0，Validator 为 0.1/0.2；fast 有 2 个 expected_status 和 3 个 Validator failure，agent 有 2 个 expected_status 和 2 个 Validator failure。replay misses 与 run_id mismatches 均为空，20 个 run_id 全部唯一。固定回放绕过真实图片 REST，因此 Tool Sessions 为 0 符合预期，不能用该值替代异步 Adapter 定向测试。

本批只扩展 async REST 执行模型，没有接入 MCP 搜索/天气/路线/地理编码/详情或本地函数，也没有实现 retry、退避、缓存、熔断、工具调用预算、Validator-Repair、规划算法、前端、数据库或真实执行。P3 的自有 MCP Server、地点真实性/附近行程/行程修改/变化重规划/安全执行 Skills 及其契约测试仍在正式路线中。下一批先解决 HelloAgents 0.2.9 MCP 包装不公开 per-call timeout、关闭接口且项目依赖私有属性的问题，不能使用返回后后台仍运行的线程伪 timeout。

### P3.0 Batch 2 Completion Handoff

P3.0 第二批已完成 Windows 实现和 Linux/Qwen3.7-Max smoke 验证并正式关闭。`AmapService.get_weather_rest` 与 `reverse_geocode` 已接入第一批建立的同步 Tool Gateway；天气保留 httpx 原生 3 秒 timeout 和 `List[WeatherInfo]`/空列表契约，逆地理保留原生 8 秒 timeout 和地址字典/空字典契约。高德适配器新增私有 REST JSON 公共步骤，统一 Key、timeout、网络/HTTP、JSON 和 `status` 失败映射；POI REST 也改为复用该步骤，但 POI、天气和逆地理仍各自解析自己的供应商 Schema。

空城市在天气调用前继续直接返回空列表，不为未发生的供应商调用制造 Tool span。真实调用只尝试一次；`retryable` 仍只是错误属性，不代表自动重试。Tool component 分别为 `tool.amap.rest.search_poi`、`tool.amap.rest.get_weather` 和 `tool.amap.rest.reverse_geocode`，metadata 不记录城市、坐标、params、API Key 或供应商原始错误。Windows 通过 Gateway/Amap 直接 24 项、工具与 Planner 扩展 90 项、完整后端 unittest 253 项、`app + tests` AST 74 个文件和 `git diff --check`，未访问真实外部服务。实现提交为 `e4abdce feat(smart-horse): extend tool gateway rest coverage`。

Linux 同样通过 24/90/253/74。20 次 smoke 的 fast/agent success 均为 1.0、acceptance 为 0.50/0.60，P50 为 30864.928/73527.349 ms，P95 为 39647.261/84406.644 ms；Nodes 为 40/50、LLM Calls 为 19/20，无 degraded、error、LLM error、tool error 或 observed retry。expected status 均为 0.8，hard constraints、budget、grounding 均为 1.0，timeline 为 0.9/1.0，Validator 为 0.2/0.3；fast 有 2 个 expected_status 和 3 个 Validator failure，agent 有 2 个 expected_status 和 2 个 Validator failure。replay misses 与 run_id mismatches 均为空，20 个 run_id 全部唯一。固定回放绕过真实上下文采集，因此 Tool Sessions 为 0 仍符合预期。

本批没有改变 Gateway 类型契约，没有接入异步图片 REST、MCP 路线/搜索/天气/地理编码/详情或本地函数，也没有实现 retry、退避、缓存、熔断、调用预算、Validator-Repair、Prompt/算法质量优化、前端、数据库或真实执行。下一批先比较 async REST Gateway 与 MCP 边界所需的执行/取消模型，再选择一个可独立验收的范围，不能把同步、异步和子进程控制混为同一种 timeout。

### P3.0 Batch 1 Completion Handoff

P3.0 第一批已完成 Windows 实现和 Linux/Qwen3.7-Max smoke 验证并正式关闭。新增轻量、类型化且请求无状态的 `tool_gateway.py`，以 `ToolCall`、`ToolPolicy`、`ToolResult` 和 `ToolOperationError` 统一描述 provider/transport/operation、单次 timeout、稳定错误码、是否可重试、尝试次数和耗时；Gateway 只编排一次调用，不在本批自动重试。`AmapService.search_poi_rest` 是首个接入点，对外继续保持 `List[POIInfo]`/空列表契约，内部把配置缺失、timeout、网络/HTTP 不可用、供应商拒绝和响应结构错误归一为稳定工具错误。

Trace 现在允许异常携带的稳定 `error_code` 成为 span 顶层错误码，同时保持普通异常继续使用类型名。Gateway Trace 只记录 provider、transport、operation、timeout、attempt 和 retry 统计，不记录关键词、请求参数、API Key 或供应商原始错误；传给适配器的是原生 HTTP timeout，不使用线程包装伪造硬超时。Windows 通过 Gateway/Amap 直接 13 项、工具与 Planner 扩展 79 项、完整后端 unittest 242 项、`app + tests` AST 74 个文件和 `git diff --check`，未调用真实 Qwen、高德、MCP、Neo4j 或执行服务。代码提交为 `e56f953 feat(smart-horse): add tool gateway baseline`。

Linux 同样通过 13/79/242/74。20 次 smoke 的 fast/agent success 均为 1.0、acceptance 均为 0.40，P50 为 32077.087/73634.752 ms，P95 为 39231.779/90205.431 ms；Nodes 为 40/50、LLM Calls 为 19/20，无 degraded、error、LLM error、tool error 或 observed retry。expected status 均为 0.8，hard constraints、budget、grounding 均为 1.0，timeline 为 0.9/1.0，Validator 均为 0.0；两种模式各有 2 个 expected_status 和 4 个 Validator failure。replay misses 与 run_id mismatches 均为空，20 个 run_id 全部唯一。固定回放没有真实进入高德边界，因此 Tool Sessions 为 0 是预期结果；Acceptance/Validator 仍是既有模型与 validate-only 波动，不能归因于 Gateway。

本批只接入高德 REST POI 搜索，没有接入天气、逆地理、路线、照片、MCP 或本地函数；没有实现自动 retry、退避、缓存、熔断、调用预算、跨请求状态或 Validator-Repair，也没有修改 Planner 算法、Prompt、API/SSE、前端、数据库和 Mock 执行。下一批必须先审计剩余工具边界，再选择一个内聚范围扩展 Gateway，不能把所有策略一次堆入基线。

### P2.4 Batch 2 Completion Handoff

P2.4 第二批已完成 Windows 实现和 Linux/Qwen3.7-Max smoke 验证并正式关闭。生产入口现在默认启用请求级协作式总体 deadline：fast 为 120 秒，agent 为 240 秒；可通过 `PLANNER_RUN_DEADLINE_ENABLED` 总开关关闭，并通过两个模式变量分别调整。非流式 API、SSE 与 EvaluationRunner 使用同一配置解析和 `RunControlPolicy`，避免线上入口与评测入口采用不同运行边界。

`PlannerHarness` 在 Planner 返回后执行最终 control gate。即使一次不可强停的同步 LLM/工具调用在 deadline 后才返回正常字典，只要最终 checkpoint 已观察到取消或超时，State 仍以内部 `RUN_CANCELLED` 或 `RUN_DEADLINE_EXCEEDED` 进入 degraded，不能登记为 success；绑定 Trace 时只发出一次 `run_control_stopped`。主 Planner 单独处理预期的 `RunControlInterrupted`，生成稳定 fallback 而不打印通用异常 traceback。API 与 SSE 对外继续只暴露既有 `PLAN_DEGRADED`，不泄露内部原因或迟到方案。

Windows 通过第二批直接定向 38 项、Planner 扩展回归 176 项、完整后端 unittest 229 项、`app + tests` AST 71 个文件和 `git diff --check`。Linux 同样通过 38/176/229/71，配置输出符合 enabled、fast 120 秒、agent 240 秒的预期。Linux smoke 的 fast/agent 各 10 次，success 均为 1.0、acceptance 为 0.40/0.50，P50 为 30322.474/69321.171 ms，P95 为 39296.662/84734.556 ms；Nodes 为 40/50、LLM Calls 为 19/20，无 LLM/tool error 或 observed retry。replay misses 与 run_id mismatches 均为空，20 个 run_id 全部唯一。

本批只建立总体运行边界与稳定终态语义，不实现线程硬杀、单次工具/SDK 强制 timeout、节点自动重试、熔断、工具调用预算、Tool Gateway 或 Validator-Repair。正常 smoke 的 P95 明显低于 120/240 秒，因此没有出现控制性 degraded；acceptance 与 Validator 变化仍属于既有模型波动，不能解释为 deadline 提升或降低了方案质量。

### P2.4 Batch 1 Completion Handoff

P2.4 第一批已完成 Windows 实现和 Linux/Qwen3.7-Max smoke 验证并正式关闭。新增请求级 `run_control.py`，以 frozen/slotted `RunControlPolicy`、`RunControlSnapshot` 和线程安全 `RunControl` 承载可选总体 deadline、协作式取消、首次停止原因胜出以及 `RUN_CANCELLED`/`RUN_DEADLINE_EXCEEDED` 稳定原因码；`AgentRunState` 为每个请求独占一个 Control，不把取消状态放入进程级 Planner 单例。

`PlannerNodeRuntime` 在 intent、context、generation、agent-only grounding 和 validation 五个节点进入前、产物完成写入前各执行一次 checkpoint。SSE 流生成器在提前关闭且后台 task 尚未完成时请求 `sse_stream_closed` 取消；它不会虚构 `asyncio.to_thread()` 能强杀已运行线程，而是在当前阻塞调用返回后的下一个 checkpoint 停止继续推进。默认策略不启用生产总体 deadline，因此正常 fast/agent 外部行为和调用次数保持不变。

新增 `test_run_control.py` 6 项直接测试，并补充 State、节点和 SSE 契约。Windows/Linux 均通过 Run Control 直接 6 项、Planner 定向 164 项、完整后端 unittest 221 项和 `app + tests` AST 71 个文件；Windows `git diff --check` 通过，未调用 Qwen、高德、MCP、Neo4j 或真实执行服务。

Linux smoke 的 fast/agent 各 10 次，success 均为 1.0、acceptance 为 0.50/0.60，P50 为 27289.522/66983.242 ms，P95 为 35516.184/77689.755 ms；Nodes 为 40/50、LLM Calls 为 19/20，无 LLM/tool error 或 observed retry。expected status 均为 0.8，hard constraints、budget、grounding 均为 1.0，timeline 为 0.9/1.0，Validator rate 为 0.1/0.2；fast 有 2 个 expected_status 和 3 个 Validator failure，agent 有 2 个 expected_status 和 2 个 Validator failure。王明阳确认 replay misses、run_id mismatches 均为空，20 个 run_id 全部唯一，项目 Git 状态无运行污染。

本批没有启用生产 deadline，没有实现节点自动重试、熔断、最大工具调用次数、Tool Gateway、Validator-Repair 或硬线程终止，也没有修改 Prompt、规划算法、前端、数据库和执行。延迟与 acceptance 仍主要受 LLM/Validator 波动影响，不能归因于控制层接线。

### P2.3 Batch 10 Completion Handoff

P2.3 第十批已完成 Windows 实现和 Linux/Qwen3.7-Max smoke 验证并正式关闭。新增无反向导入的 `planner_intent.py`，以 `PlannerIntentHost` Protocol、frozen/slotted `PlannerIntentServices` 和请求无状态 `PlannerIntentRuntime` 承载 fast 规则意图、轻量 LLM 意图合并、用户原话硬需求保护和解析失败默认意图。

`PlannerNodeRuntime` 继续决定 fast/agent 意图节点何时运行；`planner_prompts.py` 继续承载完整 intent query；主 Planner 继续持有 `intent_agent` 和 observed helper，只保留 `_apply_message_hard_requirements`、`_rule_based_intent`、`_fast_intent_with_llm`、`_default_intent` 四个兼容薄包装。迁移保持规则触发词、列表去重与行程顺序、LLM Prompt、Trace component/purpose、`fast_intent_source`、异常日志和默认字段。主 Planner 从 1335 行降至 1187 行，新意图模块为 421 行。

新增 `test_planner_intent.py` 19 项直接契约测试。Windows/Linux 均通过意图直接 19 项、Planner 定向 153 项、完整后端 unittest 210 项和 `app + tests` AST 69 个文件，Windows `git diff --check` 通过。Windows 使用 Fake Agent、固定解析结果和纯规则 helper，没有调用 Qwen、高德、MCP、Neo4j 或真实执行服务。

Linux smoke 的 fast/agent 各 10 次，success 均为 1.0、acceptance 为 0.50/0.60，P50 为 29235.256/67261.701 ms，P95 为 33875.217/93258.608 ms；Nodes 为 40/50、LLM Calls 为 19/20，无 LLM/tool error 或 observed retry。expected status 均为 0.8，Validator rate 为 0.1/0.2；fast 有 2 个 expected_status 和 3 个 Validator failure，agent 有 2 个 expected_status 和 2 个 Validator failure。Tool Sessions 为 0、usage coverage 为 0.0；王明阳确认其余约定输出均符合预期。

本批只改变意图领域代码归属，不修改节点顺序、完整 agent 意图 Prompt、State/Harness、context、generation、grounding、Validator、API/SSE、前端、数据库、执行或初始化生命周期，也没有修复 expected degraded、实现 Repair、Tool Gateway、超时、重试、取消或持久化。agent acceptance 相比第九批增加 0.1 只是少了一个 Validator failure，处于既有 LLM 波动范围，不能归因于物理拆分。

### P2.3 Batch 9 Completion Handoff

P2.3 第九批已完成 Windows 实现和 Linux/Qwen3.7-Max smoke 验证并正式关闭。新增无反向导入的 `planner_context.py`，以 `PlannerContextHost` Protocol、frozen/slotted `PlannerContextServices` 和请求无状态 `PlannerContextRuntime` 承载坐标反查、天气、Mock 餐厅可用性、fast/agent 上下文采集、进程共享搜索缓存、无效 Agent 结果识别、REST fallback 以及场所/餐厅搜索。

主 Planner 保留 11 个原私有方法作为薄兼容包装，每次动态创建 Runtime。`_ensure_tool_agents` 和三个懒初始化 Agent 仍由主 Planner 持有；`_search_cache` 与锁继续是进程级共享基础设施，由每个新 Runtime 引用而不是复制。迁移保持 fast 不启动 MCP、agent 四任务外层并发、场所/餐厅关键词内层并发、线程池大小、`as_completed` 完成顺序、Trace 包装、硬需求关键词优先、缓存阈值 80、REST/MCP 参数和中文 fallback 文本。主 Planner 从 1739 行降至 1335 行，新上下文模块为 947 行。

新增 `test_planner_context.py` 19 项直接契约测试。Windows/Linux 均通过上下文直接 19 项、Planner 定向 134 项、完整后端 unittest 191 项和 `app + tests` AST 67 个文件，Windows `git diff --check` 通过。Windows 测试使用 Fake 服务、Agent、缓存和固定结果，没有调用 Qwen、高德、MCP、Neo4j 或真实执行服务。

Linux smoke 的 fast/agent 各 10 次，success 均为 1.0、acceptance 均为 0.50，P50 为 30940.964/73236.258 ms，P95 为 40947.387/93687.275 ms；Nodes 为 40/50、LLM Calls 为 19/20，无 LLM/tool error 或 observed retry。expected status 均为 0.8、Validator rate 均为 0.2；两种模式各有 2 个 expected_status 和 3 个 Validator failure。王明阳确认 replay misses、run_id mismatches、20 个唯一 run_id 和项目 Git 状态等其余检查均符合预期。

本批没有修改意图解析、初始化生命周期、observed helper、fast/agent 触发条件、State/Harness、Prompt、方案生成、grounding、Validator、API/SSE、前端、数据库或执行，也没有修复 expected degraded、实现 Tool Gateway、超时、重试、熔断或取消。总耗时几乎全部来自 LLM，acceptance、Validator 和延迟处于既有波动范围，不能归因于上下文模块拆分。

### P2.3 Batch 8 Completion Handoff

P2.3 第八批已完成 Windows 实现和 Linux/Qwen3.7-Max smoke 验证并正式关闭。新增无反向导入的 `planner_response.py`，以 frozen/slotted `PlannerResponseServices` 和请求无状态 `PlannerResponseRuntime` 承载规划 Agent 响应解析、缺失字段补全以及通用 planning fallback 构造。Runtime 只保存 Services，不保存 response、request、plan、parsed_intent 或 State。

主 Planner 保留 `_parse_plan_response` 和 `_create_fallback_plan` 两个原私有签名作为薄兼容包装，每次动态创建 Runtime，并捕获当前 JSON 解析器、坐标偏移函数、时钟和 UUID 工厂。迁移严格保留字段默认值、已有字段不覆盖、`setdefault` 默认表达式的既有求值时机、五个坐标偏移调用、fallback 时间线/预算/动作/中文文案，以及 `planner_json_parse_failed` 与 `planner_failed_or_json_parse_failed` 原因边界。主 Planner 从 1864 行降至 1739 行，新响应模块为 246 行。

新增 `test_planner_response.py` 10 项直接契约测试。Windows 已通过响应直接 10 项、Planner 定向 115 项、完整后端 unittest 172 项、`app + tests` AST 65 个文件和 `git diff --check`；没有调用 Qwen、高德、MCP、Neo4j 或真实执行服务。Linux 通过响应直接 10 项；首版定向命令 114 项和补充 `test_plan_outcome` 2 项均通过，等价覆盖正式 115 项定向集合并额外覆盖 1 项 `test_eval_runner`；完整后端 172 项和 AST 65 个文件符合预期。

Linux smoke 的 fast/agent 各 10 次，success 均为 1.0、acceptance 均为 0.50，P50 为 31325.487/71751.98 ms，P95 为 36415.359/89558.526 ms；Nodes 为 40/50、LLM Calls 为 19/20，无 LLM/tool error 或 observed retry。expected status 均为 0.8、Validator rate 均为 0.1；两种模式各有 2 个 expected_status 和 3 个 Validator failure。王明阳确认 replay misses、run_id mismatches、20 个唯一 run_id 和项目 Git 状态等其余检查均符合预期。

本批没有修改 `_default_intent`、intent/context/search、Prompt、fast/agent 算法、grounding、Validator、API/SSE、State/Harness、前端、数据库或 Mock 执行，也没有修复 expected degraded case。总耗时几乎全部来自 LLM，acceptance 与 Validator 位于既有波动范围，不能归因于响应模块拆分。

### P2.3 Batch 7 Completion Handoff

P2.3 第七批已完成 Windows 实现和 Linux/Qwen3.7-Max smoke 验证并正式关闭。新增无反向导入的 `planner_execution.py`，以 `MockExecutionService` Protocol、frozen/slotted `PlannerExecutionServices` 和请求无状态 `PlannerExecutionRuntime` 承载用户确认后的 Mock 动作分发、状态时间线、统一结果和执行失败备选。API 侧 `execution_policy.py` 继续单独负责 action_id、optional 和空列表安全选择，没有与执行机制混合。

主 Planner 保留 `execute_actions` 和四个原私有 fallback 方法作为薄兼容包装，每次执行动态创建 Runtime 并捕获当前 MockService 工厂和时钟。迁移保持四类动作参数、plan 顺序筛选、空动作语义、成功/失败/异常结果、中文文案和 fallback 结构；没有把执行写入 `AgentRunState`，也没有升级为真实预订、认证、幂等、确认快照或审计。`activity_planner_agent.py` 从 2106 行降至 1864 行，新执行模块为 455 行。

新增 `test_planner_execution.py` 12 项直接契约测试。Windows/Linux 均通过执行直接 12 项、Planner 定向 105 项、完整后端 unittest 162 项和 AST 63 个文件，Windows `git diff --check` 通过。Linux smoke 的 fast/agent 各 10 次，success 均为 1.0、acceptance 均为 0.50，P50 为 30565.727/69470.154 ms，P95 为 43457.016/89681.455 ms；Nodes 为 40/50、LLM Calls 为 19/20，无 LLM/tool error 或 observed retry。

Linux expected status 均为 0.8、Validator rate 均为 0.1；两个预期 degraded case 仍返回 success，fast 有 3 个 Validator failure，agent 有 1 个 budget_limit 和 3 个 Validator failure。replay misses 与 run_id mismatches 均为空，20 个 run_id 全部唯一，项目 Git 状态无输出。总耗时几乎全部来自 LLM，本批执行代码不在 smoke 规划链上，不能把 acceptance 或延迟变化归因于执行模块化。

### P2.3 Batch 6 Completion Handoff

P2.3 第六批已完成 Windows 实现和 Linux/Qwen3.7-Max smoke 验证并正式关闭。新增无反向导入的 `planner_prompts.py`，集中承载意图、场所、餐厅、天气和规划五组 system prompt，以及 `build_intent_query`、`build_planner_query` 两个纯动态 query builder。Prompt 模块不调用 LLM、工具或外部服务，也不保存请求状态。

主 Planner 继续显式导入五组常量，并保留 `_build_intent_query`、`_build_planner_query` 原私有签名作为薄兼容包装；`PlannerNodeRuntime`、SimpleAgent 初始化和既有 patch 路径无需改变。迁移前后五组 system prompt 与两组代表性 query 的长度和 SHA-256 一致，未修改任何 Prompt 措辞、JSON Schema、工具协议或分支规则。`activity_planner_agent.py` 从 2520 行降至 2106 行，新 Prompt 模块为 546 行。

新增 `test_planner_prompts.py` 12 项直接契约测试。Windows/Linux 均通过 Planner 定向 93 项、完整后端 unittest 150 项和 AST 61 个文件，Windows `git diff --check` 通过。Linux smoke 的 fast/agent 各 10 次，success 均为 1.0、acceptance 为 0.40/0.50，P50 为 30227.15/71826.744 ms，P95 为 43659.344/112622.49 ms；Nodes 为 40/50、LLM Calls 为 19/20，无 LLM/tool error 或 observed retry。

Linux expected status 均为 0.8、Validator rate 为 0.0/0.1；两个预期 degraded case 仍返回 success，fast/agent 分别有 4/3 个 Validator acceptance failure。replay misses 与 run_id mismatches 均为空，20 个 run_id 全部唯一，项目 Git 状态无输出。总耗时几乎全部来自 LLM，acceptance 处于既有波动区间，本批不声称质量或性能提升。

### P2.3 Batch 5 Completion Handoff

P2.3 第五批已完成 Windows 实现和 Linux/Qwen3.7-Max smoke 验证并正式关闭。新增无反向导入的 `planner_grounding.py`，以 frozen/slotted `PlannerGroundingServices` 和请求无状态 `PlannerGroundingRuntime` 承载 agent 方案的真实 POI 锁定、单节点搜索、关键词构造和候选排序；高德服务通过工厂注入，Runtime 不保存 request、plan、State 或 progress。

新增无反向导入的 `planner_quality.py`，承载共享异常策略、硬需求标注、硬行程后的弱节点裁剪、推荐理由补强和 validate-only 规则。主 Planner 保留原私有方法签名作为兼容包装，节点顺序、fast/agent 分支、Trace、State、API/SSE、Prompt、质量规则和降级语义均未改变。`activity_planner_agent.py` 从 3052 行降至 2520 行；新模块分别为 448 行和 874 行。

新增 `test_planner_grounding.py` 10 项和 `test_planner_quality.py` 11 项直接测试。Windows/Linux 均通过 Planner 定向 81 项、完整后端 unittest 138 项和 AST 59 个文件，Windows `git diff --check` 通过。Linux smoke 的 fast/agent 各 10 次，success 均为 1.0、acceptance 均为 0.50，P50 为 41291.895/85250.383 ms，P95 为 54896.966/92111.228 ms；Nodes 为 40/50、LLM Calls 为 19/20，无 LLM/tool error 或 observed retry。

Linux expected status 均为 0.8、Validator rate 为 0.1/0.2；两个预期 degraded case 仍返回 success，fast/agent 各有 3 个 Validator acceptance failure。replay misses 与 run_id mismatches 均为空，20 个 run_id 全部唯一，项目 Git 状态无输出。总耗时几乎全部来自 LLM，acceptance 处于既有波动区间，本批不声称质量或性能提升。

### P2.3 Batch 4 Completion Handoff

P2.3 第四批已完成 Windows 实现和 Linux/Qwen3.7-Max smoke 验证并正式关闭。新增无反向导入的 `fast_planner.py`，以 `FastPlannerHost` Protocol、frozen/slotted `FastPlannerServices` 和请求无状态 `FastPlannerRuntime` 承载 fast 模式的真实 POI 候选选择、LLM 失败规则回退、硬行程顺序校正、候选不足结果及确定性时间线/预算/标签构造。`PlannerNodeRuntime` 仍负责工作流节点，Fast Runtime 只负责 generation 节点内部的领域算法。

主 Planner 保留原 fast 私有方法签名作为兼容包装，每次调用动态创建 Runtime；共享的异常策略和时间线硬需求标注继续由 Host 提供，没有移动到 fast 专属模块。`activity_planner_agent.py` 从 3468 行降至 3052 行。新增 `test_fast_planner.py` 的 12 项直接测试；Windows/Linux 均通过定向 60 项、完整后端 unittest 117 项和 AST 55 个文件，Windows `git diff --check` 通过。

Linux smoke 的 fast/agent 各 10 次，success 均为 1.0、acceptance 均为 0.60，P50 为 32849.448/77003.61 ms，P95 为 57279.556/101794.219 ms；Nodes 为 40/50、LLM Calls 为 19/20，无 LLM/tool error 或 observed retry。expected status 均为 0.8、Validator rate 均为 0.2；replay misses 与 run_id mismatches 均为空，20 个 run_id 全部唯一，项目 Git 状态无输出。耗时几乎全部来自 LLM，acceptance 变化来自模型/Validator 波动，本批不声称质量或性能提升。

### P2.3 Batch 3 Completion Handoff

P2.3 第三批辅助能力拆分已完成 Windows 实现和 Linux/Qwen3.7-Max smoke 验证并正式关闭。新增 `planner_parsing.py`，承载输入清洗、截断 JSON 修复和自然语言时间解析；新增 `planner_poi_rules.py`，承载坐标/候选规范化、地点过滤、硬需求匹配、真实 POI 标签和有序行程规则。主 Planner 通过显式兼容导入保留原辅助名称，`PlannerNodeServices` 继续动态捕获迁移后的函数；两个新模块均不反向导入主 Planner。

`activity_planner_agent.py` 从 4049 行降至 3468 行；解析模块 387 行、POI 规则模块 419 行，并新增 17 项直接规则测试。Windows/Linux 均通过定向 47 项、完整后端 unittest 105 项和 53 个 Python 文件 AST。Linux smoke 的 fast/agent 各 10 次，success 均为 1.0、acceptance 均为 0.50，P50 为 29822.996/66084.224 ms，P95 为 41739.271/89446.879 ms；Nodes 为 40/50、LLM Calls 为 19/20，无 LLM/tool error 或 observed retry。replay misses 与 run_id mismatches 均为空，20 个 run_id 全部唯一，项目 Git 状态无输出。expected status 均为 0.8，Validator rate 均为 0.1；本批不声称质量或性能提升。

### P2.3 Batch 2 Completion Handoff

P2.3 第二批物理拆分已完成 Windows 实现和 Linux/Qwen3.7-Max smoke 验证并正式关闭。输入准备、意图解析和上下文收集三个前半段节点的真实实现已迁入现有 `PlannerNodeRuntime`；主 Planner 继续保留原私有方法签名作为薄兼容包装。新增 frozen/slotted `PlannerNodeServices`，在每次 Runtime 创建时捕获输入清洗、时间/JSON 解析、observed、场景和记忆服务依赖；Runtime 只保存 Host 与 Services，不保存 request、plan、State 或 progress，也没有反向导入主 Planner。

`activity_planner_agent.py` 从 4250 行降至 4049 行，`planner_nodes.py` 从 342 行增至 665 行。Windows 与 Linux 均通过定向 30 项、完整后端 unittest 88 项和 50 个 Python 文件 AST。Linux smoke 的 fast/agent 各 10 次，success 均为 1.0、acceptance 均为 0.50，P50 为 33162.072/83711.771 ms，P95 为 51993.681/91454.436 ms；Nodes 为 40/50、LLM Calls 为 19/20，无 LLM/tool error 或 observed retry。replay misses 与 run_id mismatches 均为空，20 个 run_id 全部唯一，项目 Git 状态无输出。expected status 均为 0.8，Validator rate 均为 0.2；本批不声称质量或性能提升。

### P2.3 Batch 1 Completion Handoff

P2.3 第一批物理拆分已完成 Windows 实现和 Linux/Qwen3.7-Max smoke 验证并正式关闭。新增 `planner_nodes.py`，其中 `PlannerNodeHost` Protocol 显式列出节点依赖，`PlannerNodeRuntime` 承载 generation、agent-only grounding 和 validate-only 实现。新模块不导入 `activity_planner_agent.py`，Runtime 只保存 Host 和 observed 函数依赖，不保存 request、plan、State 或 progress。主 Planner 保留原私有方法签名作为薄兼容包装，每次调用构建无请求状态的 Runtime。

`activity_planner_agent.py` 从 4428 行降至 4250 行，新增节点模块 342 行；总代码不会因物理拆分自动减少，实际迁出的是三个节点的完整实现。Windows 与 Linux 均通过定向 28 项、完整后端 unittest 86 项和 50 个 Python 文件 AST。Linux smoke 的 fast/agent 各 10 次，success 均为 1.0、acceptance 为 0.40/0.50，P50 为 32015.909/73383.217 ms，P95 为 34782.549/90337.036 ms；Nodes 为 40/50、LLM Calls 为 19/20，无 LLM/tool error 或 observed retry。replay misses 与 run_id mismatches 均为空，20 个 run_id 全部唯一，项目 Git 状态无输出。

### P2.2 Completion Handoff

P2.2 已完成 Windows 实现和 Linux/Qwen3.7-Max smoke 验证并正式关闭。`AgentRunState` 新增 `PlanGenerationArtifacts`、`GroundingArtifacts` 和 `ValidationArtifacts`，并为 `plan_generation`、agent-only `poi_grounding`、`validation` 建立模式相关依赖。Planner 后半段已整理为三个逻辑方法；fast 保持“确定性生成时已用真实候选”路径，不虚构独立 grounding，agent 保持 LLM 生成后真实 POI 锁定。阶段方案写入 State 时深拷贝，避免 grounding 的原地修改污染生成快照。

Windows 定向测试 26 项、完整后端 unittest 84 项和 49 个 Python 文件 AST 通过，`git diff --check` 通过；Linux 同样通过 26/84/49。Linux smoke 的 fast/agent 各 10 次，success 均为 1.0、acceptance 为 0.50/0.40，P50 为 28930.551/67013.337 ms，P95 为 34995.718/98821.761 ms；节点数为 40/50、LLM 调用为 19/20，均无 LLM/tool error 或 observed retry。replay misses 与 run_id mismatches 均为空，20 个 run_id 全部唯一，项目 Git 状态无输出。Acceptance 一升一降来自 Validator/LLM 波动，本阶段不声称质量或性能提升。

### P2.1 Completion Handoff

P2.1 已完成 Windows 实现和 Linux/Qwen3.7-Max smoke 验证并正式关闭。`AgentRunState` 新增规范化输入、意图产物、上下文产物、当前节点与已完成节点顺序；`PlannerHarness` 将同一个请求级 State 显式传给 Planner。原 `plan_activity` 的上游命令式代码被整理为输入准备、`intent_resolution` 和 `context_collection` 三个逻辑边界，fast/agent 分支、进度、记忆读写顺序、外部响应和后续方案生成/grounding/Validator 均保持原路径。

Windows 定向测试 20 项、完整后端 unittest 79 项和 49 个 Python 文件 AST 通过；Linux 定向 21 项、完整 79 项和 AST 49 个文件通过。Linux smoke 的 fast/agent 各 10 次，success 均为 1.0、acceptance 为 0.40/0.50，P50 为 33489.845/69570.464 ms，P95 为 45146.415/139031.834 ms；节点数为 40/50、LLM 调用为 19/20，均无 LLM/tool error 或 observed retry。replay misses 与 run_id mismatches 均为空，20 个 run_id 全部唯一，最终项目 Git 状态无输出。acceptance 下降集中于 Validator 波动，agent 尾延迟来自 LLM P95；本阶段不声称质量或性能提升。

### P2.0 Completion Handoff

P2.0 已完成 Windows 实现、本地回归和 Linux/Qwen3.7-Max smoke 验证并正式关闭。新增请求级类型化 `AgentRunState`，显式记录同一 `run_id` 下的输入快照、请求/生效执行模式、`created → running → success/degraded/error` 生命周期、结果和稳定错误码；新增无请求共享状态的薄 `PlannerHarness`，原样委托既有 Planner、progress callback 和异常对象。非流式 API、SSE API 与 EvaluationRunner 已接入 Harness，并以 State 终态统一 success/degraded/error 分类。

本阶段没有修改 Planner 算法、fast/agent 对外响应、P1 Trace 节点计数、前端、数据库或外部工具；没有修复 8 个 expected degraded case，也没有实现 Validator-Repair、Tool Gateway 或 LangGraph。Windows 新增 State/Harness 9 项测试、关键兼容组合 15 项、完整后端 unittest 73 项和 48 个 Python 文件 AST 通过。Linux 定向 24 项、完整 73 项和 AST 48 个文件通过；20 次 smoke 的 fast/agent acceptance 为 0.50/0.60，P50 为 32073.821/69901.061 ms，P95 为 36464.897/84797.615 ms；节点数 40/50、LLM 调用 19/20，与 P1.2 口径一致。两种模式均无 LLM/tool error、replay miss、run_id 串线，20 个 run_id 全部唯一，最终 Git 状态无输出。

### P1.2 Completion Handoff

P1.2 细粒度可观测性已完成 Windows 实现与 Linux/Qwen3.7-Max smoke 验证，P1 正式关闭。实现为请求级 Trace 增加父子 span，覆盖意图、上下文收集、方案生成、真实 POI grounding、Validator、6 个直接 SimpleAgent.run 调用和 4 类项目边界工具会话；API、评测 Runner 与 Planner 共用同一个 run_id，Planner 手工线程池显式传播 Trace 上下文。

评测 JSON/Markdown 现在聚合节点、LLM、工具会话、错误、可观测重试、LLM P50/P95 和 usage coverage。只有 provider 返回完整 usage 时才汇总 token/cost，未知或部分可用保持 null。工具数量只代表本项目已埋点的边界会话，HelloAgents 内部隐藏的 MCP/LLM 调用仍不可见。本阶段未改变 Planner、降级、Validator、前端、数据库或执行行为。

Windows 证据：P1.2 定向测试 15 项、完整后端 unittest 64 项、后端 AST 47 个文件均通过。Linux 证据：15 项定向与 64 项完整测试通过；fast/agent smoke acceptance 为 0.50/0.60，P50 为 30623.799/72029.18 ms，P95 为 40553.391/80773.491 ms；两份报告均无 replay miss 和 run_id 串线，最终 Git 状态无输出。固定回放绕过真实工具线程池，因此 Tool Sessions 为 0；Qwen 响应未提供 usage，因此 coverage 为 0.0、token/cost 保持 null。

### P1.1b Completion Handoff

P1.1b 已完成 Windows 实现和 Linux/Qwen3.7-Max 真实基线验证。本阶段没有修改 Planner：baseline_v2 包含 50 cases、10-case smoke、8 fixtures 和 5 个地区；Runner 支持 smoke/full 串行运行、START/STEP/DONE 脱敏进度、ETA、失败原因和标签切片。Windows 29 项 evaluation 定向测试、56 项完整后端 unittest 通过；Linux 56 项完整后端 unittest 通过，smoke 20 次和 full fast/agent 各 50 次均完成，三份报告均无 replay miss，最终 git status --short -- apps/smart-horse 无输出。

Linux full 单次基线：fast success 1.0、acceptance 0.62、P50 27330.831 ms、P95 40761.159 ms；agent success 1.0、acceptance 0.74、P50 67969.056 ms、P95 84649.534 ms。两种模式都把 8 个预期 degraded case 返回为 success；agent 另有 5 个 Validator 验收失败，fast 共 19 个 case 未通过。该结果证明评测链可运行并暴露降级决策缺口，但固定回放不消除 LLM 波动，单次基线不能证明稳定提升或真实用户满意度。

### P1.1a Completion Handoff

P1.1a 指标契约已完成 Windows 和 Linux 验证。本阶段没有修改 Planner 行为：EvalExpected 新增受限活动类型和按 case 开启的时间线验收；每次结果输出稳定的 `acceptance_failures` 原因码；聚合与 Markdown 报告显示分项通过率和失败原因计数。

Windows 与 Linux 均为 19 项 evaluation 定向测试、46 项后端完整 unittest 和 baseline_v1 兼容检查通过。Linux fast 真实报告为 success 1.0、acceptance 0.75、P50 42730.57 ms、P95 56537.108 ms；唯一失败原因为 friends_barbecue 的 budget_limit，四个 case 均无 replay miss。Validator pass rate 为 0.25，但 baseline_v1 没有强制 Validator 通过。本轮没有重跑 agent，也不能声称质量提升。P1.1b 的 50-case 和多个 fixture 尚未实施。

### P1.0 Implementation Handoff

P1.0 已于 2026-07-26 完成 Windows 实现和 Linux 真实基线验证，新增版本化 Eval Schema、fixture 驱动且禁止网络回退的确定性本地 POI 搜索、隔离评测记忆、fast/agent 指标、离线 Runner、请求级 `run_id` 和脱敏结构化 Trace。

Windows 最终证据：后端 42 项 unittest、前端 5 个文件/38 项 Vitest、`vue-tsc + Vite` 构建（48 个模块）、baseline JSON 加载和 `git diff --check` 均通过。Linux 首批 4 个 case 的 fast 基线为 success 1.0、acceptance 0.75、P50 37523.501 ms、P95 45775.44 ms；agent 基线为 success 1.0、acceptance 1.0、P50 72968.716 ms、P95 93610.386 ms，4 个 case 均无 replay miss。

这只是 4-case 起始基线，不是计划中的 50-case 评测集，也不能据此声称质量提升。固定回放只消除地图/MCP 波动，不消除 LLM 波动；token/cost 不可用时仍为 `null`；Linux 最终 `git status` 尚未收到原始输出，不记录为已通过。

# SmartHorseKnowWay Agent 更新路线

> 文档状态：持续维护
> 创建日期：2026-07-22
> 当前阶段：P4 已正式关闭，进入项目包装、简历定制和面试表达
> 项目负责人：王明阳
> 本地项目目录：`D:\Code\project\apps\smart-horse`
> Git 仓库根目录：`D:\Code\project`

## 1. 文档目的

本文档是 SmartHorseKnowWay 项目的长期技术路线、进度看板和 Agent 交接入口，用于解决模型上下文压缩、开发会话切换和协作后信息丢失的问题。

任何后续参与本项目的 Agent 在修改代码前，都应：

1. 完整阅读项目根目录的 `AGENTS.md`。
2. 完整阅读本文档、`docs/项目现状与启动基线.md`、`docs/王明阳项目学习手册.md` 和与当前任务相关的 `README.md`。
3. 在 `D:\Code\project` 检查 Git 分支、工作区状态和最近提交。
4. 确认“当前阶段”“下一步任务”和“已知问题”，避免重复或越级开发。
5. 保留用户已有修改，不覆盖与当前任务无关的文件。
6. 完成任务后更新本文档中的进度、测试结果、技术决策和交接记录。

## 2. 开发、Git 与服务器协作方式

### 2.1 唯一开发源

- 从 2026-07-22 起，唯一开发目录为 `D:\Code\project\apps\smart-horse`。
- 原目录 `E:\Aprocess\TripProject\SmartHorseKnowWay_agent` 仅作为历史来源，不再作为后续开发目录。
- `smart-horse` 是上层仓库中的普通项目目录，内部没有嵌套 `.git`。
- 编写本文档前已核对原项目的 58 个 Git 跟踪文件：新目录无缺失、无内容差异。

### 2.2 Git 工作流

- Git 根目录：`D:\Code\project`
- 当前分支：`master`
- 远程仓库：`ssh://root@10.129.20.61:1010/root/project`
- 本地由 Codex 在明确授权后执行修改、测试、`git add` 和 `git commit`。
- `git push` 由王明阳亲自执行。
- 服务器测试结果由王明阳反馈，再进入下一轮迭代。
- 每次提交只包含当前任务相关文件；不得顺手提交环境文件、密钥或无关改动。
- 截至本文档创建时，仓库根目录有未跟踪的 `.claude/`，它不属于本次文档提交，未经明确确认不得暂存。

### 2.3 部署现状

- 项目已经在 Linux 服务器成功运行过，说明 Windows 到 Linux 的基础迁移链路可用。
- 服务器项目目录为 `/root/project/apps/smart-horse`。
- 宿主机外部访问地址使用 `10.129.20.61:1013`，映射到容器内前端 `3306` 端口。
- 前端和后端位于同一个容器；前端实际命令为 `npm run dev -- --host 0.0.0.0 --port 3306`。
- 后端实际绑定容器内 `127.0.0.1:8000`，活跃页面通过相对 `/api` 和 Vite 的 `localhost:8000` 代理访问。
- 王明阳已确认服务器前后端 `.env` 变量名齐全；变量值不读取、不写入文档或 Git。
- 上述运行事实仍依赖手工命令和容器外部映射，尚未形成可由仓库复现的生产部署配置。

## 3. 项目定位与现实意义

SmartHorseKnowWay 的目标不是做一个只能聊天或生成通用文案的演示，而是解决“用户在有限时间、预算和距离范围内，怎样安排真实可执行的附近生活活动”这一问题。

目标产品定义：

> 一个面向附近生活场景，能够理解用户约束、检索真实地点、生成可执行行程，并支持校验、修正、记忆和安全执行的智能规划 Agent。

项目对真实用户的价值包括：

- 减少在地图、点评、天气和日历等应用之间反复搜索与比较的时间。
- 将模糊需求转成时间、预算、距离、偏好和同行人员等明确约束。
- 在地点关闭、天气变化、预算变化或用户临时修改时快速重新规划。
- 让推荐结果有真实地点依据、路线依据和约束满足说明，而不只是语言模型生成的“看起来合理”的答案。

## 4. 当前能力与主要问题

### 4.1 当前能力基线

根据已有代码和部署结果，项目目前具备以下基础：

- FastAPI/Uvicorn 后端与前端页面。
- 基于 HelloAgents 相关库构建的 Agent 能力。
- 快速规划路径和较完整的 Agent 规划路径。
- 高德地图 MCP/REST 工具接入，可用于真实 POI 检索和地点信息补充。
- 用户偏好、历史信息等记忆能力雏形。
- 对规划结果进行规则校验和模拟执行；校验目前只报告问题，不会自动修复。
- Windows 本地 Git 开发、推送到 Linux 服务器并运行验证的链路。

以上内容已经过 P0.1 静态代码审计和既有服务器运行结果校准；D 盘本地运行、并发和外部依赖行为仍需后续运行验证，不能仅凭文档宣称已经完成。

### 4.2 主要问题

- Agent 流程缺少统一、清晰、可持久化的状态模型。
- 部分核心逻辑集中，节点边界、异常边界和维护责任不够清晰。
- 缺少系统化离线评测集，修改前后难以量化比较。
- 工具调用的超时、重试、降级、缓存和统一返回结构仍需加强。
- 项目尚未建立正式的 Agent Skills 体系。
- MCP 应用以调用外部能力为主，尚未形成体现项目领域能力的自有 MCP Server。
- 规划算法的硬约束、软偏好、排序、时间窗和路线优化需要显式建模。
- 记忆的用户隔离、来源、置信度、过期和冲突处理需要验证。
- 部分执行动作仍是模拟执行，不能对外描述为真实预订或交易。
- 缺少完整的运行轨迹、成本、延迟和错误原因观测。
- 身份认证、隐私脱敏、接口限流和执行幂等性仍需工程化。

## 5. 最终技术定位与竞争力

项目升级采取“Agent 工程为主线，受约束规划算法为差异化”的方向，而不是为了简历关键词机械地更换框架。

最终竞争力应体现在：

1. **真实信息落地**：规划中的地点可以追溯到真实工具结果，减少幻觉。
2. **真实约束求解**：预算、时间窗、距离、营业时间、天气和个人偏好被显式处理。
3. **可度量**：有评测数据集、基线、消融实验和修改前后指标。
4. **可恢复**：工具失败、数据不足或约束冲突时能降级、解释并进行有界修正。
5. **可扩展**：通过 Skills 和 MCP 扩展领域能力，而不是不断向单一提示词堆逻辑。
6. **可观测**：能够重放一次 Agent 运行，定位模型、工具、算法或数据问题。
7. **可安全执行**：真实动作经过用户确认，并具备幂等、权限和失败恢复机制。
8. **可部署**：本地开发、Git 版本管理和 Linux 服务器运行过程可复现。

暂不以训练大模型作为优先事项；只有在评测数据证明提示词、检索、工具和规划算法无法解决稳定问题时，再考虑微调或其他模型训练方案。

## 6. 目标架构

```mermaid
flowchart TD
    A[用户请求] --> B[意图与约束解析]
    B --> C[AgentRunState]
    C --> D[场景与 Skill 路由]
    D --> E[Tool Gateway]
    E --> F[MCP / REST / 本地工具]
    F --> G[真实地点候选召回]
    G --> H[硬约束过滤]
    H --> I[候选排序与行程求解]
    I --> J[Validator 校验]
    J -->|不通过且未超限| K[Repair 有界修正]
    K --> E
    J -->|通过| L[用户确认]
    L --> M[安全执行]
    M --> N[结果反馈与记忆更新]

    O[评测与回放] -.贯穿.-> C
    P[日志 / 延迟 / Token / 成本] -.贯穿.-> C
    Q[权限 / 隐私 / 幂等] -.贯穿.-> M
```

核心设计原则：

- 用统一的 `AgentRunState` 传递事实、约束、工具证据、候选项、规划结果和错误状态。
- ReAct 用于需要动态选择工具的开放步骤，不用于所有确定性流程。
- Reflection 采用有明确失败原因和最大次数的 Validator—Repair，而不是无限自我反思。
- HelloAgents 可作为已有能力节点继续使用；是否引入 LangGraph，应由状态持久化、条件分支、回放和可观测性需求决定。
- 硬约束优先由确定性代码或求解器处理，语言模型负责意图理解、策略选择、解释和必要的模糊判断。

## 7. 分阶段升级路线

### P0：稳定基线与仓库规范

目标：在重构前准确回答“当前项目有什么、怎样启动、表现如何”。

任务：

- [x] 将项目迁移到 `D:\Code\project\apps\smart-horse`。
- [x] 确认项目没有嵌套 `.git`，且迁移后的 58 个跟踪文件与原项目一致。
- [x] 确认本地仓库连接 Linux 服务器远程仓库。
- [x] 确认当前版本曾在 Linux 服务器成功运行。
- [x] 审计前后端目录、入口、主要模块和依赖，形成当前架构图。
- [x] 建立项目级 `AGENTS.md` 和 `docs/项目现状与启动基线.md`。
- [ ] 在新目录重新验证本地启动流程。
- [ ] 整理 `.env.example`，说明必填、可选和敏感变量。
- [ ] 固化 Windows 与 Linux 的启动、健康检查和停止方式。
- [x] 记录当前接口、核心链路、能力边界和已知失败场景。
- [x] 完成 P0.2a：前端最小测试框架、反馈分类修复、SSE 统一解析和规划 API Client 迁移。
- [x] 建立“详细知识讲解 + 六问学习卡 + 本地/服务器分工”的学习型协作机制。
- [x] 完成 P0.2b：地图 HTML 安全、批量执行错误状态和可选动作确认。
- [x] 完成 P0.3：后端暴露边界与可复现部署；Windows 本地和 Linux 服务器验证均已完成。

验收标准：新参与者只阅读文档即可在不获取密钥内容的情况下完成环境准备；王明阳能够在服务器复现启动并完成一次核心流程。

### P1：评测体系与可观测性

目标：先建立尺子，再开始结构性修改。

任务：

- [x] 设计统一评测用例格式，覆盖输入、上下文、硬约束、软偏好和预期证据。
- [x] 建立首批 50 条 baseline_v2 离线用例和 10 条 smoke 子集，后续再扩展到 120～200 条。
- [ ] 完成全部失败覆盖：现已覆盖预算、时间、地区、兴趣、天气、多人偏好、空/稀疏候选和约束冲突；真实工具超时/异常仍待 Tool Gateway 后补。
- [x] 为每次运行生成 `run_id` 和结构化 Trace。
- [x] 记录节点耗时、项目边界工具会话、可观测重试、可靠 Token/成本和失败原因。
- [x] 支持不依赖外网的固定工具响应或录制回放，降低测试波动（LLM 波动仍保留）。
- [x] 形成第一份 4-case fast/agent 基线评测报告（起始基线，尚不能替代 50-case 完整集）。
- [x] 在 Linux 形成 baseline_v2 的 50-case full fast/agent 真实基线报告。

核心指标：

- 硬约束满足率。
- POI 真实性与工具证据覆盖率。
- 时间安排可行率和预算满足率。
- 工具成功率、降级成功率和无效调用率。
- 规划一次通过率和修正成功率。
- 记忆跨用户污染率。
- P50/P95 响应延迟、Token 和调用成本。

验收标准：同一批用例可以重复运行，并输出机器可读结果和便于阅读的报告；任何后续重构都能与基线比较。

### P2：Agent Harness 与状态化架构

目标：将当前流程升级为可控制、可观测、可回放的 Agent 运行时。

任务：

- [x] P2.0：定义带类型的 `AgentRunState`，并用轻量 `PlannerHarness` 接入 API 与评测 Runner。
- [ ] 拆分意图识别、约束解析、检索、规划、校验、修正、确认和执行节点。
- [ ] 明确快速路径与完整 Agent 路径的触发条件。
- [ ] 为节点增加超时、重试、熔断、取消和降级策略。
- [ ] 限制最大工具调用次数和最大修正次数。
- [ ] 支持运行状态保存、错误定位和 Trace 回放。
- [ ] 逐步拆分集中逻辑，同时用回归测试保护已有功能。

验收标准：一条请求经过哪些节点、每个节点为何执行、使用了什么证据以及失败在哪里，都可以从 Trace 中还原。

### P3：MCP 与 Agent Skills

目标：把工具连接和领域工作流做成清晰、可复用、可测试的能力层。

任务：

- [ ] 建立统一 Tool Gateway，屏蔽 MCP、REST 和本地函数的差异。
- [ ] 统一工具输入输出 Schema、错误码、超时、重试、缓存和降级。
- [x] 建立一个体现附近生活领域能力的自有 MCP Server。
- [x] 避免依赖第三方库私有属性，固定关键依赖版本。
- [ ] 编写首批 Skills：
  - [x] 地点搜索与真实性校验调用链（已接入 agent Grounding）。
  - 附近行程生成。
  - 行程修改。
  - 天气或地点状态变化后的重新规划。
  - 用户确认后的安全执行。
- [ ] 为每个 MCP 工具和 Skill 建立契约测试和示例。

当前进度：P3.0 四批已建立同步/异步 Tool Gateway、稳定错误、原生 HTTP/MCP timeout、取消传播、安全 Trace 和项目自有 FastMCP Client；P3.1 三批已建立纯地点证据领域契约、最小自有附近生活 MCP Server、地点真实性 Skill，并将 Skill 接入 agent Grounding及补齐生产/回放生命周期。其他四类 Skills、本地函数统一、retry/cache/circuit breaker 和调用预算仍未实现，因此统一 Tool Gateway 与完整 Skills 总体任务不能勾选为完成。

验收标准：替换某个地图工具或新增一种外部能力时，不需要修改整个 Agent 主流程；每个 Skill 都有明确触发条件、输入、输出和失败边界。

### P4：规划与排序算法

目标：让“算法能力”来自对真实规划问题的建模，而不是只展示 ReAct 或 Reflection 名词。

任务：

- [ ] 将预算、时间窗、距离上限、营业状态等定义为硬约束。
- [ ] 将兴趣匹配、评分、拥挤度、路线偏好等定义为软目标。
- [ ] 建立可解释的候选特征与评分模型。
- [ ] 先实现可复现的贪心基线，再评估 Beam Search、动态规划或 OR-Tools 等方法。
- [ ] 在条件允许时使用真实路线矩阵和营业时间，而不是只用直线距离。
- [ ] 对不可满足约束给出冲突说明和最小放宽建议。
- [ ] 建立 Validator—Repair 有界修正闭环。
- [ ] 进行消融实验，比较记忆、重排序、路线优化和反思修正的实际贡献。

当前进度：P4.0—P4.4 已建立类型化 PlanningProblem、Shadow greedy、Agent/fast 结构证据、真实 walking 路线证据和分层实验漏斗。P4.5 第一批已完成 Windows/Linux 单次 Validator—Repair 安全闭环，真实受控候选因引入新错误类别被正确拒绝；第二批已在 Windows 将完整方案重写收敛为类型化单节点补丁，仍待 Linux 真实验证。Repair 继续默认关闭，成功率、时延和默认启用决策尚无足够证据，因此 P4 总任务仍不能勾选完成。

验收标准：算法方案在固定评测集上相对基线有明确提升，并能解释性能、质量和成本之间的取舍。

### P5：记忆与个性化

目标：让记忆真正改善后续规划，同时保证隔离、可控和可解释。

任务：

- [ ] 区分会话记忆、用户偏好和长期事实。
- [ ] 建立真实用户身份，不再依赖共享的默认用户。
- [ ] 为记忆记录来源、时间、置信度、过期和冲突关系。
- [ ] 防止不同用户之间的数据污染。
- [ ] 支持用户查看、修改、删除和导出记忆。
- [ ] 如果继续使用图结构或“GraphRAG”表述，必须实现真实检索/遍历并通过消融实验验证；否则采用更准确的命名。

验收标准：个性化版本在相关用例上优于无记忆基线，且用户隔离与删除测试全部通过。

### P6：安全执行与产品闭环

目标：从生成建议走向低风险、可确认、可恢复的真实动作。

任务：

- [ ] 所有有外部影响的动作在执行前取得用户明确确认。
- [ ] 后端保存并重新校验待执行计划，不盲目信任前端提交的数据。
- [ ] 增加幂等键、执行状态机、失败恢复和审计日志。
- [ ] 优先接入日历导出、地图导航和行程分享等低风险动作。
- [ ] 未接入真实平台的预订或交易继续明确标注为模拟执行。
- [ ] 增加认证、授权、接口限流、管理端保护和隐私信息脱敏。

验收标准：重复请求不会产生重复动作；未确认、无权限或被篡改的请求不能执行；失败后能明确显示可恢复状态。

### P7：部署与工程化

目标：让开发、测试和服务器运行过程稳定、可复现。

任务：

- [ ] 分离开发、测试和生产环境配置。
- [ ] 完善 Linux 部署、健康检查、日志轮转和故障排查说明。
- [ ] 根据实际条件选择 Docker Compose、systemd 和反向代理方案。
- [ ] 增加自动测试、静态检查和持续集成。
- [ ] 明确数据库、缓存和生成文件的持久化与备份策略。
- [ ] 完成一次从全新环境到可访问服务的部署演练。

验收标准：依据文档可在干净 Linux 环境完成部署；服务重启、异常退出和日志定位流程经过验证。

### P8：用户验证与简历交付

目标：把技术实现转化为有证据的项目成果。

任务：

- [ ] 设计 3～5 个核心任务，邀请约 15～20 名真实用户测试。
- [ ] 与人工搜索或当前基线比较任务完成时间和质量。
- [ ] 输出最终架构图、评测报告、消融实验和典型 Trace。
- [ ] 完善 README，清楚区分已实现能力、实验能力和未来计划。
- [ ] 制作 2～3 分钟演示视频和可复现演示脚本。
- [ ] 根据真实数据提炼简历要点，禁止使用尚未完成或无法证明的指标。

验收标准：面试者能通过代码、文档、指标和演示理解项目解决的问题、技术决策、个人贡献及改进效果。

## 8. 学习目标

本项目首先服务于王明阳对 Agent 开发和 Agent 算法的系统学习，其次才是简历包装。每个阶段都应能够回答“为什么这样设计、替代方案是什么、指标是否支持该决策”。

计划掌握的能力：

- Agent 状态机、Harness、任务路由和错误恢复。
- ReAct、Plan-and-Execute、Reflection、Validator—Repair 的适用边界。
- MCP Server、Tool Schema、资源、错误协议和安全边界。
- Agent Skills 的触发条件、渐进式信息加载和工作流封装。
- 候选召回、特征排序、约束满足、时间窗与路线优化。
- 离线评测、回放、消融实验和线上可观测性。
- 记忆生命周期、用户隔离、隐私和安全执行。
- Git 协作、Linux 部署和服务运维。

## 9. 分工与责任

### 王明阳

- 确认真实需求、优先级和产品边界。
- 在 Linux 服务器执行部署与运行验证。
- 理解关键代码与算法，而不是只接受最终结果。
- 完成前端、后端、Agent、工具和部署的最终串联。
- 负责演示、项目叙事、材料整合和简历表达。

### Codex 与后续 Agent

- 在授权范围内进行架构分析、实现、测试和文档更新。
- 修改前说明目标，修改后报告文件、命令、结果和风险。
- 不虚构测试结果、用户数据、性能提升或真实业务能力。
- 不主动执行 `git push`，不覆盖用户无关修改。
- 每个阶段留下足以供下一位 Agent 继续工作的交接记录。

## 10. 完成定义（Definition of Done）

一个任务只有同时满足以下条件才可标记为完成：

- 代码或文档实现了约定范围，没有夹带无关修改。
- 相关自动测试通过；无法自动验证的部分明确记录人工验证方法。
- 对高风险逻辑覆盖失败、超时、重复调用和异常输入。
- 评测指标已记录，并与修改前基线比较；不只用单个成功示例证明效果。
- 文档、环境变量示例和启动方式与实现一致。
- 未提交密钥、真实用户隐私、数据库、虚拟环境、`node_modules` 或构建产物。
- 本文档的阶段状态、测试结果、技术决策和下一步任务已更新。
- 需要服务器验证的任务，由王明阳反馈实际结果后才最终关闭。

## 11. 当前进度看板

### 当前阶段

`P4 已完成并正式关闭，当前进入项目包装、简历定制和面试表达`

### 已完成

- 项目已从原目录迁移到 Git 仓库的 `apps/smart-horse` 目录。
- 已核对迁移文件一致性和非嵌套 Git 结构。
- 本地仓库已经连接 Linux 服务器仓库。
- 用户已在 Linux 服务器成功运行当前版本。
- 已确定“本地修改与提交、用户推送、服务器验证反馈”的协作方式。
- 已建立本更新路线文档。
- 已完成 P0.1 静态架构与启动基线审计，覆盖前端、后端、Agent、MCP、记忆、数据库、算法和执行边界。
- 已还原 fast/agent 两条核心规划链路，并区分代码证据、用户服务器验证、静态验证与待确认事项。
- 已建立项目级 `AGENTS.md` 和 `docs/项目现状与启动基线.md`，作为上下文压缩后的长期交接入口。
- 已确认服务器访问链：外部 `1013` → 容器前端 `3306` → 同源 `/api` → 后端 `127.0.0.1:8000`。
- 已完成 21 个 Python 文件 AST 解析、4 个 PowerShell 脚本语法解析和 `package.json` JSON 解析；均通过。
- 已完成 P0.2a：反馈分类改为否定优先，规划/重规划统一使用带 buffer 的 API Client。
- 已建立 Vitest 3.2.7 前端测试入口；3 个测试文件、27 个用例和生产构建均通过。
- 已验证缺失 `complete` 时只发送一次规划请求，不再自动触发昂贵的第二次非流式规划。
- 已建立 `docs/王明阳项目学习手册.md`，并将 P0.2a 回填为首个详细教学与六问示范章节。
- 已在项目级 `AGENTS.md` 固化“修改前详细讲解与六问草案、修改后六问终稿与练习”的协作要求。
- P0.2b 已完成地图安全 DOM、批量 action_id 对账、optional opt-in、Result API Client 收敛和服务端执行选择策略；王明阳已确认 Linux 验证完成。
- P0.3 已完成日志脱敏、维护路由保护、PLAN_DEGRADED、readiness 和可复现启动脚本；23 个后端测试、38 个前端测试与生产构建通过，王明阳已确认 Linux 全部验收项通过。
- P1.0 已完成 Eval Schema、fixture 驱动固定回放、隔离评测记忆、fast/agent 指标、离线 Runner、run_id 和脱敏 Trace；Windows 最终 42 项后端测试通过，Linux 已跑出首批 4-case fast/agent 基线，agent 四例无 replay miss。
- P1.1a 已完成并通过 Windows/Linux 验证：结构化活动类型、可选时间线验收、稳定失败原因码、分项聚合和 Markdown 失败摘要；两端均为 19 项定向与 46 项完整后端测试通过。
- P1.1b 已完成 Windows/Linux 验证：baseline_v2 包含 50 cases、10 smoke、8 fixtures 和 5 个地区；Linux smoke 20 次、full fast/agent 各 50 次均完成且无 replay miss；fast/agent acceptance 分别为 0.62/0.74，8 个预期降级 case 均错误返回 success。
- P1.2 已完成 Windows/Linux 验证：父子 span、节点/直接 LLM/项目边界工具会话耗时、Trace 线程传播、可靠 usage 边界和评测 Observability 已落地；Linux smoke 无 replay miss 或 run_id 串线。
- P2.0 已完成 Windows/Linux 验证并关闭：请求级 AgentRunState 和轻量 PlannerHarness 已接入 API、SSE 与 EvaluationRunner；Linux 定向 24 项、完整 73 项、AST 48 个文件和 20 次 Qwen smoke 通过，无 replay miss、run_id 串线或 Git 运行污染。
- P2.1 已完成 Windows/Linux 验证并关闭：State 承载 PreparedPlanningInput、IntentArtifacts、PlanningContextArtifacts 和节点生命周期；Harness 将 State 传入 Planner；输入准备、意图与上下文已形成逻辑节点。Linux 定向 21 项、完整 79 项、AST 49 个文件和 20 次 smoke 通过，无 replay miss、run_id 串线或 Git 运行污染。
- P2.2 已完成修改前教学、六问、工程方案确认和 Windows 实现：State 承载生成、grounding、Validator 产物；fast/agent 按真实路径执行四/五节点；阶段方案快照互相隔离。定向 26 项、完整 84 项和 AST 49 个文件通过。
- P2.2 已完成 Linux 验证并关闭：Linux 定向 26 项、完整 84 项、AST 49 个文件和 20 次 smoke 通过；节点/LLM 口径保持，无 replay miss、run_id 串线或 Git 运行污染。
- P2.3 第一批已完成修改前教学、六问、工程方案确认和 Windows 实现：三个后半段节点迁入无反向导入的 PlannerNodeRuntime；主类保留兼容包装。定向 28 项、完整 86 项和 AST 50 个文件通过。
- P2.3 第一批已完成 Linux 验证并关闭：Linux 28/86/50 与 20 次 smoke 通过，节点/LLM 口径保持，无 replay miss、run_id 串线或 Git 运行污染。
- P2.3 第二批已完成修改前教学、六问、工程方案确认和 Windows 实现：三个前半段节点迁入现有 PlannerNodeRuntime；新增不可变 PlannerNodeServices 收敛函数与服务依赖。定向 30 项、完整 88 项和 AST 50 个文件通过。
- P2.3 第二批已完成 Linux 验证并关闭：Linux 30/88/50 与 20 次 smoke 通过；节点/LLM 口径保持，无 replay miss、run_id 串线或 Git 运行污染。
- P2.3 第三批已完成修改前教学、六问、工程方案确认和 Windows 实现：解析与 POI 规则迁入两个无反向导入模块，主模块保留兼容别名；新增 17 项直接规则测试。定向 47 项、完整 105 项和 AST 53 个文件通过。
- P2.3 第三批已完成 Linux 验证并关闭：Linux 47/105/53 与 20 次 smoke 通过；节点/LLM 口径保持，无 replay miss、run_id 串线或 Git 运行污染。
- P2.3 第四批已完成修改前教学、六问、工程方案确认和 Windows 实现：fast 候选选择与确定性方案构造迁入无反向导入的 FastPlannerRuntime，主类保留兼容包装；新增 12 项直接测试。定向 60 项、完整 117 项和 AST 55 个文件通过。
- P2.3 第四批已完成 Linux 验证并关闭：Linux 60/117/55 与 20 次 smoke 通过；节点/LLM 口径保持，无 replay miss、run_id 串线或 Git 运行污染。
- P2.3 第五批已完成修改前教学、六问、工程方案确认和 Windows 实现：agent 真实 POI grounding 迁入请求无状态 `PlannerGroundingRuntime`，共享质量后处理迁入 `planner_quality.py`；主类保留兼容包装。新增 21 项直接测试，定向 81 项、完整 138 项和 AST 59 个文件通过。
- P2.3 第五批已完成 Linux 验证并关闭：Linux 81/138/59 与 20 次 smoke 通过；节点/LLM 口径保持，无 replay miss、run_id 串线或 Git 运行污染。
- P2.3 第六批已完成修改前教学、六问、工程方案确认和 Windows 实现：五组 system prompt 与两个纯 query builder 迁入无反向导入的 `planner_prompts.py`，主类保留常量别名和兼容包装。迁移前后代表性哈希一致；新增 12 项直接测试，定向 93 项、完整 150 项和 AST 61 个文件通过。
- P2.3 第六批已完成 Linux 验证并关闭：Linux 93/150/61 与 20 次 smoke 通过；节点/LLM 口径保持，无 replay miss、run_id 串线或 Git 运行污染。
- P2.3 第七批已完成修改前教学、六问、工程方案确认和 Windows 实现：Mock 动作分发、结果时间线与失败备选迁入请求无状态 `PlannerExecutionRuntime`，API 执行选择策略保持独立，主类保留兼容包装。新增 12 项直接测试，定向 105 项、完整 162 项和 AST 63 个文件通过。
- P2.3 第七批已完成 Linux 验证并关闭：Linux 12/105/162/63 与 20 次 smoke 通过；节点/LLM 口径保持，无 replay miss、run_id 串线或 Git 运行污染。
- P2.3 第八批已完成修改前教学、六问、工程方案确认和 Windows 实现：规划响应解析、缺失字段补全和通用 planning fallback 迁入请求无状态 `PlannerResponseRuntime`，主类保留两个兼容包装。新增 10 项直接测试，响应直接 10 项、Planner 定向 115 项、完整 172 项和 AST 65 个文件通过。
- P2.3 第八批已完成 Linux 验证并关闭：响应直接 10 项、首版定向 114 项加补充 2 项、完整 172 项和 AST 65 个文件符合预期；20 次 smoke 保持节点/LLM 口径，无错误、重试、完整性或 Git 运行污染。
- P2.3 第九批已完成修改前教学、六问、工程方案确认和 Windows 实现：定位、天气、可用性、fast/agent 上下文采集、搜索缓存与 REST fallback 迁入请求无状态 `PlannerContextRuntime`；主类保留兼容包装。新增 19 项直接测试，定向 134 项、完整 191 项和 AST 67 个文件通过。
- P2.3 第九批已完成 Linux 验证并关闭：Linux 19/134/191/67 与 20 次 smoke 通过；节点/LLM 口径保持，无错误、重试、完整性或 Git 运行污染。
- P2.3 第十批已完成修改前教学、六问、工程方案确认和 Windows 实现：fast 规则意图、轻量 LLM 合并、原话硬需求与默认意图迁入请求无状态 `PlannerIntentRuntime`；主类保留四个兼容包装。新增 19 项直接测试，定向 153 项、完整 210 项和 AST 69 个文件通过。
- P2.3 第十批已完成 Linux 验证并关闭：Linux 19/153/210/69 与 20 次 smoke 通过；节点/LLM 口径保持，无错误或重试，其他约定输出均符合预期。
- P2.3 已在剩余职责审计后停止物理拆分：主 Planner 剩余内容以组合根、初始化、Runtime 工厂、observed helper、全局单例和兼容包装为主，不再为降低行数机械开启第十一批。
- P2.4 第一批已完成修改前教学、六问、工程方案确认和 Windows 实现：新增请求级 Run Control、稳定取消/deadline 原因、五节点双 checkpoint 和 SSE 提前关闭取消信号；直接 6 项、Planner 定向 164 项、完整 221 项、AST 71 个文件和 diff 检查通过。
- P2.4 第一批已完成 Linux 验证并关闭：Linux 6/164/221/71 与 fast/agent 各 10 次 smoke 通过；正常路径 Nodes 40/50、LLM Calls 19/20，无错误或 observed retry，完整性和 Git 检查符合预期。
- P2.4 第二批已完成修改前教学、六问、工程方案确认和 Windows 实现：默认启用 fast 120 秒/agent 240 秒协作式总体 deadline，API、SSE、EvaluationRunner 共用策略；Harness 最终 control gate、单次 `run_control_stopped` Trace、内部稳定原因与外部 `PLAN_DEGRADED` 分层已落地。直接定向 38 项、Planner 扩展 176 项、完整 229 项、AST 71 个文件和 diff 检查通过。
- P2.4 第二批已完成 Linux 验证并关闭：Linux 38/176/229/71 和配置输出符合预期；20 次 smoke 全部成功，Nodes 40/50、LLM Calls 19/20，无错误或 observed retry，replay/run_id 完整性符合预期。
- P3.0 第一批已完成 Windows/Linux 验证并关闭：建立同步 Tool Gateway 类型、稳定错误、原生 timeout 与安全 Trace，首个接入高德 POI REST；两端 13/79/242/74 与 20 次 smoke 通过。
- P3.0 第二批已完成 Windows/Linux 验证并关闭：天气和逆地理复用同步 Gateway 与高德公共传输错误映射；两端 24/90/253/74 与 20 次 smoke 通过。
- P3.0 第三批已完成 Windows/Linux 验证并关闭：新增异步 Gateway、取消传播与图片 REST 原生 10 秒 timeout；两端 35/101/264/74 与 20 次 smoke 通过，无 replay/run_id 完整性问题。
- P3.0 第四批已完成 Windows/Linux 验证并关闭：以项目 FastMCP Adapter 替代 HelloAgents 私有 MCP 包装，固定依赖并建立发现、原生 per-call timeout、取消、复用和关闭契约；两端 60/126/289/77、20 次 smoke 和真实 Linux 生命周期均通过。
- P3.1 第一批已完成 Windows/Linux 验证并关闭：新增 `place-evidence-v1` 纯领域契约与唯一只读 `assess_place_candidates` 自有 FastMCP 工具；两端 14/140/303/83、Linux 真实 stdio 和 20 次 smoke 均通过，无 replay/run_id 完整性问题。
- P3.1 第二批已完成 Windows/Linux 验证并关闭：新增运行时 `PlaceAuthenticitySkill`，经 Gateway、项目 Client 和本地 stdio Server 返回类型化地点证据并保留稳定失败；两端 24/150/313/87、Linux 真实 Skill 生命周期和 20 次 smoke 均通过。
- P3.1 第三批已完成 Windows/Linux 验证并关闭：统一地点规则所有权，将 Skill 显式接入 agent Grounding，并补齐 singleton、FastAPI shutdown 与固定回放 Skill；两端 68/128/322/87、Linux 真实 Skill 生命周期和 20 次 smoke 均通过。
- P4.0 第一批已完成 Windows/Linux 验证并关闭：新增类型化 PlanningProblem、显式数值来源、稳定约束违反与可解释确定性贪心 baseline；未接入生产路径。两端 19/58/341/91 与 Linux 20 次 smoke 通过，无 replay/run-id 完整性问题。
- P4.1 第一批已完成 Windows/Linux 验证并关闭：真实 fast Context 经纯 adapter 形成 PlanningProblem，greedy 作为请求级 shadow 运行，agent 明确 skipped，生产选择与观测口径不变；两端 54/126/352/93 与 Linux 20 次 smoke 通过。
- P4.1 第二批已完成 Windows/Linux 验证并关闭：Evaluation 从类型化 State 生成脱敏单次 shadow 摘要，聚合可行率、选择一致率、违反码和映射问题，JSON/Markdown 可报告但不影响 acceptance；两端 71/194/357/95 与 Linux 20 次 smoke 通过。fast 0 feasible 暴露 baseline_v2 候选全缺供应商 ID，尚无生产切换依据。
- P4.1 第三批已完成 Windows/Linux 验证并关闭：fixed replay 的 fast Context 与 POI catalog 共享稳定 `replay:*` 身份，adapter 保留回放/高德/派生三类命名空间并披露回放来源；两端 51/162/361/95 与 Linux 20 次 smoke 通过。fast shadow 得到 6 个 feasible/comparable，其中 3 个与旧选择一致，身份型假失败已消除。
- P4.1 第四批已完成 Windows/Linux 验证并关闭：shadow 比较从前缀布尔升级为 `fast-shadow-v2` 完整有序比较，新增七类脱敏差异代码及数量/重叠统计；两端 37/167/366/97 与 Linux 20 次 smoke 通过。fast 的 8 个可比较样本分为 4 个 shadow 子序列、1 个部分重叠和 3 个完全不重叠，旧 v1 match rate 与 v2 exact-match rate 不可直接比较。
- P4.1 第五批已完成 Windows 实现：新增 case-level 重复评测稳定性、脱敏语义变体、中性 production/shadow evidence state 与 JSON/Markdown 报告；直接 21 项、扩展 172 项、完整 375 项、AST 99 个文件和 diff check 通过，Linux 尚待验证。
- P4.5 第一批已完成 Windows/Linux 验证并关闭：默认关闭的一次性 Repair 真实执行 LLM、Grounding 和二次 Validator；受控 restaurant 缺项被识别，候选因 error 从 1 增至 7 且引入新错误类别而安全 rejected，原自然方案不变。
- P4.5 第二批已完成 Windows/Linux 验证并关闭：新增严格单节点 `RepairPatch`、确定性顺序合并、只 Grounding 新节点、既有回执合并和 `REPAIR_PATCH_INVALID`；Linux 55 项核心、92 项扩展、495 项完整后端、124 文件 AST、20 次默认关闭 smoke 和一轮真实受控 v2 Probe 全部通过严格验收。真实候选仍因新增错误类别而 rejected，原方案不变。
- P4 Final 已完成并关闭：新增 `docs/P4最终消融与启用决策.md`，按 Production/Shadow/Probe/Default-off 四级汇总约束规划、结构化候选、路线实验和 Repair 证据。最终保持 Production Agent 主链，Greedy shadow-only、路线 Probe-only、Repair default-off，不新增运行代码或外部调用。

### 下一步三个任务

1. 根据 P4 最终决策整理一页项目架构图和技术栈地图。
2. 生成面向 AI Agent 实习岗位的中文简历项目经历，并区分可写与不可写能力。
3. 准备 3 分钟/10 分钟项目介绍、核心故障案例和高频 Agent 面试问答。

### 已知问题与阻塞

- 本地已创建受 Git 忽略的 `backend/.venv` 并安装后端依赖；真实 `.env`、数据库、`node_modules` 和 `dist` 不进入提交。
- Windows 没有 Bash，也没有已安装的 WSL 发行版，因此本地无法执行 `bash -n`；4 个 PowerShell 脚本语法已通过。
- 维护令牌只保护管理型路由，普通 `user_id` 仍不是真实身份；完整认证与用户隔离尚未实现。
- 执行仍信任客户端完整 plan；真实动作前仍需服务端快照、确认、幂等和审计。
- SSE 已能在流提前关闭时发出请求级协作式取消，生产总体 deadline 与 Trace 控制事件已经启用；REST/MCP 已有原生单次 timeout，但不能强停其他正在 `to_thread()` 中运行的第三方调用，自动 retry、熔断和调用预算仍缺失。
- 生产依赖审计风险未在 P0.3 自动升级；需单独评估 axios、jspdf、vite 及传递依赖。
- 地图、模型等外部服务的真实密钥不得写入仓库；运行验证只反馈脱敏结果。
- P3.1 第三批已完成跨平台验证并关闭；fast 模式仍不调用地点真实性 Skill，fixed replay 使用进程内 Replay Skill，因此不能把 Tool Sessions=0 误解为生产 agent Grounding 未接线。
- P4.1 第三批只建立 evaluation-only fixture provenance；`replay:*` 不是高德供应商 ID，也不能作为实时营业、价格、路线或可预订证据。

## 12. 技术决策记录

| 日期 | 决策 | 原因 |
| --- | --- | --- |
| 2026-07-22 | 将 `D:\Code\project\apps\smart-horse` 设为唯一开发目录 | 避免原目录与部署仓库之间发生双向漂移 |
| 2026-07-22 | 采用“Agent 工程主线 + 约束规划算法差异化” | 同时体现真实问题解决能力、Agent 架构能力和算法深度 |
| 2026-07-22 | 先建立评测基线，再进行大型重构 | 确保修改效果可测量、可回归、可解释 |
| 2026-07-22 | Codex 可按授权提交，但不执行推送 | 由王明阳保留向服务器发布修改的最终控制权 |
| 2026-07-22 | 王明阳负责最终串联 | 保证本人理解完整系统并能在面试中解释关键决策 |
| 2026-07-22 | 当前记忆能力命名为“SQLite Memory RAG + 可选 Neo4j 图投影/可视化” | 规划前检索来自 SQLite，Neo4j 尚未参与规划查询 |
| 2026-07-22 | 当前校验能力命名为“Validate-only” | Validator 只生成质检报告，尚未形成 Validator—Repair 或 Reflection 循环 |
| 2026-07-22 | 当前执行与地图能力命名为“Mock 执行 + 真实 POI 点位顺序预览” | 尚无真实预订交易，地图主流程也没有调用真实路线规划 |
| 2026-07-22 | 规划 SSE 统一进入 API Client，缺失 complete 时显式失败 | 避免页面解析分叉和自动重复 LLM 规划带来的成本与状态不一致 |
| 2026-07-22 | 使用 Vitest 3.2.7 建立前端最小测试基线 | 与 Vite 6、Node 18/20/22+ 兼容，并避开 3.2.4 已知 critical 告警 |
| 2026-07-23 | 每次更新同时产出详细知识讲解和六问学习卡 | 详细教学负责建立体系，六问负责压缩复述，不能互相替代 |
| 2026-07-23 | 本地修改测试由 Agent 负责，Linux 运行验证由王明阳负责 | 保持密钥和服务器控制权，同时不把本地可自动化工作转嫁给用户 |
| 2026-07-23 | 通用 `is_fallback` 方案不再作为成功结果交付 | 泛化地点和偏移坐标没有真实 POI grounding，必须显式 degraded |
| 2026-07-23 | 维护型记忆接口默认关闭并使用 Header 令牌 | 在完整用户认证前建立最小管理边界，同时禁止空用户范围 |
| 2026-07-23 | Linux 默认单 worker、后端回环监听、前端 3306 同源代理 | 复现已验证服务器链，且不提前声称共享 Planner/SQLite/MCP 支持多 worker |
| 2026-07-23 | P0.3 在王明阳确认 Linux 全部验收项通过后关闭 | 服务器结果只记录用户确认的结论，不补写未提供的原始输出或日志 |
| 2026-07-26 | 固定 POI 回放采用 fixture 驱动的确定性本地搜索，并禁止网络回退 | 避免精确查询字符串导致脆弱 miss，同时保持离线评测可复现和 fail-closed 边界 |
| 2026-07-26 | P1.0 以首批 4-case fast/agent 报告关闭 | 已具备可运行的最小基线；50-case 覆盖、完整 token/cost 和 Validator-Repair 明确保留为后续任务 |
| 2026-07-26 | P1.1a 指标增强保持 case 级 opt-in | 新字段默认不改变 baseline_v1；只有用例明确要求时，时间线和活动类型才进入 acceptance |
| 2026-07-26 | acceptance 同时输出稳定失败原因码 | 让“为什么未通过”可聚合、可定位，避免只保留一个布尔值或不透明总分 |
| 2026-07-26 | P1.1a 以 fast 真实报告和双端测试关闭 | 指标逻辑与模式无关，本轮用 fast 验证 budget_limit/报告/回放；agent 沿用 P1.0 基线，不虚构本轮结果 |
| 2026-07-26 | P1.1b 评测层保持单 case 串行 | 全局 replay patch 和共享 Planner 不适合线程并发；用户选择不增加多进程，保留 Planner 既有内部并行并增加可见进度 |
| 2026-07-27 | P1.1b 以单次 Linux full fast/agent 基线关闭 | 50-case 报告和零 replay miss 已证明评测链可用；质量差异与降级缺口作为后续改造前基线，重复运行和人工代表性不作超额声明 |
| 2026-07-28 | P2.0 先建立类型化 State 与薄 Harness，不拆 Planner | 用最小接缝统一运行生命周期并保护 P1 行为基线；节点拆分、框架选择和质量修复留待后续阶段 |
| 2026-07-28 | P2.1 先做逻辑节点化，不物理拆散 4000 行 Planner | 让 State 与节点契约先经双端回归验证；避免同时改变文件组织、算法、异常和外部行为，降低定位与回滚成本 |
| 2026-07-29 | P2.2 先状态化生成、grounding 与 Validator，不实现 Repair | 先保留阶段快照和真实 fast/agent 路径，避免在局部变量与原地修改仍混杂时引入不可诊断的修正循环 |
| 2026-07-29 | P2.3 第一批使用 Protocol + 组合迁移节点，不使用 Mixin | 显式声明 Host 能力并保持请求状态显式传参；避免把大类的隐式 self 耦合和循环导入扩散到多个文件 |
| 2026-07-29 | P2.3 第二批使用不可变 Services 包收敛节点函数依赖 | 避免 Runtime 构造函数形成参数汤；每次创建时动态捕获主模块函数，保留测试 patch 能力且不缓存请求状态 |
| 2026-07-29 | P2.3 第三批先迁移无状态解析与 POI 规则，并保留主模块兼容别名 | 为核心规划算法拆分建立直接规则测试和稳定依赖；避免同时移动 Trace、Prompt 或改变质量行为 |
| 2026-07-29 | P2.3 第四批以 FastPlannerRuntime 迁移 fast 领域算法 | 区分节点编排与 generation 内部算法；通过 Host/Services 保持单向依赖、观测路径和请求无状态 |
| 2026-07-29 | P2.3 第五批将 effectful grounding 与 pure quality rules 分为两个模块 | 隔离高德服务依赖与确定性后处理规则，避免形成新的后处理 God Object，并保留动态 patch、请求隔离和兼容入口 |
| 2026-07-30 | P2.3 第六批将 Prompt 作为独立模型契约迁移 | system prompt 与纯 query builder 无外部副作用，不需要 Runtime/Services；精确哈希和兼容包装保护模型协议与既有调用路径 |
| 2026-07-30 | P2.3 第八批单独迁移方案响应与 planning fallback | 解析成功与降级方案共同决定外部响应语义；通过可注入解析器、时钟、UUID 和坐标偏移保护字段默认、原因码、时间线与既有求值顺序 |
| 2026-07-30 | P2.3 第九批迁移上下文采集与搜索边界 | 集中 fast REST 与 agent MCP/REST fallback 的证据采集；保留双层并发、Trace 和进程缓存语义，为未来 Tool Gateway 建立稳定接缝 |
| 2026-07-30 | P2.3 第十批迁移意图领域算法并保留节点编排 | 区分“何时解析意图”和“怎样解析意图”；保留规则、Prompt、Trace、fallback 和硬需求顺序，同时避免 Runtime 持有请求状态 |
| 2026-08-03 | P2.3 在第十批后停止物理拆分 | 剩余 1187 行主要承担组合根、初始化、Runtime 工厂、observed helper、单例和兼容入口；继续按行数拆分收益低且会扩大动态 patch 与生命周期风险 |
| 2026-08-03 | P2.4 第一批先建立请求级协作式 Run Control | 先用单调时钟、线程安全取消、稳定原因和节点 checkpoint 建立可测试控制接缝；不把 `task.cancel()` 误写成线程硬终止，也不同时引入 deadline、重试和熔断 |
| 2026-08-04 | P2.4 第二批按模式启用总体 deadline，并由 Harness 最终裁决 | fast/agent 历史尾延迟不同，需要 120/240 秒独立阈值；最终 gate 防止迟到结果误记成功，内部稳定原因与外部 `PLAN_DEGRADED` 分层保护诊断和协议兼容 |

## 13. Agent 交接模板

每次完成阶段性工作后，在本节顶部追加一条记录：

```text
日期：
经办人/Agent：
当前阶段：
本次目标：
完成内容：
修改文件：
验证命令与结果：
评测指标变化：
关键技术决策：
未完成事项或风险：
建议的下一步三个任务：
是否已在 Linux 服务器验证：
对应 Git 提交：
```

### 2026-08-04：P2.4 第二批总体 deadline 与终态语义 Windows/Linux 完成

- 经办人：王明阳、Codex
- 当前阶段：P2.4 Batch 2，已关闭
- 本次目标：在生产入口启用可解释的模式级总体 deadline，并保证取消/超时后的迟到结果不能被登记或交付为成功。
- 完成内容：新增 enabled、fast 120 秒、agent 240 秒配置；API、SSE、EvaluationRunner 共用 Policy；Harness 最终 control gate；单次 `run_control_stopped` Trace；主 Planner 稳定处理预期控制异常；内部原因与外部 `PLAN_DEGRADED` 分层。
- 修改边界：没有强杀线程或 SDK 调用，没有改变 `LLM_TIMEOUT=600`，没有实现 retry、熔断、工具预算、Gateway、Repair、质量算法、前端、数据库或执行。
- Windows 验证：第二批直接定向 38 项、Planner 扩展 176 项、完整后端 229 项、AST 71 个文件和 `git diff --check` 通过；没有调用外部服务。
- Linux 验证：直接定向 38 项、Planner 扩展 176 项、完整后端 229 项和 AST 71 个文件通过；运行配置输出符合 enabled、fast 120、agent 240 的预期。
- Linux smoke：fast/agent 各 10 次，success 均为 1.0、degraded/error 均为 0，acceptance 为 0.40/0.50，P50 为 30322.474/69321.171 ms，P95 为 39296.662/84734.556 ms。
- Metric Rates：expected status 均为 0.8；hard constraints、budget、grounding 均为 1.0，timeline 为 0.9/1.0，Validator 为 0.0/0.1；fast 有 2 个 expected_status 和 4 个 Validator failure，agent 有 2 个 expected_status 和 3 个 Validator failure。
- Observability：Nodes 为 40/50、LLM Calls 为 19/20；LLM/tool error、observed retry 均为 0；Tool Sessions 为 0，usage coverage 为 0.0。
- 完整性：王明阳确认 replay misses 与 run_id mismatches 均为空，20 个 run_id 全部唯一，其他约定验证输出符合预期。
- 结果解释：fast/agent P95 分别只占默认 deadline 的约 33%/35%，正常 smoke 未表现出控制性降级；acceptance 与 Validator 位于既有波动范围，本批不声称质量或性能提升。
- 风险：协作式 deadline 只能在 checkpoint 或 Harness 最终 gate 生效；阻塞中的 `to_thread()`、LLM SDK 或工具调用可能越过 deadline 后才返回。
- 下一步：先做 P2.4 剩余差距审计；若运行控制目标已满足，则关闭 P2.4 并进入 P3 Tool Gateway 修改前教学。
- 是否已在 Linux 服务器验证：是，由王明阳提供测试、配置、smoke 和完整性结论。
- 对应 Git 提交：实现提交 `5a49d2e feat(smart-horse): enforce planner run deadlines`；阶段关闭文档提交待确认；禁止 Codex push。

### 2026-08-03：P2.4 第一批 Run Control 基线 Windows/Linux 完成

- 经办人：王明阳、Codex
- 当前阶段：P2.4 Batch 1，已关闭
- 本次目标：为请求级 State 建立可测试的协作式运行控制，并让 SSE 提前关闭能通知当前 Run 停止后续节点。
- 完成内容：新增 frozen/slotted Policy/Snapshot、线程安全 RunControl、稳定取消/deadline 原因；State 独占 Control；五节点进入/完成前双 checkpoint；SSE 关闭请求取消。
- 修改边界：默认未启用生产总体 deadline；未实现自动重试、熔断、工具预算、Gateway、Repair 或硬线程终止；未修改 Prompt、规划算法、前端、数据库和执行。
- Windows 验证：Run Control 直接 6 项、Planner 定向 164 项、完整后端 221 项、AST 71 个文件和 `git diff --check` 通过；没有调用外部服务。
- Linux 验证：直接 6 项、Planner 定向 164 项、完整后端 221 项和 AST 71 个文件通过。
- Linux smoke：fast/agent 各 10 次，success 均为 1.0、acceptance 为 0.50/0.60，P50 为 27289.522/66983.242 ms，P95 为 35516.184/77689.755 ms。
- Metric Rates：expected status 均为 0.8；hard constraints、budget、grounding 均为 1.0，timeline 为 0.9/1.0，Validator 为 0.1/0.2；fast 有 2 个 expected_status 和 3 个 Validator failure，agent 有 2 个 expected_status 和 2 个 Validator failure。
- Observability：Nodes 为 40/50、LLM Calls 为 19/20；LLM/tool error、observed retry 均为 0；Tool Sessions 为 0，usage coverage 为 0.0。
- 完整性：王明阳确认 replay misses、run_id mismatches 均为空，20 个 run_id 全部唯一，项目 Git 状态无运行污染。
- 结果解释：正常 smoke 没有触发取消或 deadline，节点/LLM 口径保持；延迟与 acceptance 处于既有 LLM/Validator 波动范围，不能描述为控制层带来的性能或质量提升。
- 风险：协作式取消必须等当前阻塞调用返回后才能在 checkpoint 生效；生产 deadline、Trace 控制事件和工具预算仍未实现。
- 下一步：进入 P2.4 第二批总体 deadline 与稳定 Trace/降级语义的修改前教学和方案确认；确认前不编码。
- 是否已在 Linux 服务器验证：是，由王明阳确认测试、smoke、完整性和仓库状态均符合预期。
- 对应 Git 提交：实现提交 `1acc6eb feat(smart-horse): add cooperative agent run controls`；阶段关闭文档提交待确认；禁止 Codex push。

### 2026-07-30：P2.3 第十批意图领域边界 Windows/Linux 完成

- 经办人：王明阳、Codex
- 当前阶段：P2.3 Batch 10，已关闭
- 本次目标：在不改变 fast/agent 外部行为的前提下，把规则意图、轻量 LLM 合并、原话硬需求保护和默认意图迁出主 Planner。
- 完成内容：新增 PlannerIntentHost、frozen/slotted PlannerIntentServices 和请求无状态 PlannerIntentRuntime；主 Planner 保留四个兼容包装；新增 19 项直接契约测试。
- 修改边界：未修改节点编排、完整 agent intent query、Prompt、Trace 名称、State/Harness、context、generation、grounding、Validator、API/SSE、前端、数据库、执行或初始化生命周期；未修复 expected degraded，未实现 Repair、Gateway、timeout/retry/cancel。
- Windows 验证：意图直接 19 项、Planner 定向 153 项、完整后端 210 项、AST 69 个文件和 git diff 检查通过；没有调用外部服务。
- Linux 验证：意图直接 19 项、Planner 定向 153 项、完整后端 210 项和 AST 69 个文件通过；fast/agent smoke 各 10 次，success 均为 1.0、acceptance 为 0.50/0.60，P50 为 29235.256/67261.701 ms，P95 为 33875.217/93258.608 ms。
- Observability：Nodes 为 40/50、LLM Calls 为 19/20；无 LLM/tool error 或 observed retry；Tool Sessions 为 0，usage coverage 为 0.0。
- 结果解释：expected status 均为 0.8，两个预期 degraded case 仍返回 success；Validator rate 为 0.1/0.2。agent acceptance 增加来自少一个 Validator failure，不能归因于模块拆分。
- 完整性检查：王明阳确认其余约定输出均符合预期。
- 下一步：审计主 Planner 剩余组合根、初始化和 observed helper，决定 P2.3 停止点；不因追求更低行数自动开启第十一批。
- 是否已在 Linux 服务器验证：是，由王明阳提供测试、smoke 和其他约定检查结论。
- 对应 Git 提交：实现提交 `489d8b4 refactor(smart-horse): extract planner intent runtime`；阶段关闭文档提交待确认；禁止 Codex push。

### 2026-07-30：P2.3 第九批上下文采集与搜索边界 Windows/Linux 完成

- 经办人：王明阳、Codex
- 当前阶段：P2.3 Batch 9，已关闭
- 本次目标：把定位、天气、可用性、两种上下文采集、搜索缓存与降级搜索迁出主 Planner，同时保持工具、并发、Trace 和外部行为不变。
- 完成内容：新增 `PlannerContextHost`、不可变 `PlannerContextServices` 和请求无状态 `PlannerContextRuntime`；迁出 11 个方法的真实实现；主类保留原签名兼容包装。
- 文件变化：主 Planner 1739 → 1335 行；新增 `planner_context.py` 947 行和 `test_planner_context.py` 19 项。
- 修改边界：`_ensure_tool_agents`、意图、初始化、observed helper、State/Harness、Prompt、generation、grounding、Validator、API/SSE、前端、数据库和执行均未修改；未实现 Gateway、timeout/retry/circuit breaker/cancel。
- 行为等价：保持 fast 只走 REST、agent MCP Agent 失败后 REST fallback、外层 4 worker、场所/餐厅内层 3/2 worker、完成顺序、Trace 包装、硬需求关键词不裁剪、缓存阈值 80、POI 参数和中文结果文本。
- 共享状态边界：Runtime 只保存 Host 与 Services，不保存 request、city、intent、result 或 State；Services 引用 Planner 的进程共享 cache/lock，避免每次创建 Runtime 后缓存失效。
- Windows 验证：上下文直接 19 项、Planner 定向 134 项、完整后端 unittest 191 项、AST 67 个文件和 `git diff --check` 通过；没有调用外部服务。
- 计划与实际差异：预计直接测试 14～18 项，实际增加 19 项以额外覆盖主类全部兼容入口；预计主文件降至 1250～1350 行，实际为 1335 行。新模块因双路径、显式 Protocol/Services 和完整格式化达到 947 行，收益是职责与依赖集中，不是总代码减少。
- Linux 验证：上下文直接 19 项、Planner 定向 134 项、完整后端 unittest 191 项和 AST 67 个文件均符合预期。
- Linux smoke：fast/agent 各 10 次，success 均为 1.0、acceptance 均为 0.50，P50 为 30940.964/73236.258 ms，P95 为 40947.387/93687.275 ms。
- Metric Rates：expected status 均为 0.8，hard constraints、budget、grounding 均为 1.0，timeline 为 0.9/1.0，Validator 均为 0.2；两种模式各有 2 个 expected_status 和 3 个 Validator failure。
- Observability：Nodes 为 40/50、LLM Calls 为 19/20；LLM/tool error、observed retry 均为 0；Tool Sessions 为 0，usage coverage 为 0.0。
- 完整性：王明阳确认 replay misses、run_id mismatches、20 个唯一 run_id 和项目 Git 状态等其余检查均符合预期。
- 结果解释：总 P50/P95 与 LLM P50/P95 只相差约 3～4 ms；acceptance、Validator 和延迟位于既有波动范围，本批只改变代码归属，不声称质量或性能提升。
- 风险：Context 模块仍直接表达高德 REST、MCP Agent 和 MockService 差异；双层线程池的内层 Trace 传播没有在物理重构中改变；共享缓存只有进程内锁，没有 TTL、按用户隔离或跨进程一致性。
- 下一步：审计意图解析、初始化和 observed helper，确认第十批范围和物理拆分停止点，不能直接编码。
- 是否已在 Linux 服务器验证：是，由王明阳确认测试、smoke、完整性和仓库状态均符合预期。
- 对应 Git 提交：实现提交 `3402ff4 refactor(smart-horse): extract planner context runtime`；阶段关闭文档提交待确认；禁止 Codex push。

### 2026-07-30：P2.3 第八批方案响应与 planning fallback Windows/Linux 完成

- 经办人：王明阳、Codex
- 当前阶段：P2.3 Batch 8，已关闭
- 本次目标：把规划 Agent 响应解析、字段补全和通用 planning fallback 迁出主 Planner，同时保持成功响应与 degraded 响应语义不变。
- 完成内容：新增不可变 `PlannerResponseServices` 和请求无状态 `PlannerResponseRuntime`；迁出 `_parse_plan_response` 与 `_create_fallback_plan` 的真实实现；主类保留两个兼容入口。
- 文件变化：主 Planner 1864 → 1739 行；新增 `planner_response.py` 246 行和 `test_planner_response.py` 10 项。
- 修改边界：未迁移 `_default_intent`、intent/context/search、初始化或 observed 包装；未修改 Prompt、fast/agent、grounding、Validator、API/SSE、State/Harness、前端、数据库或 Mock 执行；未修复 expected degraded。
- 行为等价：保持解析成功时的字段默认值与不覆盖规则、既有 eager `setdefault` 求值、plan_id/date 工厂调用、JSON 解析失败原因、通用 fallback 原因、五段时间线、250 元预算、单个可执行动作、五次坐标偏移和 `is_fallback=True`。
- Windows 验证：响应直接 10 项、Planner 定向 115 项、完整后端 unittest 172 项、AST 65 个文件和 `git diff --check` 通过；没有调用外部服务。
- 结构验证：新模块不反向导入主 Planner；Services frozen/slotted；Runtime 不保存请求数据；主类每次创建新 Runtime 并动态捕获当前 helper、时钟和 UUID 工厂。
- 计划与实际差异：实现范围与确认方案一致；为了忠实保留旧代码，直接测试额外锁定了 `dict.setdefault` 默认表达式即使字段已存在仍会求值的 Python 语义。
- Linux 验证：响应直接 10 项通过；最初提供的定向命令因误用 `test_eval_runner`、遗漏 `test_plan_outcome` 而运行 114 项，随后补跑遗漏的 2 项并通过，等价覆盖正式 115 项集合且额外覆盖 1 项；完整后端 172 项和 AST 65 个文件符合预期。
- Linux smoke：fast/agent 各 10 次，success 均为 1.0、acceptance 均为 0.50，P50 为 31325.487/71751.98 ms，P95 为 36415.359/89558.526 ms。
- Metric Rates：expected status 均为 0.8，hard constraints、budget、grounding 均为 1.0，timeline 为 0.9/1.0，Validator 均为 0.1；两种模式各有 2 个 expected_status 和 3 个 Validator failure。
- Observability：Nodes 为 40/50、LLM Calls 为 19/20；LLM/tool error、observed retry 均为 0；Tool Sessions 为 0，usage coverage 为 0.0。
- 完整性：王明阳确认 replay misses、run_id mismatches、20 个唯一 run_id 和项目 Git 状态等其余检查均符合预期。
- 结果解释：总 P50/P95 与 LLM P50/P95 只相差约 4–6 ms；acceptance、Validator 和延迟位于既有波动范围，本批只改变代码归属，不声称质量或性能提升。
- 风险：fallback 仍是泛化地点和偏移坐标组成的 degraded 方案，不是真实 POI grounding；无效 `start_time` 等既有边界仍按原路径抛错；本批不能改善 Validator、expected status、质量或 LLM 延迟。
- 下一步：审计 intent/context/search、初始化和 observed 包装等剩余职责，下一批仍须先教学、六问和方案确认。
- 是否已在 Linux 服务器验证：是，由王明阳确认测试、smoke、完整性和仓库状态均符合预期。
- 对应 Git 提交：实现提交 `4953ecb refactor(smart-horse): extract planner response runtime`；阶段关闭文档提交待确认；禁止 Codex push。

### 2026-07-30：P2.3 第七批 Mock 执行边界 Windows/Linux 完成

- 经办人：王明阳、Codex
- 当前阶段：P2.3 Batch 7，已关闭
- 本次目标：把用户确认后的 Mock 动作分发、状态时间线和执行失败备选迁出主 Planner，同时保持 API 安全选择策略、执行参数和外部响应不变。
- 完成内容：新增 `MockExecutionService` Protocol、不可变 `PlannerExecutionServices` 和请求无状态 `PlannerExecutionRuntime`；迁出四种动作分发、结果组装和四个 fallback 规则；主类保留五个兼容入口。
- 文件变化：主 Planner 2106 → 1864 行；新增 `planner_execution.py` 455 行和 `test_planner_execution.py` 12 项。
- 修改边界：`execution_policy.py`、API、Schema、前端、MockService、State、Harness、节点、Prompt、Trace、Validator 和 planning fallback 均未修改；没有实现真实交易、认证、服务端方案快照、幂等或审计。
- 行为等价：保持 plan 顺序筛选、`action_ids=None` 兼容语义、空动作成功、四类调用参数、成功/失败/异常 timeline、fallback ID/文案/费用及“只建议不自动重试”规则。
- Windows 验证：执行直接 12 项、Planner 定向 105 项、完整后端 unittest 162 项、AST 63 个文件和 `git diff --check` 通过；没有调用外部服务。
- 结构验证：新模块不反向导入主 Planner；Services frozen/slotted，Runtime 不保存 plan、action_ids、results 或 State；MockService 工厂和时钟可注入且主类每次创建新 Runtime。
- Linux 验证：执行直接 12 项、Planner 定向 105 项、完整后端 unittest 162 项和 AST 63 个文件通过；fast/agent smoke 各 10 次，success 均为 1.0、acceptance 均为 0.50，P50 为 30565.727/69470.154 ms，P95 为 43457.016/89681.455 ms。
- Metric Rates：expected status 均为 0.8，hard constraints 和 grounding 均为 1.0，budget 为 1.0/0.9，timeline 为 0.9/1.0，Validator 均为 0.1。
- Observability：Nodes 为 40/50、LLM Calls 为 19/20；LLM/tool error、observed retry 均为 0；Tool Sessions 为 0，usage coverage 为 0.0。
- 完整性：replay misses 与 run_id mismatches 均为空，20 个 run_id 全部唯一，项目 Git 状态无输出。
- 结果解释：两个预期 degraded case 仍返回 success；fast 有 3 个 Validator failure，agent 有 1 个 budget_limit 和 3 个 Validator failure。总耗时几乎全部来自 LLM，执行模块不在 smoke 规划链上，本批不声称质量或性能提升。
- 风险：本批只拆分当前 Mock 生命周期；真实外部动作仍必须另行设计用户确认、服务端快照、幂等键、权限和审计，不能把当前 fallback 描述为自动补偿事务。
- 下一步：审计剩余职责并决定 P2.3 下一批边界，不在关闭文档中追加代码。
- 是否已在 Linux 服务器验证：是，由王明阳确认 12/105/162/63、smoke、完整性和仓库清洁均符合预期。
- 对应 Git 提交：`93add34 refactor(smart-horse): extract mock execution runtime`；阶段关闭文档提交见 Git 历史；禁止 Codex push。

### 2026-07-30：P2.3 第六批 Prompt 契约层 Windows/Linux 完成

- 经办人：王明阳、Codex
- 当前阶段：P2.3 Batch 6，已关闭
- 本次目标：把声明式 system prompt 和纯动态 query builder 迁出主 Planner，同时保持模型指令、工具协议、调用路径和外部行为不变。
- 完成内容：新增 `planner_prompts.py`，承载五组 system prompt 与两个纯 builder；主模块保留常量别名和两个私有兼容包装。
- 文件变化：主 Planner 2520 → 2106 行；新增 `planner_prompts.py` 546 行和 `test_planner_prompts.py` 12 项。
- 修改边界：未迁移 effectful venue/restaurant 搜索、intent LLM 算法、执行、方案解析或 planning fallback；未修改 Prompt 内容、API、SSE、State、节点、Trace、degraded、Validator、前端或数据库。
- 等价性验证：迁移前后五组 system prompt 与两组代表性 query 的长度和 SHA-256 一致；主模块别名和薄包装有直接测试。
- Windows 验证：Prompt 直接 12 项、Planner 定向 93 项、完整后端 unittest 150 项、AST 61 个文件和 `git diff --check` 通过；没有调用外部服务。
- Linux 验证：Planner 定向 93 项、完整后端 unittest 150 项和 AST 61 个文件通过；fast/agent smoke 各 10 次，success 均为 1.0、acceptance 为 0.40/0.50，P50 为 30227.15/71826.744 ms，P95 为 43659.344/112622.49 ms。
- Metric Rates：expected status 均为 0.8，hard constraints/budget/grounding 均为 1.0，timeline 为 0.9/1.0，Validator 为 0.0/0.1。
- Observability：Nodes 为 40/50、LLM Calls 为 19/20；LLM/tool error、observed retry 均为 0；Tool Sessions 为 0，usage coverage 为 0.0。
- 完整性：replay misses 与 run_id mismatches 均为空，20 个 run_id 全部唯一，项目 Git 状态无输出。
- 结果解释：两个预期 degraded case 仍返回 success；fast/agent 分别有 4/3 个 Validator failure，acceptance 为 0.40/0.50。总耗时几乎全部来自 LLM，不能把质量或延迟变化归因于 Prompt 模块化。
- 风险：Prompt 是模型协议，后续若有意修改文案或 Schema，必须显式更新契约测试并单独评测，不能混入物理拆分。
- 下一步：先审计第七批候选边界并完成修改前教学、六问和工程方案确认，不直接编码。
- 是否已在 Linux 服务器验证：是，由王明阳确认上述测试、报告与仓库状态通过。
- 对应 Git 提交：`9d2ac2d refactor(smart-horse): extract planner prompt contracts`；阶段关闭文档提交见 Git 历史；禁止 Codex push。

### 2026-07-30：P2.3 第五批 grounding 与 quality 拆分 Windows/Linux 完成

- 经办人：王明阳、Codex
- 当前阶段：P2.3 Batch 5，已关闭
- 本次目标：把 agent 真实 POI grounding 与共享质量后处理迁出主 Planner，同时保持算法、节点编排和外部行为不变。
- 完成内容：新增 `PlannerGroundingServices`、请求无状态 `PlannerGroundingRuntime` 和纯质量规则模块；主类保留 10 个原私有兼容入口。
- 文件变化：主 Planner 3052 → 2520 行；新增 `planner_grounding.py` 448 行、`planner_quality.py` 874 行、grounding 测试 10 项和 quality 测试 11 项。
- 修改边界：未修改 API、SSE、State、节点顺序、Prompt、执行、fallback、degraded、Validator 判定规则、Repair、前端或数据库。
- Windows 验证：新增 21 项、Planner 定向 81 项、完整后端 unittest 138 项、AST 59 个文件和 `git diff --check` 通过；没有调用外部服务。
- 结构验证：两个新模块均不反向导入主 Planner；Services 不可变，Runtime 不保存请求级状态；主类包装和动态高德工厂捕获有直接测试。
- Linux 验证：定向 81 项、完整后端 unittest 138 项和 AST 59 个文件通过；fast/agent smoke 各 10 次，success 均为 1.0、acceptance 均为 0.50，P50 为 41291.895/85250.383 ms，P95 为 54896.966/92111.228 ms。
- Metric Rates：expected status 均为 0.8，hard constraints/budget/grounding 均为 1.0，timeline 为 0.9/1.0，Validator 为 0.1/0.2。
- Observability：Nodes 为 40/50、LLM Calls 为 19/20；LLM/tool error、observed retry 均为 0；Tool Sessions 为 0，usage coverage 为 0.0。
- 完整性检查：replay misses 与 run_id mismatches 均为空，20 个 run_id 全部唯一，最终 `git status --short -- apps/smart-horse` 无输出。
- 结果解释：两种模式各有 2 个 expected_status 和 3 个 validator failure；acceptance 为 0.50/0.50，处于既有波动区间，耗时主要来自 LLM，不能归因于模块拆分。
- 风险：`planner_quality.py` 仍有 874 行，但职责限定为确定性质量规则；当前 Validator 仍是 validate-only，8 个 expected degraded case 未修复。
- 下一步：审计第六批的单一内聚边界，不在关闭提交中追加代码。
- 是否已在 Linux 服务器验证：是，由王明阳确认 81/138/59、smoke、完整性和仓库清洁均符合预期。
- 对应 Git 提交：实现提交 `aed3d92`；第五批关闭文档为本次提交（见 Git 历史）；禁止 Codex push。

### 2026-07-29：P2.3 第四批 fast 规划领域模块 Windows/Linux 完成

- 经办人：王明阳、Codex
- 当前阶段：P2.3 Batch 4
- 本次目标：把 fast generation 内部的候选选择和确定性方案构造迁出主 Planner，同时保持节点编排、外部行为和质量算法不变。
- 完成内容：新增 `FastPlannerHost`、frozen/slotted `FastPlannerServices`、请求无状态 `FastPlannerRuntime` 和 12 项直接测试；主类保留原私有兼容包装。
- 文件变化：主 Planner 3468 → 3052 行；新增 `fast_planner.py` 和 `test_fast_planner.py`。
- 修改边界：未迁移 intent/context、Prompt、agent grounding/Validator、执行或 fallback；未修改 degraded、Repair、API、前端和数据库。
- Windows 验证：定向 60 项、完整后端 unittest 117 项、AST 55 个文件和 `git diff --check` 通过；没有调用外部服务。
- Linux 验证：定向 60 项、完整后端 unittest 117 项和 AST 55 个文件通过；fast/agent smoke 各 10 次，success 均为 1.0、acceptance 均为 0.60，P50 为 32849.448/77003.61 ms，P95 为 57279.556/101794.219 ms。
- Metric Rates：expected status 均为 0.8，hard constraints/budget/grounding 均为 1.0，timeline 为 0.9/1.0，Validator 均为 0.2。
- Observability：Nodes 为 40/50、LLM Calls 为 19/20；LLM/tool error、observed retry 均为 0；Tool Sessions 为 0，usage coverage 为 0.0。
- 完整性检查：replay misses 与 run_id mismatches 均为空，20 个 run_id 全部唯一，最终 `git status --short -- apps/smart-horse` 无输出。
- 结果解释：两种模式各有 2 个 expected_status 和 2 个 validator failure；acceptance 和延迟变化来自 LLM/Validator 波动，不能归因于模块拆分。
- 风险：主 Planner 仍有 3052 行，剩余 intent/context、Prompt、agent 后处理和执行/fallback 不能一次性迁入同一新模块。
- 下一步：先审计第五批内聚边界，不在关闭提交中追加代码。
- 是否已在 Linux 服务器验证：是，由王明阳确认 60/117/55、smoke、完整性和仓库清洁均符合预期。
- 对应 Git 提交：实现提交 `b0cef7b`；第四批关闭文档提交待创建；禁止 Codex push。

### 2026-07-29：P2.3 第三批辅助能力拆分 Windows/Linux 完成

- 经办人：王明阳、Codex
- 当前阶段：P2.3 Batch 3
- 本次目标：把无状态输入/JSON/时间解析与 POI/硬需求规则迁出主 Planner，并为既有规则建立直接测试。
- 完成内容：新增 `planner_parsing.py`、`planner_poi_rules.py` 和 `test_planner_support.py`；主模块显式重导出原名称；Services 捕获迁移后别名；两个新模块不反向导入主 Planner。
- 文件变化：主 Planner 4049 → 3468 行；解析模块 387 行；POI 规则模块 419 行；新增测试文件 301 行、17 项用例。
- 修改边界：未移动 Trace/observability、Prompt、intent/context/fast/grounding/Validator 领域算法、执行或 fallback；未修改 degraded、Repair、API、前端和数据库。
- Windows 验证：新增规则 17 项、定向 47 项、完整后端 unittest 105 项、AST 53 个文件和 `git diff --check` 通过；没有调用外部服务。
- Linux 验证：定向 47 项、完整后端 unittest 105 项和 AST 53 个文件通过；fast/agent smoke 各 10 次，success 均为 1.0、acceptance 均为 0.50，P50 为 29822.996/66084.224 ms，P95 为 41739.271/89446.879 ms。
- Metric Rates：expected status 均为 0.8，hard constraints/budget/grounding 均为 1.0，timeline 为 0.9/1.0，Validator 均为 0.1。
- Observability：Nodes 为 40/50、LLM Calls 为 19/20；LLM/tool error、observed retry 均为 0；Tool Sessions 为 0，usage coverage 为 0.0。
- 完整性检查：replay misses 与 run_id mismatches 均为空，20 个 run_id 全部唯一，最终 `git status --short -- apps/smart-horse` 无输出。
- 结果解释：两种模式各有 2 个 expected_status 和 3 个 validator failure；总 P50/P95 几乎等于 LLM 耗时，速度变化不能归因于辅助模块拆分。
- 风险：主模块通过兼容别名继续暴露内部函数；核心规划算法仍集中；总行数因格式化模块和直接测试增加；未使用的 `_hard_requirement_covered` 被保留而未删除。
- 下一步：先设计第四批核心规划边界，不在关闭提交中追加代码。
- 是否已在 Linux 服务器验证：是，由王明阳确认 47/105/53、smoke、完整性和仓库清洁均符合预期。
- 对应 Git 提交：实现提交 `e73758e`；第三批关闭文档提交待创建；禁止 Codex push。

### 2026-07-29：P2.3 第二批前半段节点物理拆分 Windows/Linux 完成

- 经办人：王明阳、Codex
- 当前阶段：P2.3 Batch 2
- 本次目标：把输入准备、意图解析和上下文收集的真实实现迁入节点模块，同时避免 Runtime 构造参数失控。
- 完成内容：新增 frozen/slotted PlannerNodeServices；扩展 PlannerNodeHost；迁出 prepare/intent/context；主类保留薄包装；每次创建 Runtime 时动态捕获当前辅助函数和服务工厂。
- 文件变化：主 Planner 4250 → 4049 行；`planner_nodes.py` 342 → 665 行；没有新增空占位模块。
- 修改边界：未移动解析辅助函数本身、Prompt、fast/grounding/Validator 领域算法、执行或 fallback；未修改 degraded、Repair、Trace、API、前端和数据库。
- Windows 验证：定向 30 项、完整后端 unittest 88 项、AST 50 个文件和 `git diff --check` 通过；没有调用外部服务。
- Linux 验证：定向 30 项、完整后端 unittest 88 项和 AST 50 个文件通过；fast/agent smoke 各 10 次，success 均为 1.0、acceptance 均为 0.50，P50 为 33162.072/83711.771 ms，P95 为 51993.681/91454.436 ms。
- Metric Rates：expected status 均为 0.8，hard constraints/budget/grounding 均为 1.0，timeline 为 0.9/1.0，Validator 均为 0.2。
- Observability：Nodes 为 40/50、LLM Calls 为 19/20；LLM/tool error、observed retry 均为 0；Tool Sessions 为 0，usage coverage 为 0.0。
- 完整性检查：replay misses 与 run_id mismatches 均为空，20 个 run_id 全部唯一，最终 `git status --short -- apps/smart-horse` 无输出。
- 结果解释：两种模式各有 2 个 expected_status 和 3 个 validator acceptance failure；P95 LLM 几乎等于总 P95，延迟变化不能归因于模块拆分。
- 风险：Host/Services 仍连接主文件辅助函数和私有算法；兼容包装尚未移除；主文件仍有 4049 行；节点模块需保持编排内聚，不能继续吸收所有领域算法。
- 下一步：先审计剩余职责并设计第三批候选边界，不在关闭提交中追加代码。
- 是否已在 Linux 服务器验证：是，由王明阳确认 30/88/50、smoke、完整性和仓库清洁均符合预期。
- 对应 Git 提交：实现提交 `9fde877`；第二批关闭文档提交 `e233c71`；禁止 Codex push。

### 2026-07-29：P2.3 第一批 Planner 物理拆分 Windows/Linux 完成

- 经办人：王明阳、Codex
- 当前阶段：P2.3 Batch 1
- 本次目标：把已稳定的后半段节点实现物理迁出大型 Planner，同时保持兼容入口和全部行为。
- 完成内容：新增 PlannerNodeHost Protocol、PlannerNodeRuntime 和独立节点模块；迁出 generation/grounding/validation；主类保留薄包装；新增无反向导入和无请求状态测试。
- 文件变化：主 Planner 4428 → 4250 行；新增 `planner_nodes.py` 342 行；没有创建空占位模块。
- 修改边界：未迁前半段节点、fast/grounding/Validator 领域算法、Prompt、解析或执行；未修改 degraded、Repair、Trace、API、前端和数据库。
- Windows 验证：定向 28 项、完整后端 unittest 86 项、AST 50 个文件和 `git diff --check` 通过；没有调用外部服务。
- Linux 验证：定向 28 项、完整后端 unittest 86 项和 AST 50 个文件通过；fast/agent smoke 各 10 次，success 均为 1.0、acceptance 为 0.40/0.50，P50 为 32015.909/73383.217 ms，P95 为 34782.549/90337.036 ms。
- Observability：Nodes 为 40/50、LLM Calls 为 19/20；LLM/tool error、observed retry 均为 0；Tool Sessions 为 0，usage coverage 为 0.0。
- 完整性检查：replay misses 与 run_id mismatches 均为空，20 个 run_id 全部唯一，最终 `git status --short -- apps/smart-horse` 无输出。
- 结果解释：expected status 均为 0.8；fast/agent Validator rate 为 0.0/0.2，agent 另有一个 budget_limit。Acceptance 波动不归因于模块拆分。
- 风险：Protocol 仍依赖主类若干私有能力；兼容包装尚未移除；大文件仍有 4250 行；patch 路径与 traceback 已跨模块。
- 下一步：先完成第二批前半段节点与解析辅助依赖的知识讲解和工程方案，不在关闭提交中追加代码。
- 是否已在 Linux 服务器验证：是，由王明阳提供测试、smoke、完整性和仓库清洁结论。
- 对应 Git 提交：实现提交 `b1ba72c`；第一批关闭文档提交 `1dd0f95`；禁止 Codex push。

### 2026-07-29：P2.2 Planner 后半段逻辑节点 Windows/Linux 完成

- 经办人：王明阳、Codex
- 当前阶段：P2.2
- 本次目标：在不改变规划质量行为的前提下，把生成、agent grounding 和 Validator 变为类型化、可测试、可定位的逻辑节点。
- 完成内容：新增三类后半段产物；扩展节点依赖；提取 plan generation、agent POI grounding 和 validation；State 保存深拷贝阶段快照；fast 不执行虚构 grounding。
- 修改边界：未修复 expected degraded；未实现 Repair、LLM 语义质检、Gateway、LangGraph；未修改算法、Trace span、前端、数据库和外部工具。
- Windows 验证：定向 26 项、完整后端 unittest 84 项、AST 49 个文件和 `git diff --check` 通过；没有调用 Qwen、高德、MCP 或 Neo4j。
- Linux 验证：定向 26 项、完整后端 unittest 84 项和 AST 49 个文件通过；fast/agent smoke 各 10 次，success 均为 1.0、acceptance 为 0.50/0.40，P50 为 28930.551/67013.337 ms，P95 为 34995.718/98821.761 ms。
- Observability：fast/agent 节点数为 40/50、LLM 调用为 19/20；LLM/tool error、observed retry 均为 0；Tool Sessions 为 0，usage coverage 为 0.0。
- 完整性检查：replay misses 与 run_id mismatches 均为空，20 个 run_id 全部唯一，最终 `git status --short -- apps/smart-horse` 无输出。
- 结果解释：expected status 均为 0.8，两个预期 degraded case 仍返回 success；Validator rate 为 0.1/0.0。P95 LLM 几乎等于总 P95，主要延迟仍来自模型调用。
- 行为保护：fast 顺序为 intent/context/generation/validation；agent 额外执行 poi_grounding；SSE progress、fallback/degraded、现有 observed operation 名称和响应结构保持。
- 风险：阶段快照增加请求内存；Planner 仍为大型单文件；Validator 仍 validate-only；没有 checkpoint、取消、deadline 或持久化。
- 下一步：先完成 P2.3 大文件物理拆分的知识讲解、六问和工程方案，不在 P2.2 关闭提交中追加代码。
- 是否已在 Linux 服务器验证：是，由王明阳提供测试、smoke、完整性和仓库清洁结论。
- 对应 Git 提交：实现提交 `daba720`；阶段关闭文档提交待创建；禁止 Codex push。

### 2026-07-28：P2.1 首批 Planner 节点边界 Windows/Linux 完成

- 经办人：王明阳、Codex
- 当前阶段：P2.1
- 本次目标：在不改变 fast/agent 外部行为的前提下，让 State 真正进入 Planner，并建立首批可测试的逻辑节点边界。
- 完成内容：新增 PreparedPlanningInput、IntentArtifacts、PlanningContextArtifacts；State 记录 active/completed node；Harness 显式传 State；Planner 拆出输入准备、意图解析和上下文采集方法。
- 修改边界：未物理拆分 Planner 文件；未修改方案生成、POI grounding、Validator、API Schema、前端、数据库和外部工具；未修复 8 个 expected degraded case；未实现 Repair、Gateway、LangGraph、checkpoint。
- Windows 验证：定向 20 项、完整后端 unittest 79 项、AST 49 个文件通过；没有调用 Qwen、高德、MCP 或 Neo4j。
- Linux 验证：定向 21 项、完整后端 unittest 79 项和 AST 49 个文件通过；fast/agent smoke 各 10 次，success 均为 1.0、acceptance 为 0.40/0.50，P50 为 33489.845/69570.464 ms，P95 为 45146.415/139031.834 ms。
- Observability：fast/agent 节点数为 40/50、LLM 调用为 19/20；LLM/tool error、observed retry 均为 0；Tool Sessions 为 0，usage coverage 为 0.0。
- 完整性检查：replay misses 与 run_id mismatches 均为空，20 个 run_id 全部唯一，最终 `git status --short -- apps/smart-horse` 无输出。
- 结果解释：expected status 均为 0.8，两个预期 degraded case 仍返回 success；Validator rate 为 0.0/0.1，导致 acceptance 比 P2.0 单次 smoke 各低 0.1。agent P95 LLM 为 139028.516 ms，几乎等于总 P95，尾延迟来自模型而不是 State/Harness。
- 行为保护：fast/agent 分支、progress callback、记忆先读后写、fallback/degraded 和异常传播路径保持；节点异常时 State 保留 active_node 便于定位。
- 风险：Planner 仍是大型单文件；生成、grounding 和 Validator 产物尚未状态化；State 只在进程内，不支持持久化恢复；Linux 与真实 Qwen smoke 尚未验证。
- 下一步：单独完成下一阶段知识讲解、六问和工程方案，不在 P2.1 关闭提交中追加代码。
- 是否已在 Linux 服务器验证：是，由王明阳提供测试、smoke、完整性和仓库清洁结论。
- 对应 Git 提交：实现提交 `66c05db`；阶段关闭文档提交待创建；禁止 Codex push。

### 2026-07-28：P2.0 State/Harness Windows/Linux 完成

- 经办人：王明阳、Codex
- 当前阶段：P2.0
- 本次目标：在不改变 Planner 行为的前提下，为一次规划建立类型化运行状态和轻量调用接缝。
- 完成内容：新增 AgentRunState、兼容 execution mode 解析、显式生命周期与终态约束；新增 PlannerHarness；非流式 API、SSE 和 EvaluationRunner 以同一 State 终态分类结果。
- 修改边界：未修改 Planner 算法、前端、数据库、Trace 节点计数或外部工具；未修复 8 个 expected degraded case；未实现 Validator-Repair、Tool Gateway 或 LangGraph。
- Windows 验证：State/Harness 新增 9 项测试、关键兼容组合 15 项、完整后端 unittest 73 项、48 个 Python 文件 AST 和 `git diff --check` 通过；没有调用 Qwen、高德或 MCP。
- 计划与实际差异：按方案不增加 Harness span，以保持 P1.2 节点统计口径；API 和 Runner 不再二次解析 fallback，而是消费 Harness 写入的 State 终态。
- 风险：State 目前只覆盖运行身份、输入快照、模式、生命周期和最终结果，尚未承载意图、上下文、候选、Validator 等节点产物；没有 checkpoint、恢复或跨进程持久化。
- Linux 验证：定向测试 24 项、完整后端 73 项和 AST 48 个文件通过；fast/agent smoke 各 10 次，success 均为 1.0、acceptance 为 0.50/0.60，P50 为 32073.821/69901.061 ms，P95 为 36464.897/84797.615 ms。
- 完整性检查：节点数 40/50、LLM 调用 19/20、LLM/tool error 均为 0；replay misses 与 run_id mismatches 均为空，20 个 run_id 全部唯一；最终 `git status --short -- apps/smart-horse` 无输出。
- 下一步：P2.1 编码前先完成首批节点边界教学、六问和工程方案确认，不在阶段关闭提交中追加业务修改。
- 是否已在 Linux 服务器验证：是，由王明阳提供真实测试、smoke 报告和仓库清洁结论。
- 对应 Git 提交：实现提交 `6336832`；阶段关闭文档提交待确认。

### 2026-07-27：P1.2 细粒度可观测性 Windows/Linux 完成

- 经办人：王明阳、Codex
- 当前阶段：P1
- 本次目标：把已有请求级 run_id 扩展为可聚合的节点、LLM 和项目边界工具会话观测，同时保持 Planner 行为不变。
- 完成内容：父子 span；ContextVar 绑定；手工线程池 Trace 传播；节点/LLM/工具会话计时；provider/model/purpose 元数据；完整 usage 才汇总 token/cost；可观测重试；评测 JSON/Markdown Observability 聚合。
- 修改边界：未实现 AgentRunState、Tool Gateway、Validator-Repair；未修复 8 个 degraded case；未修改前端、数据库、Neo4j 或 Mock 执行。
- Windows 验证：15 项 P1.2 定向测试、64 项完整后端 unittest、47 个后端 Python 文件 AST 通过。
- Linux 验证：15 项定向与 64 项完整测试通过；fast/agent smoke 各 10 次完成，success 均为 1.0，acceptance 为 0.50/0.60，P50 为 30623.799/72029.18 ms，P95 为 40553.391/80773.491 ms。
- Observability：fast 为 40 nodes、19 LLM calls；agent 为 50 nodes、20 LLM calls；LLM errors 和 observed retries 均为 0。固定回放替换上下文收集入口，所以两者 Tool Sessions 均为 0；provider/model/purpose 正确记录为 auto、qwen3.7-max 和对应调用目的。
- 完整性检查：fast/agent 均为 replay misses 空列表、run_id mismatches 空列表；Qwen usage_reported=false，因此 usage coverage 为 0.0、token/cost 为 null；最终 git status --short -- apps/smart-horse 无输出。
- 计划与实际差异：原计划称工具调用数，实际只能可靠观测项目边界工具会话，因此字段命名为 tool_session_count；HelloAgents 内部调用明确保持 opaque。增加并发双 Trace 隔离和部分 usage 保持 null 的回归测试。
- 风险：SimpleAgent 响应若不提供完整 usage，token/cost 仍为 null；observed_retries 只统计代码边界能观察到的重试；当前 Trace 是进程内事件，不是持久化分布式追踪。
- 下一步：进入 P2 修改前知识讲解、六问草案与 AgentRunState 工程方案，确认前不编码。
- 是否已在 Linux 服务器验证：是，由王明阳提供真实测试、报告与仓库清洁结果。
- 对应 Git 提交：实现提交 941ef18；阶段关闭文档提交待确认。

### 2026-07-27：P1.1b 50-case 与可观察 Runner Windows/Linux 完成

- 经办人：王明阳、Codex
- 当前阶段：P1
- 本次目标：扩充评测覆盖，并让长时间串行 Qwen 评测可见、可分层、可按标签分析。
- 完成内容：baseline_v2 50 cases；10-case smoke；8 fixtures/5 地区；42 个预期成功与 8 个预期降级；smoke/full；START/STEP/DONE、耗时与 ETA；tag slices。
- 修改边界：未修改 Planner、Validator、前端、SQLite、Neo4j 或 Mock 执行；未新增多进程，评测 case 串行，Planner 内部既有并行保持不变。
- Windows 验证：29 项 evaluation 定向测试、56 项完整后端 unittest、7 个 Python 文件 AST、2 个 JSON、CLI --help 和 git diff --check 通过。
- 计划与实际差异：按用户要求增加运行进度；讨论多进程后最终选择评测层单 case 串行，因此没有实现 worker 参数。
- Linux 验证：56 项完整后端 unittest 通过；smoke 20 次完成；full fast/agent 各 50 次完成；全部报告 replay.misses=[]；最终 git status --short -- apps/smart-horse 无输出。
- Linux full 基线：fast acceptance 0.62、P50/P95 27330.831/40761.159 ms；agent acceptance 0.74、P50/P95 67969.056/84649.534 ms；两者 success 均为 1.0、degraded/error 均为 0.0。
- 失败归因：fast 19 个 case 未通过；agent 13 个 case 未通过；两种模式共同把 8 个预期 degraded case 返回 success，agent 另有 5 个 Validator 失败。单次结果不能证明统计稳定提升。
- 诚实边界：fixture 是固定测试数据，不证明 POI 当前营业；LLM 仍会波动；当前仍是 Mock 执行、内存状态 SQLite、可选 Neo4j 投影和 Validate-only。
- 建议的下一步三个任务：失败簇教学与六问；节点/工具/usage 可观测性方案；确认后再实施，不在本阶段追加 Planner 修复。
- 是否已在 Linux 服务器验证：是，由王明阳提供上述真实报告与仓库清洁结果。
- 对应 Git 提交：实现提交 1f9abf2；Linux 基线与阶段关闭文档提交 5396bcd。

### 2026-07-26：P1.1a 指标契约 Windows 与 Linux 完成

- 经办人：王明阳、Codex
- 当前阶段：P1
- 本次目标：在不改变 Planner 行为的前提下，让 acceptance 可配置、失败可解释，并保持 P1.0 数据兼容。
- 完成内容：`required_activity_types`；`require_timeline_feasible`；七类稳定 `acceptance_failures`；expected/budget/grounding/timeline/Validator 分项聚合；Trace 和 Markdown 失败原因摘要。
- 修改文件：`backend/app/evaluation/models.py`、`metrics.py`、`runner.py`、3 个 evaluation 测试文件及三份项目文档。
- Windows 验证：19 项 evaluation 定向测试通过；46 项后端完整 unittest 通过；baseline_v1 加载为 4 cases/1 fixture，新增字段默认值保持旧判定；`git diff --check` 通过。
- Linux 验证：王明阳确认 19 项 evaluation 定向、46 项完整后端测试、baseline_v1 兼容检查和最终 `git status --short -- apps/smart-horse` 均通过。
- Linux fast 报告：4 runs，success 1.0、degraded/error 0.0、acceptance 0.75、P50 42730.57 ms、P95 56537.108 ms；Metric Rates 为 expected/hard/grounding/timeline 1.0、budget 0.75、Validator 0.25；唯一 acceptance failure 为 friends_barbecue/budget_limit；四例 `replay.misses=[]`。
- 计划与实际差异：按计划只完成 P1.1a，没有编写 50-case；额外将失败原因写入 run_completed Trace 和 Markdown 摘要，便于服务器报告直接定位。
- 关键技术决策：结构化活动类型只接受 transport/play/eat/extra；时间线验收按 case opt-in；旧关键词检查保留以兼容 P1.0，后续由 P1.1b 渐进减少对字符串命中的依赖。
- 未完成事项或风险：P1.1b 数据集、多个地区 fixture、距离/证据归属等指标、主观质量和重复运行统计尚未完成；本轮未重跑 agent，且四样本延迟不能作为性能变化结论。
- 建议的下一步三个任务：完成 P1.1b 修改前教学；设计 50-case 分类表与 fixture 矩阵；确认后分批实现 smoke/full suite。
- 是否已在 Linux 服务器验证：是，由王明阳确认上述测试、报告和仓库状态通过。
- 对应 Git 提交：`0ea414b feat(smart-horse): 完善 P1.1a 评测指标契约`；`e222979 fix(smart-horse): 恢复评测 fixture 路径`。

### 2026-07-26：P1.0 Windows 与 Linux 基线完成

- 经办人：王明阳、Codex
- 当前阶段：P1
- 本次目标：建立可以重复运行的 Eval Schema、固定工具回放、fast/agent 指标、run_id 和 Trace 起始基线。
- 完成内容：版本化 Schema；fixture 驱动的确定性本地 POI 搜索；缺失目录/未配置工具 fail-closed；评测专用非持久化记忆；离线 Runner 与 JSON/Markdown 报告；请求级 run_id 和脱敏结构化 Trace。
- 修改文件：P1.0 评测、回放、Trace、API/Planner 接入、测试、fixture、Runner 和三份项目文档；具体代码见 `dc188b2`、`69ca9e6`、`10bbbfa`。
- Windows 验证：最终后端 42 项 unittest 通过；前端 5 文件/38 项 Vitest 通过；`vue-tsc + Vite` 构建通过并转换 48 个模块；baseline JSON 加载和 `git diff --check` 通过。
- Linux 评测：fast 4 runs，success 1.0、degraded 0.0、error 0.0、acceptance 0.75、P50 37523.501 ms、P95 45775.44 ms；agent 4 runs，success 1.0、degraded 0.0、error 0.0、acceptance 1.0、P50 72968.716 ms、P95 93610.386 ms。
- case 结果：agent 的 `family_park_dinner`、`date_movie_dinner`、`friends_barbecue`、`solo_museum_budget` 均为 success，`error_code=None`，`replay.misses=[]`。
- 关键技术决策：回放按 fixture 候选目录执行本地查询，不按完整字符串建立一问一答映射；运行期不硬编码地区，也不允许网络补漏。
- 未完成事项或风险：只有 4 cases；LLM 波动仍存在；token/cost 可能为 `null`；Validator 仍只校验不修复；执行仍为 Mock；SQLite 仍是当前内存状态；Neo4j 仍是可选投影；fast 仍可能调用 LLM；未收到 Linux 最终 `git status` 原始输出。
- 建议的下一步三个任务：扩充到 50-case；补失败/冲突覆盖；完善节点/工具耗时与模型 usage 观测。
- 是否已在 Linux 服务器验证：是，真实 fast/agent 报告由王明阳提供；仓库清洁状态未作结论。
- 对应 Git 提交：`dc188b2 feat(smart-horse): 完成 P1.0 评测与 Trace 基线`、`69ca9e6 fix(smart-horse): 对齐评测 POI 回放契约`、`10bbbfa fix(smart-horse): 改为 fixture 驱动 POI 回放搜索`。

### 2026-07-23：P0.3 Windows 与 Linux 验证完成

- 经办人：王明阳、Codex
- 当前阶段：P0
- 本次目标：收口后端隐私/维护/degraded 暴露边界，并把 1013 → 3306 → 8000 的容器内启动链固化进仓库。
- 完成内容：联系人日志脱敏；维护接口默认关闭、Header 令牌和非空 user_id；通用 fallback 映射为 503/SSE PLAN_DEGRADED；新增 `/ready`；非侵入 setup、生产启动、readiness 轮询和子进程清理；README/环境模板/学习手册更新。
- 修改文件：后端路由、配置、Planner、生产入口、新增 3 个服务模块和 5 个测试文件；前端 API/type/test/package 元数据；8 个 setup/start 脚本与环境模板；README 和项目文档。
- 验证命令与结果：后端 23 个 unittest 通过；前端 5 文件/38 用例通过；`vue-tsc && vite build` 通过，48 模块；4 个 PowerShell 脚本解析通过；本机 `127.0.0.1:18000` 验证 health=healthy、ready=ready、维护接口默认 404。
- 评测指标变化：通用 fallback 正常交付从允许变为 0；三个管理路由默认均不可访问；完整联系人日志回显被回归测试阻断。
- 关键技术决策：管理令牌不是完整认证；SSE 用协议内 error 表达 degraded；readiness 不调用付费外部服务；Linux 默认单 worker。
- Linux 验证结论：王明阳确认 Bash 语法、setup/start、health/readiness、1013 → 3306 → `/api` → 8000、维护边界、degraded 行为、Ctrl+C 子进程清理和最终 Git 工作区检查全部通过；本记录不补写未提供的原始命令输出或日志。
- 未完成事项或风险：执行客户端 plan 信任、完整身份、幂等、SSE 取消和总体 deadline 仍未解决；systemd/Docker Compose、持久卷和多 worker 不属于 P0.3 已完成能力。
- 建议的下一步三个任务：完成 P1.0 修改前教学；确认 Eval Schema 与回放边界；实现 run_id/Trace 和 fast/agent 基线。
- 是否已在 Linux 服务器验证：是，由王明阳确认全部 P0.3 验收项通过。
- 对应 Git 提交：`e709ed2 fix(smart-horse): 完成 P0.3 后端边界与启动基线`。

### 2026-07-23：P0.2b Linux 验证完成

- 王明阳已确认 P0.2b 在 Linux 服务器完成验证；本记录只保存验证结论，不补写未提供的命令输出或日志。
- 对应提交：`c5ae74f fix(smart-horse): 完成 P0.2b 安全与执行状态基线`。
### 2026-07-23：建立学习型协作机制

- 经办人：王明阳、Codex
- 当前阶段：P0
- 本次目标：让后续每次项目更新同时服务于工程质量、知识体系和面试表达，而不是只交付代码。
- 完成内容：新增个人学习手册；区分详细知识讲解与六问学习卡；固定修改前/后教学流程、本地/服务器职责、动手练习和掌握检查。
- 修改文件：`AGENTS.md`、`docs/Agent更新路线.md`、`docs/王明阳项目学习手册.md`。
- 验证命令与结果：三份文档严格 UTF-8、Markdown 本地链接、围栏配对、尾随空格和 Git diff 检查通过；无业务源码变化。
- 评测指标变化：不涉及运行指标；后续每个任务必须留下学习和测试证据。
- 关键技术决策：详细讲解负责“原理和体系”，六问负责“问题压缩和复述”；两者必须分别产出。
- 未完成事项或风险：P0.2a 尚待王明阳在 Linux 服务器运行验证；后续 Agent 必须实际遵守新流程，不能只引用模板。
- 建议的下一步三个任务：P0.2b 修改前教学与六问草案；P0.2b 实现和本地验证；服务器验证后更新学习手册。
- 是否已在 Linux 服务器验证：本次仅文档与协作规范，不需要运行验证。
- 对应 Git 提交：`docs: 建立项目学习手册与学习型协作流程`（提交哈希以 Git 日志为准）。

### 2026-07-22：完成 P0.2a 前端正确性基线

- 经办人：王明阳、Codex
- 当前阶段：P0
- 本次目标：修复会污染记忆和重复调用模型的前端问题，并建立首个可执行测试基线。
- 完成内容：反馈分类否定优先；新增跨 chunk/UTF-8 SSE 解析器；首页规划和结果页重规划统一 API Client；缺失或重复 complete 使用单请求、单完成语义。
- 修改文件：`frontend/package.json`、`frontend/package-lock.json`、`frontend/src/services/api.ts`、`frontend/src/types/index.ts`、`frontend/src/views/Home.vue`、`frontend/src/views/Result.vue`、`frontend/src/utils/*`、相关测试和两份项目文档。
- 验证命令与结果：`npm.cmd test` 为 3 文件/27 用例全部通过；`npm.cmd run build` 通过；`npm audit` 已记录但未自动修复。
- 评测指标变化：关闭 P0-FE-01、P0-FE-02 两项风险；单测证明无 complete 时 fetch 只调用 1 次。
- 关键技术决策：当前后端采用单行 JSON SSE，前端用流式 TextDecoder + 行 buffer；解析失败显式报错，不用第二次规划掩盖错误。
- 未完成事项或风险：地图 HTML 注入、批量执行错误状态、可选动作策略、剩余页面内 fetch；生产依赖仍有 8 项 audit 风险。
- 建议的下一步三个任务：P0.2b 前端安全与执行状态；P0.3 后端边界和部署；P1.0 Agent 评测 Schema 与回放。
- 是否已在 Linux 服务器验证：否；仅在 Windows D 盘完成单元测试和生产构建，待王明阳推送后服务器验证。
- 对应 Git 提交：`8d418e0 fix(frontend): 修复反馈分类与 SSE 流处理`。

### 2026-07-22：完成 P0.1 现状与启动基线审计

- 经办人：王明阳、Codex
- 当前阶段：P0
- 本次目标：在结构性修改前还原项目真实架构、启动方式、核心链路、能力边界和高优先级风险。
- 完成内容：完成前后端、Agent、MCP、记忆、算法、Mock 执行和部署静态审计；还原 fast/agent 链路；记录用户已验证的服务器端口链。
- 修改文件：`AGENTS.md`、`docs/项目现状与启动基线.md`、`docs/Agent更新路线.md`。
- 验证命令与结果：21 个 Python 文件 AST 解析通过；4 个 PowerShell 脚本语法解析通过；`package.json` JSON 解析通过；未安装依赖、未启动服务、未访问外部 API。
- 评测指标变化：尚未建立评测集，本次不产生效果指标。
- 关键技术决策：采用“SQLite Memory RAG + 可选 Neo4j 图投影”“Validate-only”“Mock 执行 + POI 点位顺序预览”的诚实能力命名。
- 未完成事项或风险：本地运行未验证；前端 P0 正确性/安全问题、后端暴露边界、可复现部署与评测基线尚待实施。
- 建议的下一步三个任务：P0.2 前端正确性与安全基线；P0.3 后端边界与部署固化；P1.0 评测 Schema、工具回放和基线指标。
- 是否已在 Linux 服务器验证：当前代码基线已由王明阳验证可运行；P0.1 文档已同步到 `origin/master`。
- 对应 Git 提交：`d37b505 docs: 完成 P0.1 架构与启动基线审计`。

### 2026-07-22：建立升级路线

- 经办人：王明阳、Codex
- 当前阶段：P0
- 完成内容：明确唯一工作目录、Git/服务器协作模式、目标架构、阶段路线、验收标准和交接机制。
- 服务器验证：当前基线已由王明阳确认可以运行；路线文档已通过提交 `aa998f6` 同步到 `origin/master`。
- 下一步：执行当前进度看板中的三个任务。
## 2026-08-12：P4.2 第三批 Windows/Linux 验证完成

- 当前阶段：P4.2 Agent 结构化证据前移与真实工具链核验。
- 本批目标：关闭真实探针暴露的搜索 Agent 历史共享、无结构证据文本被误判成功，以及 infeasible Shadow 将生产选择数错误归零的问题。
- 已实现：venue/restaurant 每个并发关键词改用短生命周期 `SimpleAgent`，共享 LLM 与 Tool Gateway 但不共享 `_history`；Agent 文本只有在本次调用捕获到 parsed 且非空的 POI 证据时才可进入缓存，否则执行既有高德 REST fallback；有效 fallback 的文本与证据原子缓存，下一次请求以 `process_cache_replay` 回放；无结构证据的失败结果不缓存。
- 可观测性修正：当 greedy infeasible、没有 selection comparison 时，Trace/Evaluation 的 `production_selection_count` 改为 `len(artifacts.production_candidate_ids)`，不再用 0 掩盖实际 production grounding；真实探针新增脱敏 requirement/candidate category counts。
- 生产边界：未修改 Prompt、API、前端、数据库、acceptance、Validator、grounding、greedy 求解规则或 production solver；greedy 继续只做 Shadow。
- Windows 证据：定向 53 项、完整后端 390 项、backend Python AST 105 文件通过；未调用真实 Qwen、高德或 MCP。
- Linux 真实探针：两轮 success、五节点完成、无 error event，evidence 均为 AVAILABLE；venue attempt/parsed/candidate 为 2/2/28，restaurant 为 1/1/8。首轮来源 `amap_mcp_same_call=1`、`amap_rest_existing_fallback=2`，第二轮 `process_cache_replay=3`，证明无证据 Agent 文本被 REST 补齐且三份复合缓存均可回放。
- Linux Shadow：两轮 requirement 均为 venue=1/restaurant=1，candidate 均为 venue=28/restaurant=8，solve status 均 feasible、无 violation；production/shadow selection 均为 2，但 overlap=0、comparison=`DISJOINT_SELECTIONS`。因此证据完整性与求解可行性已经成立，生产选择合理性和 Solver 优劣尚未成立。
- Linux fixed replay：fast/agent 各 10 次全部 success，acceptance 均 0.70；Nodes 40/50、LLM Calls 19/20，无 LLM/tool error 或 retry；fast/agent Shadow evaluation rate 均 1.0，feasible rate 为 0.7/0.6，comparable 为 7/6，match rate 均 0。replay misses/run_id mismatches 为空，20 个 run_id 唯一。
- 下一步：P4.2 第四批应对真实 Agent 的 `DISJOINT_SELECTIONS` 做身份安全的 case-level 归因，区分 production Grounding 选择、Context 候选目录、需求顺序和缺失距离；在证明哪一侧更合理前不得切换 production solver。
### P4.2 第四批 Windows Completion Handoff

P4.2 第四批已完成 Windows 编码和本地验证，Linux 真实 Agent 验证尚待王明阳执行。第三批的 `DISJOINT_SELECTIONS` 只能说明 production 与 Shadow 最终 provider ID 没有重叠，不能区分“双方在同一个候选目录选择不同地点”与“Production Grounding 重新搜索了 Context 目录之外的地点”。源码审计确认 Agent Shadow 使用生成前的 Context candidate catalog，而 production Grounding 根据 LLM 时间线重新构造关键词并调用既有高德 REST 搜索；主链当前没有调用已有的 `lock_plan_locations_to_candidates()`。

本批新增纯确定性、身份安全的 selection attribution。它以内存中的 provider ID 做目录成员判断，但只保存和输出稳定代码、数量、类别计数与类别序列布尔值：`PRODUCTION_SELECTIONS_EMPTY`、`PRODUCTION_ALL_IN_CONTEXT_CATALOG`、`PRODUCTION_PARTIALLY_IN_CONTEXT_CATALOG`、`PRODUCTION_OUTSIDE_CONTEXT_CATALOG`，以及 production 目录内/外数量、双方 venue/restaurant 类别计数和 `category_sequence_matches`。原有 selection comparison 继续回答“最终选择是否重合”，新 attribution 回答“双方是否在同一候选目录、行程类别骨架是否一致”；两者不互相替代。

新诊断已接入请求级 `ConstraintShadowArtifacts`、非 span Trace、Evaluation 安全投影与聚合、case-level stability 语义签名、Markdown Shadow code 表和真实 Agent probe。输出不包含 POI ID、名称、地址、坐标、需求关键词或内部日志。Shadow policy 保持 `fast-shadow-v2` / `agent-shadow-v1`，因为本批没有改变 adapter、greedy、production Grounding 或任何选择规则。API/SSE、Prompt、前端、数据库、Validator、acceptance 和 expected degraded 均未改变。

Windows 扩展定向 77 项、完整后端 397 项、backend Python AST 107 文件通过；外部 Qwen、高德和 MCP 调用为 0。Linux 应复跑回归、20 次 fixed-replay smoke 和真实双运行 probe，至少验证 attribution code 非空且两轮稳定、`production_catalog_member_count + production_outside_catalog_count == production_selection_count`、类别计数守恒、第二轮保留 `process_cache_replay`、输出身份脱敏且无 replay miss/run-id mismatch。真实结果出来前不得预判 production 是否全部位于 Context 目录外，也不得切换 production solver。
### P4.2 第五批 Windows Handoff：结构化行程要求前移（2026-08-12）

第四批 Linux 真实 Agent 已排除“候选目录不同”这一首要假设：两轮 Production 均有 3 个选择且全部位于 Context catalog，目录外为 0；但 Shadow 只有 1 个 venue requirement/selection，而 Production 类别是 venue、venue、restaurant。第五批因此没有调整 greedy 权重，也没有统一或重复搜索候选池，而是修复 Probe 原话在 Intent 到 PlanningProblem 之间丢失行程结构的问题。

确定性有序硬行程现在识别“公园散步”为 `venue/公园`，识别早餐、午餐、晚餐、吃饭、用餐、餐厅为 `restaurant/空关键词`。空关键词是类别契约，不是未知值或伪造菜系；如果同一请求出现明确烧烤、火锅等餐饮硬关键词，通用餐饮槽位会被具体关键词细化，不会产生两个重复 restaurant requirement。规则同时排除“不去公园、不吃火锅、不要安排晚餐”等明确否定表达，并把公园同步为活动硬关键词和搜索偏好。

category-only requirement 已通过 Prompt、PlanningProblem adapter、fast hard-trip 保护、timeline annotation/trim 和 Validator；缺少通用餐饮时会显示“餐饮节点”，不会输出空错误文案。选择归因在旧 `category_sequence_matches` 之外新增类别关系代码，复用严格有序比较模型，区分 exact、same-set different-order、双方 subsequence、partial overlap、disjoint 和 not comparable。该字段已进入 Trace、Evaluation 投影与聚合、case stability、Markdown code table 和真实 Probe，仍只保存类别与计数，不保存 POI ID、名称、地址或坐标。

Windows 通过 84 项第五批定向、70 项扩展回归、408 项完整后端 unittest 和 104 个 `app + tests + probe` AST，`git diff --check` 通过；未调用 Qwen、高德或外部 MCP。Production Planner、Grounding 选点、greedy 策略、API/SSE、前端、数据库和 acceptance 未切换。Linux 应复跑完整后端、smoke 完整性和真实 Agent 双运行，重点验收 requirement categories 为 venue+restaurant、candidate categories 非空、solve feasible、selection count 为 2，以及类别关系为 `SHADOW_SUBSEQUENCE_OF_PRODUCTION` 或 `EXACT_MATCH`。真实结果前不得声称需求结构差异已消除。
### P4.2 第五批 Linux 修正 Handoff（2026-08-13）

第五批 fixed-replay smoke 已通过 20 次完整性和新增类别关系字段，但真实双运行未达到原验收：首轮 Context 已获得 AVAILABLE 的 77 个候选，却在 `plan_generation` 达到 `RUN_DEADLINE_EXCEEDED`；第二轮借助四次 cache replay 完成五节点，但 PlanningProblem 为 venue=2/restaurant=1，出现 `UNORDERED_HARD_REQUIREMENTS_APPENDED`，随后以 `UNGROUNDED_CANDIDATE` infeasible。该结果没有被当作“外部波动”忽略，也没有通过增加 240 秒 deadline 或放宽 grounded 规则掩盖。

修正把消息确定性有序 trip 设为明确需求主干。`公园、公园散步、城市公园、逛公园、散步、户外散步、休闲散步` 在已有 `venue/公园` trip 时折叠为一个硬关键词；电影等动作/地点同义表达使用同一纯函数协调。真正不同的有序活动仍分别保留。相同语义同时用于 Intent 前置协调和 PlanningProblem Adapter 防御性去重，避免其他入口绕过；Agent venue 搜索存在 hard keyword 时只查询这些明确硬词，不再额外扩展场景偏好，因此 Probe 的公园需求从最多三次 venue 搜索收敛为一次。

新增两类身份安全诊断。PlanningProblem adaptation 统计 venue/restaurant 的 candidate、grounded、missing provider ID、generic name、invalid coordinates 数量，并按 requirement order/category 统计 matching 与 grounded matching 候选数；State、Trace、Evaluation 和 Probe 只投影这些数量。Probe 同时从既有 span allowlist 汇总 Intent、Context、Plan、Grounding、Validator、LLM 与 `planner.tool.*` 的 call/error/duration，并报告配置 deadline。若 generation 超时尚未产生 Shadow，Probe 会从已完成的 Prepared/Intent/Context 纯适配出同一诊断，不输出消息、POI ID、名称、地址、坐标或异常原文。

Windows 已通过 88 项直接定向、417 项完整后端 unittest、104 个 Python 文件 AST 和 `git diff --check`。测试使用 mock/fake/offline 分支，没有访问 Qwen、高德或外部 MCP。Linux 仍需复跑 fixed-replay smoke 与真实双运行；重点检查 requirement venue=1/restaurant=1、无 unordered append、首轮 venue attempt 收敛、准入计数守恒、每个 requirement 的 grounded matching 数量，以及 timing 能解释首轮是否仍接近 240 秒。只有真实运行完成或形成明确的组件耗时证据后，才能决定是否另开性能批；本修正不切换 production solver。
### P4.3 第一批 Windows Handoff：空间事实与路线分段契约（2026-08-13）

P4.2 已用 Linux 真实 Agent 证明 venue/restaurant 候选具有有效 provider ID、具体名称和坐标，两个 requirement 均有 grounded matching，Shadow feasible 且类别 `EXACT_MATCH`。但旧 `PlanningProblem` 只保存“请求起点到单候选”的直线距离估计，不保存起点/候选坐标，也无法表达“起点→venue→restaurant”的相邻路段；`GreedySolveResult.total_distance_m` 因而不是完整行程的道路总距离。

第一批新增冻结的 `PlanningLocation` 与坐标来源 `request_fact/provider_fact/evaluation_replay`，明确拒绝用 `(0,0)` 代表未知。Adapter 把有效请求起点和候选坐标带入 `PlanningProblem`，继续保留现有直线距离为 `deterministic_estimate`，没有把它伪装成道路事实。新增纯领域 `route_draft`，按 Production/Shadow 的有序选择构建起点到首站及后续相邻站的可执行路段草案，状态区分 `complete/partial/unavailable`；未知起点、坐标缺失或 Production 选择不在 Context catalog 时只减少 ready leg，不猜测地点。

内部草案保留请求级候选身份和坐标，为后续 Tool Gateway 路线执行提供输入；Trace、Evaluation 与真实 Probe 只允许输出 selection/located/expected leg/ready leg/missing endpoint leg 数量、origin availability 和状态，不输出 POI ID、名称、地址或坐标。Shadow policy 仍为 `fast-shadow-v2/agent-shadow-v1`，因为本批没有路线供应商调用、路线距离/时间、排序权重或 Production 行为变化。

Windows 通过 58 项空间/路线/Adapter/Node/Evaluation/Probe 直接测试、41 项 P4 扩展回归、428 项完整后端 unittest、106 个 `app + tests + probe` Python AST 和 `git diff --check`。测试全部为 fake/mock/offline，没有调用 Qwen、高德或外部 MCP。Linux 尚需运行同一契约回归、完整后端、AST 和 20 次 fixed-replay smoke；重点确认 route readiness 字段存在、身份隐私与 replay/run-id 完整性不变、fast/agent policy/status 不变。当前不得宣称已有真实导航、道路距离或路线最优性。

Linux 最终验证已完成。服务器同样通过 58 项直接、41 项扩展、428 项完整后端和 106 文件 AST。20 次 fixed-replay smoke 中 fast/agent 各 10 次均为 success，acceptance 均为 0.70；Nodes 为 40/50、LLM Calls 为 19/20，无 degraded、error、LLM/tool error、Tool Session 或 observed retry。两种模式的 Shadow 均为 10 次 evaluated、0 skipped/failed，feasible rate 均为 0.8，policy 分别为 `fast-shadow-v2` 与 `agent-shadow-v1`。

严格检查得到 `replay_misses=[]`、`run_id_mismatches=[]`、runs=20、unique run_id=20、`privacy_hits=[]`。Production route readiness 在 fast/agent 中均为 partial=9、unavailable=1；Shadow 均为 unavailable=8、partial=2。没有 complete 是 fixed-replay smoke 未提供 `home_location` 的预期结果：第一段起点到首站无法构建，多站选择仍可形成后续相邻路段。JSON/Markdown 报告分别约 805KB/7.2KB，项目运行后 Git 状态无输出，严格脚本输出 `p4_3_batch_1_smoke_validation = OK`。P4.3 第一批正式关闭；下一批才设计少量路线调用、缓存、错误边界与 provider fact，不得把 readiness 当成真实路线。

### P4.3 第二批 Windows Handoff：有界路线事实验证（2026-08-13）

本批在第一批坐标路线草案上新增严格的 provider fact 边界，但不把路线调用放入普通 API/SSE、Planner 节点或 fixed-replay 路径。`AmapService` 新增坐标版步行路线入口，使用固定 MCP 工具 `maps_direction_walking_by_coordinates` 的 `origin/destination` 参数和既有 45 秒原生 timeout；输入拒绝非有限数、越界与 `(0,0)`，响应必须包含第一条 path 的正数 distance/duration，空路径、缺字段、零值或无效数值统一为 `TOOL_INVALID_RESPONSE`，不再制造零距离假事实。

新增类型化 `RouteLegFact/RouteLegOutcome/SelectionRouteAssessment/RouteEvidenceBundle` 和有界 `RouteEvidenceExecutor`。执行器只消费 Production/Shadow 已选相邻路段，不构建候选 N×N 矩阵；默认单次 Probe 最多 4 次 provider call，相同有向坐标与 walking 模式在同轮复用，成功事实进入 10 分钟、128 项容量的进程缓存，timeout/不可用/无效响应不跨轮缓存。只有全部预期路段成功时才在请求内部计算总道路距离和时间；partial/unavailable 不输出误导性总量。Probe 在 Agent 主规划生命周期完成后显式执行该诊断，路线故障不会改写原 success/degraded 状态。Trace/Evaluation/Probe 安全投影只保留状态、路段计数、来源计数、错误码计数、预算和调用数，不输出地点身份、地址、坐标、路线详情或精确距离/时间。

Windows 已通过路线/Gateway/Amap/Probe/State/Evaluation/Planner 直接 88 项、P4/路线扩展 149 项、完整后端 unittest 437 项、109 个 `app + tests + probe` Python AST 和 `git diff --check`。Windows 测试全部使用 fake/mock/offline，没有访问真实 Qwen、高德或 MCP。walking 只是可复现路线基线，本批没有自动交通方式选择、公交/驾车比较、路线排序、Production Solver 接管、API Schema、前端导航或执行。

Linux 最终验证已完成并关闭本批。服务器同样通过直接 88 项、扩展 149 项、完整后端 437 项和 109 文件 AST。20 次 fixed-replay smoke 中 fast/agent 各 10 次全部 success，acceptance 均为 0.70；Shadow 均为 evaluated=10、feasible rate=0.8，policy 保持 `fast-shadow-v2/agent-shadow-v1`，Tool Sessions=0 符合路线诊断只在 Probe 执行的边界。`replay_misses=[]`、`run_id_mismatches=[]`、20 个 run_id 全部唯一，`route_evidence_empty_count=20`、`privacy_hits=[]`，严格脚本输出 `p4_3_batch_2_smoke_validation = OK`。

真实 Agent 双运行均 success 并完成五节点，venue/restaurant 各 8 个候选且全部 grounded，两个 requirement 各有 8 个 grounded matching。两轮 Production/Shadow 都能执行一条站点间 walking 路段；缺少 `home_location` 使起点到首站仍不可构建，因此 route evidence 为 partial。首轮 Production/Shadow 各有一次 `provider_call`，总调用 2、低于预算 4；第二轮两条均为 `process_cache_replay`，provider call 为 0。两轮均无路线失败或预算跳过，严格 live 脚本通过。类别顺序均 `EXACT_MATCH`，具体 POI 仍 `DISJOINT_SELECTIONS`，证明路线事实链路和缓存成立，但不表示两个规划选择相同地点或路线最优。

### P4.3 第三批 Windows Handoff：完整路线质量比较（2026-08-13）

本批为真实 Agent Probe 增加显式可信起点参数。经纬度必须成对、有限、合法且不能是 `(0,0)`，进入请求后标记为 `request_fact`；起点只用于内部构建 `起点→venue→restaurant`，不会进入 Probe 输出。没有显式起点时保持第二批行为，不伪造当前位置。

新增纯领域 `walking-route-quality-v1` 比较器。只有 Production 与 Shadow 路线事实均 complete、预期路段数相同且大于零、类别序列一致、总道路距离和时间均为正数时才可比较；否则返回稳定 not-comparable reason。距离差至少 100 米且相对 Production 至少 5%，时间差至少 60 秒且相对 Production 至少 5%，才构成实质差异。输出分别报告距离/时间的 `SHADOW_BETTER`、`PRODUCTION_BETTER` 或 `WITHIN_TOLERANCE`，并归纳为 Shadow/Production dominates、near equivalent 或 tradeoff。精确总量、差值、比例、地点身份和坐标只留在请求内存，安全投影仅包含版本、状态、原因和定性关系。

本批仍只在显式 Probe 的规划完成后执行路线和比较，不修改普通 API/SSE、Planner 节点、fixed replay、Production 选择、greedy policy、Prompt、Grounding、Validator、acceptance、前端或数据库。Windows 通过 35 项直接测试、143 项 P4/路线扩展回归、447 项完整后端 unittest、111 个 `app + tests + probe` Python AST 和 `git diff --check`；测试均为 fake/mock/offline，没有调用真实 Qwen、高德或 MCP。Linux 尚需验证带可信公开测试起点的真实双运行能够形成双方 complete 路线、首轮 provider 与次轮 cache replay、route quality 可比较且输出无坐标/精确米秒；fixed-replay smoke 仍应保持 route evidence/quality 为空。

### P4.3 第三批 Linux 发现与 Grounding 回执修正（2026-08-13）

Linux 两组独立真实 Probe 都完成 Agent 五节点且 run status 为 success；Shadow 路线均 complete，首轮执行真实 walking provider call，第二轮使用进程缓存。Production 却稳定为 unavailable：三个生产选择中只有一个能归属于 Context catalog，两个是生成后 Grounding 重新搜索得到的目录外 POI，因此只有一个 Production 端点坐标；比较器正确返回 `not_comparable/PRODUCTION_ROUTE_INCOMPLETE`。这证明路线工具和 fail-closed 比较器正常，暴露的是 post-generation Grounding 的 provider 坐标没有进入请求级路线证据链。

Windows 修正新增请求级 `GroundingPlaceReceipt`。它只允许本次既有高德 REST Grounding 最终选中的 `amap:` provider ID、venue/restaurant 类别和 `provider_fact` 坐标；LLM 自带坐标、预先 grounded 项、无 ID、非法坐标和未知类别都不能生成回执。回执随 `GroundingArtifacts` 传入 Shadow 诊断，只补充同 ID 的 Production route endpoint；Context catalog、PlanningProblem candidates、Shadow route、selection attribution、greedy 输入和生产方案都不改变。安全投影只新增 `supplemental_location_count`，不输出 ID、名称、地址或坐标。

该修正不增加地图调用，也不承诺双方路线必然可比。若 Production 与 Shadow 节点数不同，比较器仍会以路段数/类别结构不一致拒绝；若默认四次路线调用预算不足，路线证据仍应诚实 partial。Windows 最终通过 53 项直接定向、186 项扩展回归、453 项完整后端 unittest、112 个 Python 文件 AST 与 `git diff --check`，未访问真实 Qwen、高德或 MCP。

Linux fixed-replay smoke 已通过：fast/agent 各 10 次全部 success、acceptance 均为 0.70；Shadow 各 10 次 evaluated，policy 保持 `fast-shadow-v2/agent-shadow-v1`。严格检查得到 `replay_misses=[]`、`run_id_mismatches=[]`、20 个 run_id 唯一，20 次 route evidence 与 route quality 均为空，证明回执修正没有把真实路线调用带入离线评测。

带可信公开起点的真实 Agent 双运行均 success、evidence AVAILABLE、五节点完成且隐私扫描为空。两轮 Production 均为两个选择，其中一个在 Context catalog、一个在目录外；`supplemental_location_count=1`、located=selection=2、ready leg=expected leg=2，Production route draft 从旧 unavailable 修正为 complete，同时 Shadow supplement 始终为 0，证明回执只补 Production 端点而未污染 Shadow catalog。首轮 Production 两段路线成功，Shadow 一段返回 `TOOL_INVALID_RESPONSE`，质量比较正确以 `SHADOW_ROUTE_INCOMPLETE` fail-closed；失败未缓存，第二轮 Production 两段和 Shadow 一段命中成功缓存，Shadow 失败段重新调用并成功，双方路线 complete 后得到单样本 `PRODUCTION_DOMINATES`。该结论只描述本次 walking 样本，不能外推为生产算法优胜。Linux 同时通过本批 53 项直接、186 项扩展、453 项完整后端 unittest 和 112 文件 AST。P4.3 第三批至此完成 Windows/Linux 闭环。

### P4.4 第一批 Windows Handoff：路线质量实验集与重复稳定性（2026-08-13）

P4.3 证明了单个真实 Agent 样本可以得到双方完整 walking 路线和定性质量关系，但单样本不能回答算法是否稳定、差异是否跨城市成立或失败集中在哪种场景。P4.4 第一批新增独立 `run_route_experiments.py` 和 `route_quality_v1.json`，首版包含深圳、北京、上海 3 个 smoke 案例以及广州、成都 2 个 full 案例；所有起点均为版本库内公开测试坐标，每案例默认重复 3 次，可由 CLI 在 1–5 次之间覆盖。

实验 Runner 复用 `probe_agent_evidence.run_probe` 的真实 Agent、结构化候选、路线执行、进程缓存和关闭生命周期，但允许每个 case 显式传入消息、日期、时段、时长、人群、预算与公开起点。每个 case 在同一进程内重复，以观测首轮 provider call 与后续 cache replay；不同 case 独立运行并关闭资源。smoke 只选择带 `smoke` 标签的 3 个案例，full 选择全部 5 个案例。旧 `run_evals.py` fixed replay 保持离线且完全不变。

JSON/Markdown 只报告 run/case/tag 计数、Production/Shadow 路线完整率、可比率、provider call 利用、缓存/错误码、路线质量 outcome/reason 和稳定/波动状态。语义稳定签名只由这些身份无关状态组成；请求文本、城市/区域、公开起点、POI ID/名称/地址和精确距离/时间均不落盘。少于两次重复标记 `INSUFFICIENT_REPETITIONS`，同一 case 只有一种安全语义签名标记 `STABLE`，多种则为 `VARIABLE`；波动本身是外部 LLM/地图与候选选择的证据，不被包装成失败或收益。

本批不修改普通 API/SSE、Planner 节点、Production 选择、Shadow greedy policy、Prompt、Grounding、Validator、acceptance、前端、数据库或预订交易，也不让路线实验接管生产。Windows 通过路线实验/领域直接 69 项、P4/Planner/Evaluation 扩展 167 项、完整后端 unittest 462 项、`app + tests + probe + route CLI` AST 116 个文件和 `git diff --check`；所有外部依赖均使用 fake/mock/offline，没有调用真实 Qwen、高德或 MCP。Linux 尚需先跑回归，再分别运行 smoke 3×3 与 full 5×3 真实实验，检查 run_id 唯一、隐私扫描为空、case 数/重复数完整、provider/cache/失败原因诚实以及稳定性报告可解释。真实结果前不得声称 Shadow 或 Production 更优，也不得切换生产策略。

### P4.4 第一批 Linux 验证与关闭（2026-08-14）

Linux 已通过 69 项直接、167 项扩展、462 项完整后端 unittest 和 116 文件 AST；CLI 参数边界与帮助正常。既有 fixed-replay smoke 的 fast/agent 各 10 次全部 success、acceptance 均为 0.70，Nodes 40/50、LLM Calls 19/20，无 LLM/tool error、Tool Session 或 observed retry，Shadow policy 保持 `fast-shadow-v2/agent-shadow-v1`。两个 expected status 与一个 Validator failure 属于既有 baseline，单轮 case stability 为 insufficient 符合预期。

真实 3×3 smoke 完整得到 9 个唯一 run_id、9 次 success、Production route complete=9；Shadow complete/partial/unavailable 为 6/2/1，可比较 4 次，得到北京两次 `NEAR_EQUIVALENT`、深圳两次 `PRODUCTION_DOMINATES`，其余原因是两次路段数不一致与三次 Shadow route incomplete。路线来源为 cache replay=22、provider call success=13，另有三次 `TOOL_INVALID_RESPONSE`、一次调用预算耗尽；严格案例/重复/隐私检查为 OK。三个 case 均被严格语义签名判为 VARIABLE，证明总稳定率不能替代分层解释。

真实 5×3 full 完整得到 15 个唯一 run_id、14 success、1 degraded；Production route 在有 Shadow 诊断的 14 次中全部 complete，Shadow complete/partial 为 12/2，可比较 4 次、不可比 10 次。质量仍为北京两次 `NEAR_EQUIVALENT`、深圳两次 `PRODUCTION_DOMINATES`；不可比原因为 `EXPECTED_LEG_COUNT_MISMATCH=8`、`SHADOW_ROUTE_INCOMPLETE=2`。路线成功来源为 cache replay=32、provider call=19；20 次 provider attempt 中另有一次无效响应，且一次 Shadow leg 因四次总预算耗尽被跳过。隐私命中为空，case stability 为 stable=2、variable=3、insufficient=0，但两个 STABLE case 均是稳定不可比，不能解读为稳定质量通过。

逐运行诊断解释了四类现象。深圳首轮 intent/context/plan generation 约为 47/57/171 秒，在 plan generation 返回后的协作检查触发 `RUN_DEADLINE_EXCEEDED`；后两轮均为同构两站并稳定 `PRODUCTION_DOMINATES`。北京首轮 Shadow 一段 `TOOL_INVALID_RESPONSE` 未缓存，后两轮补调/缓存后均 `NEAR_EQUIVALENT`。上海三轮均为 Production `venue,venue,restaurant` 三站、Shadow `venue,restaurant` 两站；首轮 Production 三次调用后只剩一次 Shadow 预算，后两轮虽从缓存补齐仍因路段数不同拒绝。广州三轮 Production 满足两类，Shadow 因 `MISSING_REQUIRED_CANDIDATE` 仅有 venue 部分路线。成都三轮 Shadow 满足两类，Production 却稳定漏掉 restaurant，暴露 validate-only 无法修复硬需求缺失。

P4.4 第一批至此完成 Windows/Linux 闭环。它证明实验框架能保留 cold deadline、供应商失败、缓存、预算和结构不一致，而不是证明某个 solver 获胜。第二批应先将 planning、selection structure、route evidence 与 conditional quality 四层稳定性分开，并明确同构 cohort；不得在同一批顺手切换 Production 或实现 Repair。成都硬需求遗漏进入后续 Validator-Repair 证据，广州候选覆盖与上海额外站属于不同根因，不能用一条裁剪规则统一处理。

### P4.4 第二批 Windows Handoff：分层稳定性与同构漏斗（2026-08-14）

第一批的单一 `case_stability` 同时混入规划 deadline、选择结构、路线供应商和条件质量，导致“VARIABLE”不能指出变化发生在哪一层，“STABLE”也可能只是稳定不可比。第二批新增版本化 `route-layered-stability-v1`，但保留旧字段以兼容既有报告消费者。四层分别是：planning（状态、错误、节点完成情况）、selection structure（求解状态、需求/选择类别与数量、类别序列关系）、route evidence（双方路段完成/失败/预算语义）和 conditional quality（只统计真正 comparable 的距离、时间与 outcome）。路线层语义签名明确排除 provider/cache 来源，因为冷调用与热缓存是执行来源差异，不是路线结果差异。

同构 cohort 采用固定顺序且每轮只归入一个主原因：`PLANNING_NOT_SUCCESSFUL`、`SHADOW_NOT_FEASIBLE`、`SELECTION_STRUCTURE_MISMATCH`、`ROUTE_EVIDENCE_INCOMPLETE`、`QUALITY_GATE_REJECTED` 或 `COMPARABLE`。由此报告形成总运行、规划成功、Shadow feasible、选择结构同构、双方路线完整、质量可比的递减漏斗，避免同一个样本在多个失败桶重复计数。条件质量额外区分 `NO_COMPARABLE_RUNS` 与 `INSUFFICIENT_COMPARABLE_RUNS`，不能把零样本写成稳定。

新增 `summarize_route_experiment.py` 离线入口。它只接受已有 `identity_free_route_relations_only` 报告，校验 schema、profile、安全 case/tag、唯一 run ID、唯一 case/repetition 和敏感字段；输入 JSON 与输出 JSON/Markdown 必须为不同路径。重摘要保留 `results` 内容，重算所有派生聚合并增加 `summarized_at`，因此 Linux 可直接复用第一批 full JSON，不重新消耗 Qwen、高德或 MCP。live Runner 与离线入口共用同一个报告构建器，避免两套统计口径漂移。

本批没有修改 Production Planner、Shadow greedy、Prompt、Grounding、Validator、deadline、路线预算、普通 API/SSE、fixed replay、前端或数据库。Windows fake/mock/offline 验证通过 89 项路线领域直接测试、355 项 Planner/Evaluation/Shadow/Route 扩展回归、468 项完整后端 unittest、118 文件 AST 与 smart-horse 限域 `git diff --check`。Linux 待将第一批 `/tmp/smart-horse-p4-4-b1-route-full.json` 离线重摘要为新文件，并核对旧 `results` 的 canonical hash 不变；按已回传的 15 次证据，预期漏斗为 15→14→11→5→4→4，互斥主原因分别为 1/3/6/1/0/4。Linux 未回传前，本批仅完成 Windows handoff，不能正式关闭。

### P4.4 第二批 Linux 验证与关闭（2026-08-14）

Linux 回归数字与 Windows 一致：89 项直接、355 项扩展、468 项完整后端和 118 文件 AST 通过。fixed-replay 仍有 20 个唯一 run ID、`replay_misses=[]`、`run_id_mismatches=[]`，route evidence/quality 均为空。Agent 10/10 success；Fast 的 `friends_barbecue_sh` 一次阻塞 593747.6 ms 后以 `RUN_DEADLINE_EXCEEDED` degraded，导致本轮只有 9 个 Shadow evaluation。它没有 LLM/tool error，也未破坏 replay，说明是既有协作式 deadline 无法抢占阻塞调用的长尾证据，而不是分层报告改变了规划链。该原始结果应保留，不用重跑覆盖。

第一批 full JSON 已离线重摘要，输入输出 `results` canonical SHA-256 完全相同，均为 `0d3cc5a381171716b8cc6b2db651ee91c18f9ca492eeb7b9656ba41d785361a8`；隐私命中为空。漏斗精确得到 15→14→11→5→4→4，互斥主原因分别为 planning failure=1、Shadow infeasible=3、selection mismatch=6、route incomplete=1、quality gate=0、comparable=4。北京 planning/selection 稳定、route VARIABLE、2/3 条件质量稳定；深圳 planning VARIABLE、selection/route 稳定、2/3 条件质量稳定；上海 route VARIABLE 且结构稳定不一致，广州稳定 Shadow infeasible，成都稳定结构不一致，后三者均为 `NO_COMPARABLE_RUNS`。

P4.4 第二批至此完成 Windows/Linux 闭环。它把第一批“stable=2/variable=3”的混合数字还原成可行动根因：最大样本损失发生在选择结构门（11→5），而不是路线供应商门（5→4）；四个可比样本仍不足以切换 solver。后续若继续 P4，应优先讨论结构同构政策与 Validator-Repair 的明确边界；阻塞 LLM 的硬超时/取消属于独立可靠性任务，不应混入算法胜负调整。

### P4.5 第一批 Windows Handoff：Agent-only 有界 Validator—Repair Canary（2026-08-14）

P4.4 的分层漏斗确认最大覆盖损失发生在 selection structure；逐案例又证明三类原因不能混修：成都是 Production 遗漏明确 restaurant 硬需求，上海是满足硬需求后存在可选额外 venue，广州是 Shadow 候选覆盖不足。本批只处理第一类，不用 Shadow infeasible、路线不可比或额外节点触发 Repair，也不删除上海的丰富行程。

新增独立 `planner_repair.py`，把触发策略、Prompt 安全投影、候选归一化、二次验收、Trace 投影和一次性 Repair Runtime 放在主 Planner/Node 之外。`AgentRunState` 新增 `repair` 节点和类型化 `RepairArtifacts`；开关 `PLANNER_AGENT_REPAIR_ENABLED` 默认 false，最小剩余协作式预算默认 45 秒。仅 agent + hard_requirement error + 显式启用 + 预算充足会创建历史隔离的 Repair Agent，尝试次数固定为 1。修复候选必须重新执行真实 POI Grounding、规则 Validator 和 Constraint Shadow；只有 hard requirement 清零、没有新错误类别且规则报告 passed 才原子替换。解析失败、Grounding/Validator 异常、剩余硬需求或新错误都保留原方案并输出稳定原因码。

Probe 新增身份安全的 `repair` 投影和 Repair 各组件耗时，只保留状态、策略、原因、尝试数和错误计数，不输出请求、Prompt、Validator 文案或 POI 身份。Fast 不进入 Repair；开关关闭时既有节点链和响应保持。当前协作式 deadline 不能抢占已经阻塞的模型调用，因此 Canary 预算门只能避免明显来不及的新增调用，不能当作硬超时保证。

Windows 使用 fake/mock/offline 路径通过 76 项直接定向、479 项完整后端 unittest、120 个 `app + tests + CLI` AST 和 `git diff --check`；没有访问 Qwen、高德、MCP、Neo4j 或真实执行。Linux 尚待以默认关闭的 fixed replay 证明无回归，再仅对少量成都类真实 Agent 请求显式开启 Canary，核对最多一次尝试、accepted/rejected/failed/skipped 稳定语义、二次 Grounding/Validator、唯一 run_id、耗时和隐私。真实结果前不得把开关改为默认开启，也不得宣称 Repair 提升 acceptance。

### P4.5 第一批 Linux 初次发现与受控 Probe 修正（2026-08-14）

Linux 默认关闭 fixed-replay 已通过：fast/agent 各 10 次均 success、acceptance 均为 0.70，节点数为 40/50、LLM Calls 为 19/20，Shadow 均 10 次 evaluated 且 policy 保持 `fast-shadow-v2/agent-shadow-v1`；既有失败仍为每种模式 2 个 expected status 和 1 个 Validator。该结果证明默认关闭路径无回归。

首次显式 Repair 双运行没有形成真实修复样本。第一轮只完成 intent，Context 在约 48 秒后以 `TOOL_UNAVAILABLE` 失败，Repair 节点不可达；严格脚本的 `repair node not reached` 是正确失败。第二轮五个原节点和 Repair 均完成、自然运行 success，但规则报告 error=0，因此 Repair 正确返回 `skipped/NO_REPAIRABLE_ISSUES/attempt_count=0`。同轮 Shadow 显示 requirements 为 venue=2/restaurant=1、`UNORDERED_HARD_REQUIREMENTS_APPENDED` 和 `MISSING_REQUIRED_CANDIDATE`，Production 可归因类别只有 venue=1；这些字段不能区分“时间轴缺餐厅”与“餐厅节点存在但未形成 Grounding receipt”。Shadow infeasible 仍不得接成 Repair 触发器。

Windows 因此新增独立 `repair_canary_probe.py`，而非修改生产 Repair 政策。自然 Probe 现在分别投影时间轴 venue/restaurant 计数、Grounding receipt 类别计数、Validator passed/issue/severity/category/hard-error 计数，不输出节点、地点或问题文案。显式 `--controlled-repair-canary` 会在自然 success 后深拷贝方案，只选择一个在 hard trip 中恰好出现一次且时间轴存在的类别，优先移除 restaurant；只有前置 Validator 真正产生 hard-requirement error 才运行真实 Repair Agent、真实 Grounding 和二次 Validator。受控运行使用独立 deadline，固定标记 `controlled_missing_hard_requirement` 与 `isolated_probe`，并报告自然方案是否保持不变，因此不能被包装成自然触发率或生产端到端时延。

修正后 Windows 通过 84 项 P4.5 定向、487 项完整后端 unittest、122 文件 AST 与 `git diff --check`；所有外部服务均为 mock/fake/offline。Linux 下一轮应先用自然诊断确认语义时间轴、Grounding receipt 与 Validator 三层分别发生了什么，再以 `--controlled-repair-canary` 跑一轮明确的真实机制测试。受控前置 hard error、attempt<=1、accepted 时 after error=0、拒绝/失败不改自然方案、输出无身份泄露是验收重点；该证据仍不足以默认开启。

### P4.5 第一批 Linux 最终验证与关闭（2026-08-14）

Linux 回归与静态检查最终通过 84 项 P4.5 定向、487 项完整后端 unittest 和 122 文件 AST。首次使用默认 240 秒 Agent deadline 的受控 Probe 保留为失败证据：真实候选收集得到 venue/restaurant 各 8 个 grounded 候选，但 intent、context 与 plan generation 分别约耗时 34、51、161 秒，自然运行在 `plan_generation` 后以 `RUN_DEADLINE_EXCEEDED` 降级。Canary 因 `NATURAL_RUN_NOT_SUCCESSFUL` 正确 skipped，没有绕过自然成功前置条件，也没有伪造 Repair 尝试。

第二次只对隔离 Probe 将 Agent deadline 提高到 600 秒，不改变版本库默认值。自然 Agent 成功后，受控机制深拷贝方案并移除 restaurant；同一个规则 Validator 得到 1 个 hard-requirement error、2 个 warning，证明 fault injection 前置条件成立。真实 Repair LLM 只调用 1 次，约 123.25 秒；随后真实 Repair Grounding 约 191 毫秒、二次 Validator 约 0.25 毫秒，所有组件均无调用错误。修复候选虽然消除了原可修复问题，但总 error 从 1 增至 7，并引入新错误类别，因此以 `rejected/NEW_ERROR_CATEGORY_INTRODUCED` 失败关闭；自然方案保持不变。

该结果证明一次尝试、真实 Repair、重新 Grounding、二次 Validator、确定性拒绝和原方案回滚均有效，P4.5 第一批按“机制闭环通过、单次候选质量被安全拒绝”正式关闭。它不证明 Repair 成功率、acceptance 提升或 240 秒生产 deadline 足够，开关继续默认关闭。后续若优化 Repair，应以降低新错误类别和压缩约 123 秒 LLM 时延为独立目标，不得放宽二次 Validator 或把 600 秒隔离 Probe 配置直接当作生产默认值。

### P4.5 第二批 Windows Handoff：最小补丁式 Repair（2026-08-14）

第一批真实候选把原 hard-requirement error 清零，却把总 error 从 1 增至 7。根因不是接受策略过严，而是 v1 接口要求 LLM 返回完整方案 JSON；Prompt 虽要求保留原节点，代码仍授予模型重写 timeline、动作和外层字段的能力。第二批将策略升级为 `agent-hard-requirement-patch-v2`，新增独立 `planner_repair_patch.py`：模型只能返回 target kind、必须原样复制的 hard keyword 和一个有限字段节点，完整 plan/timeline/actions、POI ID、名称、地址、坐标、价格、库存与预约状态均会被协议拒绝。

系统根据有序 `hard_trip_items` 确定插入位置，不允许模型自由重排；restaurant 固定为 eat、venue 固定为 play，缺少的 restaurant action 由系统确定性追加。Grounding 输入是只含新节点的临时 plan，并使用只含目标 requirement 的收窄 intent；原时间轴节点不重新搜索。通过验收后，既有与新增 Grounding receipt 去重合并，完整规则 Validator 和 Constraint Shadow 仍按旧顺序执行；拒绝、协议非法或外部失败都不修改原方案。补丁越权使用稳定 `failed/REPAIR_PATCH_INVALID`，不输出异常文本。

Windows 通过 55 项核心 Patch/Repair/Node/Canary/Probe 定向测试、495 项完整后端 unittest、124 文件 AST 和 smart-horse 限域 diff check。测试证明严格字段、provider-owned 字段拒绝、目标 requirement 绑定、确定性插入、单动作、旧节点不变、只 Grounding 新节点、Grounding intent 收窄、回执合并、accepted/rejected/invalid 和默认关闭兼容；全部使用 fake/mock/offline，没有调用真实 Qwen、高德或 MCP。Linux 尚需回归、默认关闭 smoke 和一轮显式受控 v2 Patch Probe；本批不修改默认 240 秒 deadline，也不根据单样本默认开启 Repair。

### P4.5 第二批 Linux 验证与关闭（2026-08-14）

Linux 与提交 `f6d5624` 对齐，55 项核心定向、92 项 Repair 扩展、495 项完整后端 unittest 和 124 文件 AST 全部通过。默认关闭 fixed-replay smoke 的 fast/agent 各 10 次全部 success、acceptance 均为 0.70；节点和 LLM 调用为 40/19、50/20，无 LLM/tool error 或 observed retry。Shadow 均 10 次 evaluated、feasible rate=0.8，policy 保持 `fast-shadow-v2/agent-shadow-v1`。`replay_misses=[]`、`run_id_mismatches=[]`、20 个 run_id 唯一、`repair_trace_events=[]`，证明 v2 没有改变默认生产评测路径。

显式受控真实 Probe 的自然 Agent 成功，隔离副本准确移除一个 restaurant 节点并产生 1 个 hard-requirement error。v2 Repair 只尝试一次，policy 为 `agent-hard-requirement-patch-v2`，自然方案始终不变；Repair LLM 和总 span 约 9.16 秒，局部 Grounding 约 127 毫秒、二次 Validator 约 0.24 毫秒，四个组件 call_count 均为 1、error_count 均为 0。候选消除了原 repairable issue，但 after error 仍为 1 且属于新错误类别，因此以 `rejected/NEW_ERROR_CATEGORY_INTRODUCED` 安全拒绝。地点身份与密钥隐私扫描为空，运行后项目 Git 状态干净。

相较第一批约 123 秒的完整方案 Repair，本次单样本 v2 LLM span 缩短到约 9.16 秒，且错误总数没有从 1 扩大到 7；这支持“最小权限降低修改半径和本次调用成本”，但不能外推稳定时延收益或 acceptance 提升。P4.5 第二批按“协议、局部 Grounding、全量复验与回滚闭环通过，单次候选质量仍被安全拒绝”正式关闭。Repair 保持默认 false，生产仍是 Validate-only；下一阶段只做 P4 最终消融与启用决策，不直接切换 solver 或开启 Repair。

### P4 Final：证据综合与生产启用决策（2026-08-14）

最终阶段静态复核了真实调用边界：Repair 受 `planner_agent_repair_enabled=false` 配置门保护，只有 agent 模式显式开启才调用；Greedy Solver 只生成 `constraint_shadow` 并进入 Trace/Evaluation，不会替换 Production plan；walking 路线 provider 只由显式 Probe 和路线实验 CLI 调用，不进入普通 API/SSE。该阶段没有修改运行代码，也没有重新调用 Qwen、高德或 MCP。

新增 `docs/P4最终消融与启用决策.md`，将 P4.0–P4.5 按同次直接对照与分阶段机制证据分开，避免把跨版本、跨随机性结果伪装成严格因果消融。最终决策为：Production Agent 主链、真实 POI Grounding 和规则 Validator 保留；Fast 作为可选快速路径与基线；Greedy 继续 Shadow；路线质量继续 Probe-only；Repair 继续 Default-off；执行继续 Mock。

Greedy 没有接管的主要证据是路线 full 漏斗只有 4/15 真正可比，且可比样本没有 Shadow 优势；Repair 没有开启的主要证据是两批真实受控候选均 rejected，没有 accepted、自然触发率、重复稳定性或 acceptance uplift。最终文档同时定义未来灰度门槛、回滚条件和简历可写/不可写边界。P4 至此正式关闭，后续转入架构图、简历和面试材料，不再追加无证据算法或框架。
