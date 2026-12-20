/**
 * 前端类型定义 — 本地活动规划与执行
 *
 * 与后端 schemas.py 一一对应，确保前后端类型安全。
 */

// ============================================================================
// 基础类型
// ============================================================================

/** 地理坐标 */
export interface Location {
  longitude: number
  latitude: number
}

/** POI 信息 */
export interface POIInfo {
  id: string
  name: string
  type: string
  address: string
  location: Location
  tel?: string
  rating?: string
}

/** 天气信息 */
export interface WeatherInfo {
  date: string
  day_weather: string
  night_weather: string
  day_temp: number | string
  night_temp: number | string
  wind_direction: string
  wind_power: string
}

// ============================================================================
// 活动规划 — 请求
// ============================================================================

/** 群体详细信息 */
export interface GroupInfo {
  has_children: boolean
  children_ages: number[]
  has_elderly: boolean
  dietary_restrictions: string[]
  gender_split: string
}

/** 活动规划请求 */
export interface ActivityRequest {
  /** 2026-06-04: 轻量记忆身份，先用 demo_user 代替完整登录 */
  user_id?: string
  /** 规划模式：nearby_quick / detailed */
  planning_mode?: 'nearby_quick' | 'detailed'
  /** 2026-06-04: 执行模式，fast 走高德候选池，agent 保留深度多智能体链路 */
  execution_mode?: 'fast' | 'agent'
  /** 用户自然语言输入 */
  message: string
  /** 城市 */
  city: string
  /** 区域（选填） */
  district?: string
  /** 日期 YYYY-MM-DD */
  date?: string
  /** 开始时间 HH:MM */
  start_time?: string
  /** 可用时长（小时） */
  duration_hours?: number
  /** 群体类型：family / friends */
  group_type?: string
  /** 用户明确确认的总人数 */
  group_size?: number
  /** 群体详细信息 */
  group_info?: GroupInfo
  /** 出发地坐标 */
  home_location?: Location
  /** 预算上限（元） */
  budget_limit?: number
  /** 重新规划时必须避开的旧地点 */
  avoid_places?: string[]
}

// ============================================================================
// 活动规划 — 响应（方案）
// ============================================================================

/** 预算明细 */
export interface ActivityBudget {
  /** 总费用 */
  total: number
  /** 玩乐费用 */
  activities: number
  /** 餐饮费用 */
  dining: number
  /** 交通费用 */
  transportation: number
  /** 其他费用（蛋糕/鲜花等） */
  extras: number
}

/** 时间轴条目 */
export interface TimelineItem {
  /** 序号 */
  order: number
  /** 活动类型：transport / play / eat / extra */
  activity_type: 'transport' | 'play' | 'eat' | 'extra'
  /** 标题 */
  title: string
  /** 描述 */
  description?: string
  /** 开始时间 HH:MM */
  start_time: string
  /** 结束时间 HH:MM */
  end_time: string

  // —— 场所信息 ——
  /** 场所名称 */
  venue_name?: string
  /** 场所地址 */
  venue_address?: string
  /** 场所坐标 */
  venue_location?: Location
  /** POI 数据提供方及记录 ID */
  poi_provider?: string
  poi_id?: string
  /** POI 行政区证据 */
  poi_province?: string
  poi_city?: string
  poi_district?: string
  poi_adcode?: string
  /** POI 身份是否由提供方证据锁定 */
  poi_grounding_status?: 'locked' | 'unlocked' | ''
  /** POI 身份证据来源 */
  poi_grounding_source?: string
  /** 该 POI 与用户活动需求的独立匹配结论 */
  requirement_match_status?:
    | 'matched'
    | 'uncertain'
    | 'unresolved'
    | 'not_required'
    | ''
  requirement_match_evidence?: string
  /** 场所图片 URL */
  image_url?: string

  // —— 费用 & 标签 ——
  /** 预估费用（元） */
  estimated_cost?: number
  /** 未采用提供方价格时的系统估算合计（元） */
  system_estimated_cost?: number
  /** 价格来源：高德人均参考价 / 系统估算 */
  price_source?: 'amap_reference' | 'system_estimate' | ''
  /** 提供方价格口径：人均 / 合计 */
  price_unit?: 'per_person' | 'total' | ''
  /** 高德返回的人均参考价 */
  reference_unit_price?: number
  /** 人均参考价换算合计时使用的人数 */
  price_party_size?: number
  /** 标签（如 "亲子友好", "免费", "网红打卡"） */
  tags?: string[]

  // —— 交通信息（activity_type === 'transport' 时） ——
  /** 交通方式描述 */
  transportation?: string
  /** 交通时长（分钟） */
  travel_minutes?: number

  // —— 餐厅专属（activity_type === 'eat' 时） ——
  /** 用餐人数 */
  party_size?: number
  /** 排队状态描述 */
  queue_status?: string
  /** 是否可预约 */
  booking_available?: boolean
  /** 预订类型：restaurant / activity */
  booking_type?: string
  /** 餐厅特色标签（如 "有包间", "有儿童椅"） */
  restaurant_features?: string[]
}

/** 可执行动作 */
export interface ExecutableAction {
  /** 动作唯一 ID */
  action_id: string
  /** 动作类型：book_restaurant / book_activity / order_delivery / check_queue */
  action_type: 'book_restaurant' | 'book_activity' | 'order_delivery' | 'check_queue'
  /** 动作描述（面向用户的文案） */
  description: string
  /** 预估费用 */
  estimated_cost?: number
  /** 是否可选（true = 用户可跳过） */
  is_optional?: boolean
  /** 执行参数（传给后端 MockService） */
  params: Record<string, any>
}

/** 完整活动方案 */
export interface ActivityPlan {
  /** 方案 ID */
  plan_id?: string
  /** Request run ID for API, SSE, and trace correlation. */
  run_id?: string
  /** 城市 */
  city: string
  /** 区域 */
  district?: string
  /** 日期 */
  date: string
  /** 开始时间 */
  start_time: string
  /** 结束时间 */
  end_time: string
  /** 群体类型 */
  group_type?: string
  /** 群体概况文字（如 "一家三口，孩子5岁"） */
  group_summary?: string
  /** 天气概况（如 "晴，28°C，适合户外活动"） */
  weather_summary?: string
  /** 总体出行提示 */
  overall_tips?: string

  /** 预算明细 */
  budget?: ActivityBudget
  /** 时间轴 */
  timeline: TimelineItem[]
  /** 可执行动作列表 */
  executable_actions?: ExecutableAction[]
  /** 分享文案（LLM 直接生成的口语化短消息） */
  share_message?: string
  /** 2026-06-04: 后端端到端耗时 */
  server_timing?: Record<string, any>
  /** 2026-06-04: 规则质检报告 */
  quality_report?: Record<string, any>
  /** 2026-06-04: LLM 语义质检占位/报告 */
  llm_quality_report?: Record<string, any>
  /** 2026-06-04: 一句话时间解析结果 */
  time_intent?: Record<string, any>
  /** 2026-06-04: fast/agent 执行模式，结果页可用于展示生成策略 */
  execution_mode?: 'fast' | 'agent' | string
  /** 2026-06-04: 快速模式候选池摘要，说明地图点位已按真实 POI 锁定 */
  poi_candidate_summary?: Record<string, any>
  /** 2026-06-04: 后端返回的场景识别结果 */
  scenario?: Record<string, any>
  /** 2026-06-04: 本次规划命中的三层记忆上下文 */
  memory_context?: Record<string, any>
}

/** 2026-06-04: 自然语言反馈请求，用于记忆系统沉淀偏好 */
export interface MemoryFeedbackRequest {
  user_id: string
  scenario?: string
  event_type?: string
  target_type?: string
  target_name?: string
  tags?: string[]
  feedback_text: string
  raw_text?: string
}

/** 活动方案 API 响应包装 */
export interface ActivityPlanResponse {
  success: boolean
  message: string
  data?: ActivityPlan
}

// ============================================================================
// 执行动作 — 请求 & 响应
// ============================================================================

/** 执行请求 */
export interface ExecutionRequest {
  /** 方案 ID */
  plan_id: string
  /** 完整方案数据（后端需要从中提取 executable_actions） */
  plan: ActivityPlan
  /** 要执行的动作 ID 列表（省略 = 后端选择必选动作；空列表 = 不执行） */
  action_ids?: string[]
  /** 联系人姓名 */
  contact_name?: string
  /** 联系人电话 */
  contact_phone?: string
}

/** 单个动作执行结果 */
export interface ActionResult {
  /** 动作 ID */
  action_id: string
  /** 动作类型 */
  action_type: string
  /** 动作描述 */
  description: string
  /** 是否成功 */
  success: boolean
  /** 2026-06-04: 订单式执行状态：pending / processing / success / failed */
  status?: 'pending' | 'processing' | 'success' | 'failed' | string
  /** 2026-06-04: 状态文案 */
  status_text?: string
  /** 2026-06-04: 开始执行时间 */
  started_at?: string
  /** 2026-06-04: 完成执行时间 */
  completed_at?: string
  /** 2026-06-04: 是否可重试 */
  retryable?: boolean
  /** 2026-06-04: 失败后的备选动作 */
  fallback_action?: ExecutableAction | Record<string, any>
  /** 2026-06-04: 推荐备选动作的原因 */
  fallback_reason?: string
  /** 结果消息 */
  message: string
  /** 订单 ID */
  order_id?: string
  /** 确认码 */
  confirmation_code?: string
  /** 2026-06-04: 订单状态流转节点 */
  timeline?: Array<Record<string, any>>
  /** 详细数据 */
  details?: Record<string, any>
}

/** 执行响应 */
export interface ExecutionResponse {
  success: boolean
  message: string
  plan_id: string
  all_success: boolean
  results: ActionResult[]
  summary?: string
}

// ============================================================================
// 分享 — 请求 & 响应
// ============================================================================

/** 分享请求 */
export interface ShareRequest {
  /** 完整方案 */
  plan: ActivityPlan
  /** 接收人（如 "老婆", "小张"） */
  recipient?: string
  /** 语气：casual / formal */
  tone?: 'casual' | 'formal'
}

/** 分享响应 */
export interface ShareResponse {
  success: boolean
  message: string
  /** 默认分享文案 */
  share_text: string
  /** 短消息版（微信聊天） */
  short_text: string
  /** 详细版（群发） */
  detailed_text: string
}

// ============================================================================
// SSE 流式进度事件
// ============================================================================

/** 进度事件 */
export interface ProgressEvent {
  type: 'progress'
  run_id: string
  step: number
  total: number
  percent: number
  message: string
}

/** 完成事件 */
export interface CompleteEvent {
  type: 'complete'
  run_id: string
  success: boolean
  message: string
  data: ActivityPlan
}

/** 错误事件 */
export interface ErrorEvent {
  type: 'error'
  run_id: string
  success: false
  message: string
  error_code?: string
  retryable?: boolean
}

/** SSE 事件联合类型 */
export type SSEEvent = ProgressEvent | CompleteEvent | ErrorEvent

// ============================================================================
// 排队查询
// ============================================================================

/** 排队查询请求 */
export interface QueueCheckRequest {
  restaurant_name: string
  city?: string
}

/** 排队查询结果 */
export interface QueueCheckResult {
  success: boolean
  message: string
  queue_length: number
  estimated_wait_minutes: number
  your_number?: string
}

// ============================================================================
// 餐厅可用性查询
// ============================================================================

/** 可用性查询请求 */
export interface AvailabilityCheckRequest {
  restaurant_name: string
  city?: string
  party_size?: number
  time?: string
}

/** 可用性查询结果 */
export interface AvailabilityCheckResult {
  restaurant_name: string
  available: boolean
  queue_length: number
  estimated_wait_minutes: number
  queue_status: string
  available_time_slots: string[]
  accepts_reservation: boolean
  special_notes?: string
}

// ============================================================================
// 团购优惠
// ============================================================================

/** 团购优惠条目 */
export interface DealItem {
  deal_id: string
  deal_name: string
  original_price: number
  deal_price: number
  discount: string
  remaining: number
  merchant: string
  address: string
}

/** 团购优惠响应 */
export interface DealsResponse {
  success: boolean
  count: number
  deals: DealItem[]
}

// ============================================================================
// 地图服务
// ============================================================================

/** POI 搜索请求 */
export interface POISearchRequest {
  keywords: string
  city: string
  citylimit?: boolean
}

/** POI 搜索响应 */
export interface POISearchResponse {
  success: boolean
  message: string
  data: POIInfo[]
}

/** 路线规划请求 */
export interface RouteRequest {
  origin_address: string
  destination_address: string
  origin_city?: string
  destination_city?: string
  route_type?: 'walking' | 'driving' | 'transit'
}

/** 路线规划结果 */
export interface RouteResult {
  distance: number
  duration: number
  route_type: string
  description: string
}

/** 路线规划响应 */
export interface RouteResponse {
  success: boolean
  message: string
  data: RouteResult
}

/** 天气响应 */
export interface WeatherResponse {
  success: boolean
  message: string
  data: WeatherInfo[]
}

// ============================================================================
// 通用
// ============================================================================

/** 通用错误响应 */
export interface ErrorResponse {
  success: false
  message: string
  detail?: string
  error_code?: string
  retryable?: boolean
  run_id?: string
}

/** 通用 API 响应包装 */
export interface ApiResponse<T = any> {
  success: boolean
  message: string
  data?: T
}

/** 健康检查响应 */
export interface HealthCheckResponse {
  status: 'healthy' | 'degraded' | 'unhealthy' | 'deprecated'
  service: string
  version?: string
  agents?: Record<string, string>
  tools_count?: Record<string, number>
}

// ============================================================================
// Trace 观测查看器 — 与后端 routes/observability.py 一一对应
// 只包含身份自由字段：不含用户消息、POI 名称、地址或坐标。
// ============================================================================

/** 查看器能力位 */
export interface TraceViewerCapability {
  enabled: boolean
  privacy_contract: string
}

/** 一次运行的摘要（左侧列表用） */
export interface TraceRunSummary {
  run_id: string
  started_at: string
  execution_mode: string
  status: string
  final_event: string
  error_code: string
  plan_id: string
  event_count: number
  error_count: number
  duration_ms: number | null
  completed_nodes: string[]
  /** 是否已超出保留上限被归档（仍可按 run_id 读取） */
  archived?: boolean
}

/** 单条脱敏 trace 事件 */
export interface TraceEvent {
  sequence: number | null
  timestamp: string
  elapsed_ms: number | null
  event: string
  component: string
  status: string
  error_code: string
  duration_ms: number | null
  metadata: Record<string, unknown>
}

/** 节点时间轴上的一个转换点 */
export interface TraceNodeTimelineItem {
  event: string
  node: string | null
  elapsed_ms: number | null
  status: string
  error_code: string
}

/** 尚未配对的 span（识别“开始但没有结束”） */
export interface TraceDanglingSpan {
  span_id: string
  component: string
}

/** 服务端算好的结构摘要，前端只做表现层 */
export interface TraceDerived {
  error_code_histogram: Record<string, number>
  /** 安全子分类直方图（如 READ_TIMEOUT / PROCESS_START_FAILED）；旧响应可能缺失 */
  error_detail_histogram?: Record<string, number>
  failed_provider_operations: Record<string, Record<string, number>>
  failed_call_count: number
  average_failed_duration_ms: number | null
  node_timeline: TraceNodeTimelineItem[]
  dangling_spans: TraceDanglingSpan[]
  retryable_failure_count: number
  observed_retry_count: number
}

/** 运行列表响应 */
export interface TraceRunListResponse {
  runs: TraceRunSummary[]
  dropped_event_count: number
  privacy_contract: string
}

/** 运行详情响应 */
export interface TraceRunDetailResponse {
  run: TraceRunSummary
  events: TraceEvent[]
  derived: TraceDerived
  privacy_contract: string
}

/**
 * 两级时间轴类型由表现层工具定义（utils/trace.ts），这里重导出，
 * 让组件只从 @/types 取类型，避免出现两处定义。
 */
export type {
  TraceNodeLane,
  TraceSubLane,
  TraceTimelineBar,
} from '@/utils/trace'

/** 增量事件响应 */
export interface TraceEventsResponse {
  events: TraceEvent[]
}

// ============================================================================
// 评测报告查看器 — 与后端 routes/evaluation.py 一一对应
//
// 隐私契约 benchmark_scalars_and_case_labels_only：
// 保留用例标识、场景/区域标签与全部数值指标；
// 不含用户消息、POI 名称、地址与坐标（后端在出口丢弃 plan 与 trace）。
// ============================================================================

/** 查看器能力位；不需要令牌 */
export interface EvalViewerCapability {
  enabled: boolean
  token_required: boolean
  reports_dir_exists: boolean
  reports_dir: string
  report_count: number
  privacy_contract: string
}

/** 某模式下的验收汇总 */
export interface EvalReportAcceptance {
  acceptance_rate: number | null
  run_count: number | null
  p50_latency_ms: number | null
  p95_latency_ms: number | null
  success_rate: number | null
  degraded_rate: number | null
  error_rate: number | null
}

/** 一份报告的元信息，含"这是什么类型的评测" */
export interface EvalReportSummary {
  name: string
  /** offline_replay_eval | route_quality_experiment | unknown */
  kind: string
  kind_label: string
  kind_description: string
  is_offline_replay: boolean
  is_reproducible_externals: boolean
  suite_id: string | null
  schema_version: string | null
  generated_at: string | null
  /** smoke / full；报告未记录时由后端按用例标签推导 */
  profile: string | null
  profile_derived: boolean
  modes: string[]
  case_count: number
  run_count: number
  /** 由 run_count / (case_count × modes) 推导；除不尽时为 null */
  repetitions: number | null
  /** 稳定性是否可评估（需要 repetitions ≥ 2） */
  stability_assessable: boolean | null
  acceptance: Record<string, EvalReportAcceptance>
  limitations_count: number
  size_bytes: number
  modified_at: number | null
  available_sections: string[]
}

export interface EvalReportListResponse {
  reports: EvalReportSummary[]
  reports_dir_exists: boolean
  reports_dir: string
  privacy_contract: string
}

/** 单次运行的判定指标 */
export interface EvalRunMetrics {
  expected_status_passed: boolean | null
  hard_constraints_passed: boolean | null
  keyword_hits: Record<string, boolean>
  activity_type_hits: Record<string, boolean>
  budget_total: number | null
  budget_passed: boolean | null
  grounded_poi_ratio: number | null
  grounding_passed: boolean | null
  timeline_feasible: boolean | null
  validator_passed: boolean | null
  validator_score: number | null
  acceptance_failures: string[]
  acceptance_passed: boolean | null
  /** 恒为 null：模型客户端不上报 usage */
  token_count: number | null
  estimated_cost: number | null
}

/** 固定回放健康度 */
export interface EvalRunReplay {
  fixture_id?: string
  configured_responses?: number
  used_responses?: number
  unused_responses?: number
  search_calls?: number
  search_hits?: number
  discarded_memory_writes?: number
  /** 出口只给条数，不给检索词 */
  miss_count?: number
  zero_result_count?: number
}

export interface EvalObservabilityComponent {
  call_count: number | null
  error_count: number | null
  duration_ms: number | null
}

export interface EvalObservabilityBlock {
  call_count: number | null
  error_count: number | null
  duration_ms: number | null
  usage_coverage?: number | null
  token_count?: number | null
  estimated_cost?: number | null
  components: Record<string, EvalObservabilityComponent>
}

export interface EvalRunObservability {
  node?: EvalObservabilityBlock
  llm?: EvalObservabilityBlock
  tool?: EvalObservabilityBlock
  observed_retry_count?: number
}

/** 单次运行（已投影：无 plan、无 trace） */
export interface EvalRun {
  case_id: string | null
  mode: string | null
  repetition: number | null
  status: string | null
  error_code: string | null
  duration_ms: number | null
  case_tags: string[]
  metrics: EvalRunMetrics
  replay: EvalRunReplay
  observability: EvalRunObservability
  /** 只保留标量与 *_code_counts 码表 */
  constraint_shadow: Record<string, unknown>
}

export interface EvalReportData {
  schema_version: string | null
  suite_id: string | null
  generated_at: string | null
  profile: string | null
  limitations: string[]
  results: EvalRun[]
  aggregates: Record<string, Record<string, any>>
  case_stability: Record<string, Record<string, any>>
  privacy_contract: string
}

export interface EvalReportDetailResponse {
  report: EvalReportSummary
  data: EvalReportData
  privacy_contract: string
}

// ============================================================================
// 评测流程解剖（教学面）— 与后端 routes/evaluation.py 的 /flow 端点对应
//
// 与上面的概览面不同：**这里保留完整 plan**。
// 数据范围是 benchmark_fixture_data（人工编写的用例 + 手工固定的 fixture），
// 响应中始终带 contains_plan 标记。
// ============================================================================

export type EvalFlowGateState = 'ok' | 'fail' | 'waived' | 'none'

/** 一门判定的完整依据 */
export interface EvalFlowGate {
  reason_code: string
  label: string
  /** 规则原文引用（含 metrics.py 行号） */
  rule: string
  /** 原始计算结果，不等于验收结论 */
  raw: boolean | null
  state: EvalFlowGateState
  /**
   * 这一门是否**参与**本次验收判定。
   * 参与 = 通过或失败；不参与 = 豁免或未要求。
   * 不要读成"这门失败了"——失败请看 `failed`。
   */
  participates_in_acceptance: boolean
  /** 这一门是否未通过（且计入验收失败） */
  failed: boolean
  optional_gate: boolean
  note: string
  evidence: Record<string, any>
}

export interface EvalFlowStatusBranch {
  id: string
  status: string
  condition: string
  code: string
  taken: boolean
}

export interface EvalFlowStatusDecision {
  status: string
  error_code: string | null
  is_fallback_key_present: boolean
  is_fallback_value: unknown
  taken_branch: string
  branches: EvalFlowStatusBranch[]
  explanation: string
}

export interface EvalFlowCandidate {
  name: string | null
  type: string | null
  keyword: string | null
  category: string | null
  address: string | null
  distance: number | null
  location: { longitude?: number; latitude?: number } | null
}

export interface EvalFlowFixtureGroup {
  group: string
  label: string
  count: number
  items: EvalFlowCandidate[]
}

export interface EvalFlowFixture {
  fixture_id: string | null
  search_scope: { city?: string; district?: string } | null
  mode: string
  available_modes: string[]
  venue_results_text: string | null
  restaurant_results_text: string | null
  weather_response: string | null
  availability_info: Record<string, unknown> | null
  candidate_groups: EvalFlowFixtureGroup[]
  memory_context: Record<string, unknown> | null
  /** 本模式下结构化候选（poi_candidates）的条数；agent 模式通常为 0，候选以文本给出 */
  structured_candidate_total: number
  /** 本 fixture 中哪些模式提供结构化候选（事实，用于解释两条链路的形态差异） */
  structured_modes: string[]
}

export interface EvalFlowCase {
  case_id: string
  description: string
  tags: string[]
  modes: string[]
  fixture_id: string
  request: Record<string, unknown>
  expected: Record<string, unknown>
}

export interface EvalFlowSignals {
  timeline_node_count: number
  timeline_is_empty: boolean
  quality_passed: boolean | null
  quality_score: number | null
  quality_error_count: number | null
  quality_warning_count: number | null
  poi_lock_report: { locked?: number; failed?: string[] } | null
  is_fallback_key_present: boolean
  place_node_count: number
  place_nodes_locked: number
  place_nodes_uncertain: number
}

/** 单用例教学链路的完整响应（含 plan） */
export interface EvalFlowResponse {
  report_name: string
  suite_id: string | null
  case: EvalFlowCase
  fixture: EvalFlowFixture | null
  run: {
    run_id: string | null
    mode: string | null
    repetition: number | null
    status: string
    error_code: string | null
    duration_ms: number | null
    observability: EvalRunObservability
    replay: Record<string, any>
  }
  plan: Record<string, any>
  signals: EvalFlowSignals
  gates: EvalFlowGate[]
  verdict: {
    acceptance_passed: boolean
    acceptance_failures: string[]
    hard_constraints_passed: boolean
  }
  status_decision: EvalFlowStatusDecision
  metrics_drift: {
    detected: boolean
    stored: Record<string, any>
    recomputed: Record<string, any>
  }
  contains_plan: boolean
  data_scope: string
  /** 教学链路结构版本；与前端要求的版本不一致时说明后端比页面旧 */
  flow_schema_version: string
  privacy_contract: string
}

// ============================================================================
// 评测报告对比（diff）— 与后端 evaluation/diff.py 一一对应
// ============================================================================

/** 逐 case 里的一处变化 */
export interface EvalDiffChange {
  field: string
  baseline: unknown
  change: unknown
  /** duration_ms 专用：相对变化量 */
  relative?: number
}

/** 一个 case×mode 的变化集合 */
export interface EvalDiffPerCase {
  case_id: string
  mode: string
  changes: EvalDiffChange[]
}

/** 按 mode 汇总的一行指标 */
export interface EvalDiffAggregateRow {
  metric: string
  baseline: number | null
  change: number | null
  delta?: number
}

/** 报告元信息（对比用） */
export interface EvalDiffMeta {
  suite_id: string | null
  generated_at: string | null
  run_count: number
}

export interface EvalDiffResult {
  baseline: EvalDiffMeta
  change: EvalDiffMeta
  per_case: EvalDiffPerCase[]
  aggregate: Record<string, EvalDiffAggregateRow[]>
  changed_case_count: number
}

export interface EvalDiffResponse {
  diff: EvalDiffResult
  privacy_contract: string
}
