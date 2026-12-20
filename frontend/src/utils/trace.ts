/**
 * Trace 查看器的纯函数层。
 *
 * 职责边界：语义（谁错了、谁挂在树上）由后端 `derived` 计算，这里只做表现层
 * ——几何布局、时长文案、状态色调。所有函数无副作用，便于用真实 trace 测试。
 */

import type {
  TraceDerived,
  TraceEvent,
  TraceNodeTimelineItem,
  TraceRunSummary,
} from '@/types'

/** 状态色调：蓝=进行中，绿=成功，红=错误，黄=降级/跳过/归档 */
export type TraceTone = 'running' | 'success' | 'error' | 'warn' | 'neutral'

/** 时间轴上的一个横条 */
export interface TraceTimelineBar {
  node: string
  /** 已结束的节点显示为 solid，仍在进行中显示为 running */
  kind: 'node' | 'running'
  startMs: number
  endMs: number
  durationMs: number
  /** 相对整条时间轴的百分比位置，便于用 CSS 直接画 */
  leftPercent: number
  widthPercent: number
  failed: boolean
  errorCode: string
}

/** 事件类型归并，用于把几百条事件折叠成少数几类 */
export type TraceEventGroup =
  | 'lifecycle'
  | 'node'
  | 'span'
  | 'tool'
  | 'llm'
  | 'other'

const NUMBER_FORMAT_THRESHOLD_MS = 1000

/** 运行状态 → 色调 */
export function toneForStatus(status: string): TraceTone {
  const normalized = (status || '').toLowerCase()
  if (normalized === 'success' || normalized === 'ok') return 'success'
  if (normalized === 'error' || normalized === 'failed') return 'error'
  if (
    normalized === 'degraded' ||
    normalized === 'skipped' ||
    normalized === 'canceled' ||
    normalized === 'cancelled'
  ) {
    return 'warn'
  }
  if (normalized === 'running') return 'running'
  return 'neutral'
}

/** 运行状态 → 中文短标签（只做展示，不改变语义） */
export function statusLabel(status: string): string {
  const labels: Record<string, string> = {
    running: '进行中',
    success: '成功',
    degraded: '降级',
    error: '失败',
    canceled: '已取消',
    cancelled: '已取消',
    unknown: '未知',
    ok: '正常',
    skipped: '跳过',
  }
  return labels[(status || '').toLowerCase()] || status || '未知'
}

/** 毫秒 → 紧凑可读文案 */
export function formatDuration(ms: number | null | undefined): string {
  if (ms === null || ms === undefined || Number.isNaN(ms)) return '—'
  const value = Number(ms)
  if (value < 0) return '—'
  if (value === 0) return '0ms'
  if (value < NUMBER_FORMAT_THRESHOLD_MS) {
    // 小于 10ms 保留一位小数，其余取整；避免出现 "0.0ms" 这种噪声
    return `${value < 10 ? value.toFixed(1) : value.toFixed(0)}ms`
  }
  if (value < 60_000) return `${(value / 1000).toFixed(2)}s`
  const minutes = Math.floor(value / 60_000)
  const seconds = ((value % 60_000) / 1000).toFixed(0)
  return `${minutes}m${seconds}s`
}

/** 事件归组：便于默认界面折叠，raw 仍可展开 */
export function groupForEvent(event: TraceEvent): TraceEventGroup {
  const name = event.event || ''
  if (name.startsWith('run_') || name === 'planner_degraded') return 'lifecycle'
  if (name.startsWith('node_')) return 'node'
  if (name === 'planner_quality_checked') return 'span'
  if (name === 'planner_progress') return 'other'
  if (name === 'span_started' || name === 'span_completed') {
    const kind = String((event.metadata || {}).kind || '')
    if (kind === 'tool') return 'tool'
    if (kind === 'llm') return 'llm'
    return 'span'
  }
  return 'other'
}

/**
 * 把节点转换点配对成时间轴横条。
 *
 * 只做配对与几何计算；未完成（只有 start）的节点按时间轴末端截断并标记为 running，
 * 这类"开始但没结束"正是排查协作式 deadline 截断时最需要的信息。
 */
export function buildTimeline(
  timeline: TraceNodeTimelineItem[] | undefined,
  totalMs: number
): TraceTimelineBar[] {
  const items = Array.isArray(timeline) ? timeline : []
  const starts = new Map<string, TraceNodeTimelineItem>()
  const completed = new Set<string>()
  const raw: Omit<TraceTimelineBar, 'leftPercent' | 'widthPercent'>[] = []
  let cursor = 0

  for (const item of items) {
    const node = item.node
    if (!node) continue
    const elapsed = typeof item.elapsed_ms === 'number' ? item.elapsed_ms : cursor
    cursor = Math.max(cursor, elapsed)

    if (item.event === 'node_started') {
      starts.set(node, item)
      continue
    }
    if (item.event === 'node_rejected') {
      if (starts.has(node)) continue
      raw.push({
        node,
        kind: 'node',
        startMs: elapsed,
        endMs: elapsed,
        durationMs: 0,
        failed: true,
        errorCode: item.error_code || '',
      })
      continue
    }
    if (item.event === 'node_completed') {
      const start = starts.get(node)
      const startMs = start && typeof start.elapsed_ms === 'number' ? start.elapsed_ms : elapsed
      starts.delete(node)
      completed.add(node)
      raw.push({
        node,
        kind: 'node',
        startMs,
        endMs: elapsed,
        durationMs: Math.max(0, elapsed - startMs),
        failed: false,
        errorCode: '',
      })
    }
  }

  const axisMs = axisFor(raw, totalMs)

  // 未完成的节点：从开始一直画到轴末端，表示"卡在这里"。
  for (const [node, start] of starts) {
    if (completed.has(node)) continue
    const startMs = typeof start.elapsed_ms === 'number' ? start.elapsed_ms : cursor
    raw.push({
      node,
      kind: 'running',
      startMs,
      endMs: axisMs,
      durationMs: Math.max(0, axisMs - startMs),
      failed: false,
      errorCode: '',
    })
  }

  return raw
    .sort((left, right) => left.startMs - right.startMs)
    .map((bar) => ({
      ...bar,
      leftPercent: axisMs > 0 ? (bar.startMs / axisMs) * 100 : 0,
      widthPercent: axisMs > 0 ? Math.max(0.6, (bar.durationMs / axisMs) * 100) : 0,
    }))
}

/** 时间轴总长：取运行时长与最晚节点时间的较大者，避免横条溢出。 */
export function axisFor(
  bars: Array<{ startMs: number; endMs: number }>,
  totalMs: number
): number {
  const latest = bars.reduce((acc, bar) => Math.max(acc, bar.endMs), 0)
  return Math.max(totalMs || 0, latest, 1)
}

/** 生成时间轴刻度（0s 到 total），用于画轴线 */
export function buildAxisTicks(totalMs: number, count = 5): number[] {
  const safeTotal = Math.max(totalMs || 0, 1)
  const step = safeTotal / Math.max(1, count)
  return Array.from({ length: count + 1 }, (_unused, index) => step * index)
}

/** 运行摘要的"第一眼诊断"：一次运行是否值得点进去 */
export function summarizeRun(run: TraceRunSummary): {
  tone: TraceTone
  failedNodes: string[]
  headline: string
} {
  const tone = toneForStatus(run.status)
  const failedNodes = run.completed_nodes.filter((node) => node.startsWith('!'))
  const headline =
    run.error_count > 0
      ? `${run.error_count} 个错误 · ${run.error_code || 'UNCLASSIFIED'}`
      : run.status === 'running'
        ? '仍在运行'
        : '无错误'
  return { tone, failedNodes, headline }
}

/** 诊断栏的错误聚合文案，未分类错误显式暴露而不是隐藏 */
export function errorBreakdown(derived: TraceDerived | undefined): Array<{
  code: string
  count: number
}> {
  const histogram = derived?.error_code_histogram || {}
  return Object.entries(histogram)
    .map(([code, count]) => ({ code, count: Number(count) }))
    .sort((left, right) => right.count - left.count)
}

/**
 * 安全子分类 → 中文说明；未登记的子分类原样展示而不是隐藏。
 *
 * 供应商错误码会优先出现在这个位置（由后端从高德的 info 字段按形状过滤后写入），
 * 因此这里也登记常见的高德码，让诊断栏能直接说清"为什么被拒"。
 */
export function detailLabel(detail: string): string {
  const labels: Record<string, string> = {
    // 通用子分类
    CONFIG_MISSING: '配置缺失（Key 未设置或 URL 非法）',
    AUTH_REJECTED: '鉴权被拒（401/403）',
    ENDPOINT_NOT_FOUND: '接口路径不存在（404）',
    RATE_LIMITED: '被限流（429）',
    PROVIDER_UNAVAILABLE: '供应商 5xx',
    PROVIDER_REJECTED: '供应商业务层拒绝（HTTP 200 但业务 status 非成功）',
    CONNECT_TIMEOUT: '连接超时（建连阶段）',
    READ_TIMEOUT: '读超时（已连上但无响应）',
    WRITE_TIMEOUT: '写超时',
    POOL_TIMEOUT: '连接池等待超时',
    TLS_FAILURE: 'TLS 握手失败',
    DNS_FAILURE: '连接建立失败（DNS / 网络不可达）',
    HTTP_STATUS_ERROR: '其它 HTTP 状态错误',
    INVALID_JSON: '响应不是合法 JSON',
    INVALID_SCHEMA: '响应结构不符合预期',
    PROCESS_START_FAILED: 'MCP 子进程启动或 initialize 失败',
    DISCOVERY_INCOMPLETE: 'MCP 工具发现未完成',
    // 高德供应商业务错误码（后端按形状过滤后保留）
    INVALID_USER_KEY: '高德 Key 无效或未开通对应服务',
    USER_KEY_PLAT_FROM_ERROR: '高德 Key 与平台不匹配',
    SERVICE_NOT_AVAILABLE: '高德该服务未开通',
    DAILY_QUERY_OVER_LIMIT: '高德当日调用量已用尽',
    CUQPS_HAS_EXCEEDED_THE_LIMIT: '高德并发 QPS 超限（短时间并发过多）',
    CUQPS_HAS_EXCEEDED_THE_LIMIT_: '高德并发 QPS 超限',
    INVALID_PARAMS: '高德参数不合法',
    INVALID_REQUEST: '高德请求不合法',
    INSUFFICIENT_PRIVILEGES: '高德账号权限不足',
    ABROAD_SERVICE_NOT_ENABLED: '高德境外服务未开通',
  }
  return labels[detail] || detail
}

/**
 * 从失败事件里按"顶层错误码 → 安全子分类"两级归因。
 *
 * 子分类由后端闭集产生（CONNECT_TIMEOUT / READ_TIMEOUT / PROCESS_START_FAILED
 * 等），前端只负责展示层级，不自行推断原因。
 */
export function detailBreakdown(
  events: TraceEvent[] | undefined
): Array<{ code: string; details: Array<{ detail: string; count: number }>; count: number }> {
  const list = Array.isArray(events) ? events : []
  const byCode = new Map<string, Map<string, number>>()
  const totals = new Map<string, number>()

  for (const event of list) {
    if (event.status !== 'error' && event.status !== 'degraded') continue
    const name = event.event || ''
    if (name === 'run_finalized' || name === 'run_completed' || name === 'run_started') {
      continue
    }
    const code = event.error_code || 'UNCLASSIFIED'
    totals.set(code, (totals.get(code) || 0) + 1)
    const detail = (event.metadata || {}).tool_error_detail
    if (typeof detail === 'string' && detail) {
      const bucket = byCode.get(code) || new Map<string, number>()
      bucket.set(detail, (bucket.get(detail) || 0) + 1)
      byCode.set(code, bucket)
    }
  }

  return [...totals.entries()]
    .map(([code, count]) => ({
      code,
      count,
      details: [...(byCode.get(code) || new Map<string, number>()).entries()]
        .map(([detail, detailCount]) => ({ detail, count: detailCount }))
        .sort((left, right) => right.count - left.count),
    }))
    .sort((left, right) => right.count - left.count)
}

/** 供应商/操作聚合，用于回答"是哪一个操作在失败" */
export function providerBreakdown(
  derived: TraceDerived | undefined
): Array<{ provider: string; operations: Array<{ operation: string; count: number }> }> {
  const byProvider = derived?.failed_provider_operations || {}
  return Object.entries(byProvider)
    .map(([provider, operations]) => ({
      provider,
      operations: Object.entries(operations)
        .map(([operation, count]) => ({ operation, count: Number(count) }))
        .sort((left, right) => right.count - left.count),
    }))
    .sort((left, right) => left.provider.localeCompare(right.provider))
}

/** 是否还有未配对的 span —— 出现即说明有 span 没有正常收尾 */
export function hasDanglingSpans(derived: TraceDerived | undefined): boolean {
  return (derived?.dangling_spans || []).length > 0
}

/**
 * 按 kind 统计已完成的 span 数。
 *
 * 与后端 `observability_summary()` 的口径保持一致：只有 `span_completed`
 * 参与计数，节点生命周期事件不是 span，因此不会抬高这里的数字。
 */
export function spanCounts(events: TraceEvent[] | undefined): {
  node: number
  llm: number
  tool: number
} {
  const counts = { node: 0, llm: 0, tool: 0 }
  for (const event of Array.isArray(events) ? events : []) {
    if (event.event !== 'span_completed') continue
    const kind = String((event.metadata || {}).kind || '')
    if (kind === 'node') counts.node += 1
    else if (kind === 'llm') counts.llm += 1
    else if (kind === 'tool') counts.tool += 1
  }
  return counts
}

/**
 * 从事件序列取本次运行的总时长。
 *
 * 优先信任服务端 run 摘要的 duration_ms，其次取终态事件的 elapsed_ms；
 * 都缺失时返回 0，由 buildTimeline 用最晚节点时间兜底。
 */
export function totalDurationMs(
  events: TraceEvent[] | undefined,
  runDurationMs: number | null | undefined
): number {
  if (typeof runDurationMs === 'number' && runDurationMs > 0) return runDurationMs
  const list = Array.isArray(events) ? events : []
  for (let index = list.length - 1; index >= 0; index -= 1) {
    const value = list[index].elapsed_ms
    if (typeof value === 'number' && value > 0) return value
  }
  return 0
}

/** 事件序列里最后一次出现的节点名，用于"卡在哪"的即时提示 */
export function currentNodeName(derived: TraceDerived | undefined): string {
  const timeline = derived?.node_timeline || []
  for (let index = timeline.length - 1; index >= 0; index -= 1) {
    const item = timeline[index]
    if (item.node && item.event === 'node_started') return item.node
  }
  return ''
}

/**
 * 把增量事件合并进已有事件序列。
 *
 * 轮询走 `?after_seq=N` 只取新事件，因此这里必须**累加而不是替换**：
 * 直接赋值会把已经渲染出来的历史事件抹掉，页面看起来像"每次轮询都重新开始"。
 * 按 sequence 去重并排序；缺失 sequence 的事件追加到末尾。
 */
export function mergeRunEvents(
  existing: TraceEvent[] | undefined,
  incoming: TraceEvent[] | undefined
): TraceEvent[] {
  const bySequence = new Map<number, TraceEvent>()
  const withoutSequence: TraceEvent[] = []

  const absorb = (events: TraceEvent[] | undefined, replace: boolean) => {
    for (const event of Array.isArray(events) ? events : []) {
      const sequence = event.sequence
      if (typeof sequence === 'number') {
        if (!replace && bySequence.has(sequence)) continue
        bySequence.set(sequence, event)
      } else {
        withoutSequence.push(event)
      }
    }
  }

  absorb(existing, true)
  absorb(incoming, false)

  const merged = [...bySequence.values()].sort(
    (left, right) => (left.sequence ?? 0) - (right.sequence ?? 0)
  )
  return [...merged, ...withoutSequence]
}

/** 已渲染事件里的最大 sequence，用作下一次增量请求的游标 */
export function lastSequence(events: TraceEvent[] | undefined): number {
  let max = 0
  for (const event of Array.isArray(events) ? events : []) {
    const sequence = event.sequence
    if (typeof sequence === 'number' && sequence > max) max = sequence
  }
  return max
}


// ============================================================================
// 节点 → 子任务 两级时间轴
//
// 节点条本身只告诉我们"这个节点跑了 43.5 秒"，看不出这 43.5 秒里在干什么。
// 子任务泳道把节点内部的 span（LLM 调用、高德检索、天气等）逐条画出来，
// 于是"并发发出 → 一条条返回 → 节点变绿"这个过程就能被看见。
//
// 数据全部来自已有事件，不需要后端新增任何东西。
// ============================================================================

/** 时间轴上的一个子任务条（节点内部的 span） */
export interface TraceSubLane {
  /** 稳定 key：span 缺失时回退到 component+开始时间 */
  key: string
  component: string
  kind: string
  provider: string
  startMs: number
  endMs: number
  durationMs: number
  leftPercent: number
  widthPercent: number
  /** 已结束 / 仍在跑 */
  running: boolean
  failed: boolean
  errorCode: string
  detail: string
  /**
   * 从节点根 span 到该子任务的完整调用链（含自身）。
   *
   * 界面上子任务名会截断，而真正需要知道的信息是"这层是谁在等谁"：
   * planner.context_collection → planner.tool.venue_results →
   * planner.llm.search → tool.amap.mcp.agent_maps_text_search。
   */
  chain: string[]
  /**
   * 是否真实打到外部供应商。
   *
   * 判据是 `transport`（rest/mcp/stdio），**不是 provider**：LLM span 同样带
   * `provider=auto`（那是模型厂商标识），用 provider 判定会把
   * `planner.llm.search` 误标成外部接口调用。
   *
   * 这是本项目最关键的一条区分：`planner.llm.search` 要跑 30 多秒，而它内部
   * 真正的高德调用只要 250ms —— 时间花在"包着工具的模型"上，不在接口上。
   */
  external: boolean
}

/** 一个节点行：节点条 + 其内部子任务 */
export interface TraceNodeLane extends TraceTimelineBar {
  /** 层号，1 起（用于显示 1/5 这种进度） */
  index: number
  total: number
  children: TraceSubLane[]
}

interface _SpanRecord {
  spanId: string
  parentId: string
  component: string
  kind: string
  provider: string
  /** rest / mcp / stdio —— 只有真实打到供应商的调用才有 */
  transport: string
  status: string
  errorCode: string
  detail: string
  startMs: number | null
  endMs: number | null
}

/**
 * 节点对应的根 span component。
 *
 * 节点的子任务是通过 span 的 parent 链归属的，而不是靠时间窗猜测：
 * 靠时间窗会把并发节点的子任务算错，靠 parent 链则与后端 span 嵌套关系一致。
 */
const NODE_ROOT_COMPONENTS: Record<string, string> = {
  intent_resolution: 'planner.intent_parse',
  context_collection: 'planner.context_collection',
  plan_generation: 'planner.plan_generation',
  poi_grounding: 'planner.poi_grounding',
  validation: 'planner.validator',
  repair: 'planner.repair',
}

function _collectSpans(events: TraceEvent[] | undefined): Map<string, _SpanRecord> {
  const spans = new Map<string, _SpanRecord>()
  for (const event of Array.isArray(events) ? events : []) {
    if (event.event !== 'span_started' && event.event !== 'span_completed') continue
    const metadata = event.metadata || {}
    const spanId = typeof metadata.span_id === 'string' ? metadata.span_id : ''
    if (!spanId) continue
    const record =
      spans.get(spanId) ||
      {
        spanId,
        parentId: typeof metadata.parent_span_id === 'string' ? metadata.parent_span_id : '',
        component: event.component || '',
        kind: String(metadata.kind || ''),
        provider: String(metadata.provider || ''),
        transport: String(metadata.transport || ''),
        status: 'ok',
        errorCode: '',
        detail: '',
        startMs: null,
        endMs: null,
      }
    if (event.event === 'span_started') {
      record.startMs = typeof event.elapsed_ms === 'number' ? event.elapsed_ms : null
      if (metadata.kind) record.kind = String(metadata.kind)
      if (metadata.provider) record.provider = String(metadata.provider)
      if (metadata.transport) record.transport = String(metadata.transport)
    } else {
      record.endMs = typeof event.elapsed_ms === 'number' ? event.elapsed_ms : null
      record.status = event.status || 'ok'
      record.errorCode = event.error_code || ''
      const detail = metadata.tool_error_detail
      record.detail = typeof detail === 'string' ? detail : ''
    }
    spans.set(spanId, record)
  }
  return spans
}

function _isDescendant(
  span: _SpanRecord,
  rootSpanId: string,
  bySpanId: Map<string, _SpanRecord>
): boolean {
  let cursor = span.parentId
  let hops = 0
  while (cursor && hops < 12) {
    if (cursor === rootSpanId) return true
    const parent = bySpanId.get(cursor)
    cursor = parent ? parent.parentId : ''
    hops += 1
  }
  return false
}

function _ancestorChain(
  span: _SpanRecord,
  bySpanId: Map<string, _SpanRecord>,
  stopAtSpanId: string
): string[] {
  /** 自身 → 祖先（含节点根 span），用于展示"谁在等谁"。 */
  const chain: string[] = [span.component || 'unknown']
  let cursor = span.parentId
  let hops = 0
  while (cursor && hops < 12) {
    const parent = bySpanId.get(cursor)
    if (!parent) break
    chain.push(parent.component || 'unknown')
    if (cursor === stopAtSpanId) break
    cursor = parent.parentId
    hops += 1
  }
  return chain.reverse()
}

function _toSubLane(
  span: _SpanRecord,
  axisMs: number,
  bySpanId: Map<string, _SpanRecord>,
  rootSpanId: string
): TraceSubLane | null {
  if (span.startMs === null) return null
  // 未结束的子任务按轴末端截断，表示"还在跑"——这正是排查卡住时最需要看到的
  const endMs = span.endMs === null ? axisMs : span.endMs
  const durationMs = Math.max(0, endMs - span.startMs)
  return {
    key: span.spanId,
    component: span.component || 'unknown',
    kind: span.kind,
    provider: span.provider,
    startMs: span.startMs,
    endMs,
    durationMs,
    leftPercent: axisMs > 0 ? (span.startMs / axisMs) * 100 : 0,
    widthPercent: axisMs > 0 ? Math.max(0.5, (durationMs / axisMs) * 100) : 0,
    running: span.endMs === null,
    failed: span.status === 'error' || span.status === 'degraded',
    errorCode: span.errorCode,
    detail: span.detail,
    chain: _ancestorChain(span, bySpanId, rootSpanId),
    external: Boolean(span.transport),
  }
}

/** 真实外部调用的总耗时与次数，用于回答"时间到底花在接口还是模型上" */
export function externalCallSummary(lane: TraceNodeLane): {
  externalMs: number
  externalCount: number
  modelMs: number
  modelCount: number
} {
  let externalMs = 0
  let externalCount = 0
  let modelMs = 0
  let modelCount = 0
  for (const child of lane.children) {
    if (child.external) {
      externalMs += child.durationMs
      externalCount += 1
    } else if (child.kind === 'llm') {
      modelMs += child.durationMs
      modelCount += 1
    }
  }
  return { externalMs, externalCount, modelMs, modelCount }
}

/**
 * 构建两级时间轴：每个节点一行，节点条内含其子任务。
 *
 * 参数 `axisMs` 与节点条共用同一条时间轴，因此子任务位置与节点条严格对齐。
 */
export function buildNodeLanes(
  timeline: TraceNodeTimelineItem[] | undefined,
  events: TraceEvent[] | undefined,
  totalMs: number
): TraceNodeLane[] {
  const bars = buildTimeline(timeline, totalMs)
  const axisMs = axisFor(
    bars.map((bar) => ({ startMs: bar.startMs, endMs: bar.endMs })),
    totalMs
  )
  const spans = _collectSpans(events)
  const nodeNames = Object.keys(NODE_ROOT_COMPONENTS)

  return bars.map((bar) => {
    const rootComponent = NODE_ROOT_COMPONENTS[bar.node]
    const rootSpan = rootComponent
      ? [...spans.values()].find((span) => span.component === rootComponent)
      : undefined

    const children: TraceSubLane[] = []
    if (rootSpan) {
      for (const span of spans.values()) {
        if (span.spanId === rootSpan.spanId) continue
        if (!_isDescendant(span, rootSpan.spanId, spans)) continue
        const lane = _toSubLane(span, axisMs, spans, rootSpan.spanId)
        if (lane) children.push(lane)
      }
    }
    children.sort((left, right) => left.startMs - right.startMs)

    return {
      ...bar,
      index: nodeNames.indexOf(bar.node) >= 0 ? nodeNames.indexOf(bar.node) + 1 : 0,
      total: nodeNames.length,
      children,
    }
  })
}

/** 子任务持续时间占父节点时长的比例，用于诊断"节点时间花在哪" */
export function longestChildShare(lane: TraceNodeLane): number {
  if (!lane.children.length || lane.durationMs <= 0) return 0
  const longest = lane.children.reduce(
    (max, child) => Math.max(max, child.durationMs),
    0
  )
  return Math.min(1, longest / lane.durationMs)
}

/** 把运行开始时间显示成 HH:MM:SS，避免把原始 ISO 串塞进列表 */
export function formatClock(iso: string): string {
  if (!iso) return '—'
  const parsed = new Date(iso)
  if (!Number.isNaN(parsed.getTime())) {
    return parsed.toLocaleTimeString('zh-CN', { hour12: false })
  }
  // 不可解析时只截取形如 11:22:33 的片段，绝不把整串塞进界面。
  const matched = iso.match(/\d{2}:\d{2}:\d{2}/)
  return matched ? matched[0] : iso.slice(0, 8)
}
