import { describe, expect, it } from 'vitest'

import type { TraceEvent, TraceNodeTimelineItem, TraceRunSummary } from '@/types'
import {
  buildAxisTicks,
  buildNodeLanes,
  buildTimeline,
  currentNodeName,
  detailBreakdown,
  detailLabel,
  errorBreakdown,
  formatClock,
  formatDuration,
  groupForEvent,
  hasDanglingSpans,
  lastSequence,
  longestChildShare,
  mergeRunEvents,
  providerBreakdown,
  statusLabel,
  summarizeRun,
  toneForStatus,
  totalDurationMs,
} from './trace'

const nodeEvent = (
  event: string,
  node: string,
  elapsed: number,
  errorCode = ''
): TraceNodeTimelineItem => ({
  event,
  node,
  elapsed_ms: elapsed,
  status: errorCode ? 'error' : 'ok',
  error_code: errorCode,
})

describe('toneForStatus', () => {
  it.each([
    ['success', 'success'],
    ['ok', 'success'],
    ['error', 'error'],
    ['failed', 'error'],
    ['degraded', 'warn'],
    ['skipped', 'warn'],
    ['canceled', 'warn'],
    ['running', 'running'],
    ['', 'neutral'],
  ])('把 %s 映射为 %s', (status, expected) => {
    expect(toneForStatus(status)).toBe(expected)
  })

  it('degraded 必须区别于 error，避免降级被误报成崩溃', () => {
    expect(toneForStatus('degraded')).not.toBe(toneForStatus('error'))
  })
})

describe('formatDuration', () => {
  it('毫秒、秒、分钟三种量级都可读', () => {
    expect(formatDuration(187)).toBe('187ms')
    expect(formatDuration(15337.8)).toBe('15.34s')
    expect(formatDuration(95_000)).toBe('1m35s')
  })

  it('未知值不回退成 0', () => {
    expect(formatDuration(null)).toBe('—')
    expect(formatDuration(undefined)).toBe('—')
    expect(formatDuration(Number.NaN)).toBe('—')
  })
})

describe('formatClock', () => {
  it('把 ISO 串转成时钟时间', () => {
    expect(formatClock('2026-09-12T09:15:25.467408+00:00')).toMatch(/^\d{2}:\d{2}:\d{2}$/)
  })

  it('不可解析时退回原串的时分秒片段而不是抛错', () => {
    expect(formatClock('not-a-date-but-11:22:33')).toBe('11:22:33')
    expect(formatClock('')).toBe('—')
  })
})

describe('buildTimeline', () => {
  it('把 started/completed 配对成带几何位置的横条', () => {
    const bars = buildTimeline(
      [
        nodeEvent('node_started', 'intent_resolution', 36.53),
        nodeEvent('node_completed', 'intent_resolution', 14715.98),
        nodeEvent('node_started', 'context_collection', 14716.13),
        nodeEvent('node_completed', 'context_collection', 15337.8),
      ],
      35266
    )

    expect(bars).toHaveLength(2)
    expect(bars[0].node).toBe('intent_resolution')
    expect(bars[0].durationMs).toBeCloseTo(14679.45, 1)
    expect(bars[0].leftPercent).toBeCloseTo(0.1, 1)
    expect(bars[1].node).toBe('context_collection')
    expect(bars[1].leftPercent).toBeGreaterThan(bars[0].leftPercent)
  })

  it('只有 start 的节点画到轴末端并标记为 running', () => {
    const bars = buildTimeline(
      [
        nodeEvent('node_started', 'plan_generation', 15338.04),
        nodeEvent('node_started', 'validation', 35261.68),
      ],
      35266
    )

    expect(bars).toHaveLength(2)
    expect(bars.every((bar) => bar.kind === 'running')).toBe(true)
    expect(bars[1].endMs).toBe(35266)
    expect(bars[1].widthPercent).toBeLessThan(1)
  })

  it('空的或缺失时间轴不会崩，返回空数组', () => {
    expect(buildTimeline(undefined, 1000)).toEqual([])
    expect(buildTimeline([], 1000)).toEqual([])
  })

  it('节点被拒绝时保留错误码，便于定位顺序或并发问题', () => {
    const bars = buildTimeline(
      [nodeEvent('node_rejected', 'poi_grounding', 120, 'NODE_MODE_NOT_SUPPORTED')],
      1000
    )

    expect(bars).toHaveLength(1)
    expect(bars[0].failed).toBe(true)
    expect(bars[0].errorCode).toBe('NODE_MODE_NOT_SUPPORTED')
  })

  it('时长为零的运行不会产生除零或 NaN 宽度', () => {
    const bars = buildTimeline(
      [nodeEvent('node_started', 'a', 0), nodeEvent('node_completed', 'a', 0)],
      0
    )
    expect(bars[0].widthPercent).toBeGreaterThan(0)
    expect(Number.isNaN(bars[0].widthPercent)).toBe(false)
  })
})

describe('buildAxisTicks', () => {
  it('产生 count+1 个从 0 开始的刻度', () => {
    const ticks = buildAxisTicks(10_000, 4)
    expect(ticks).toHaveLength(5)
    expect(ticks[0]).toBe(0)
    expect(ticks[4]).toBe(10_000)
  })

  it('零时长轴仍有可用刻度', () => {
    expect(buildAxisTicks(0, 2)).toEqual([0, 0.5, 1])
  })
})

describe('groupForEvent', () => {
  const event = (name: string, kind?: string): TraceEvent => ({
    sequence: 1,
    timestamp: '',
    elapsed_ms: 1,
    event: name,
    component: 'c',
    status: 'ok',
    error_code: '',
    duration_ms: null,
    metadata: kind ? { kind } : {},
  })

  it('按事件名与 span kind 归组', () => {
    expect(groupForEvent(event('run_started'))).toBe('lifecycle')
    expect(groupForEvent(event('planner_degraded'))).toBe('lifecycle')
    expect(groupForEvent(event('node_started'))).toBe('node')
    expect(groupForEvent(event('span_completed', 'tool'))).toBe('tool')
    expect(groupForEvent(event('span_completed', 'llm'))).toBe('llm')
    expect(groupForEvent(event('span_completed', 'node'))).toBe('span')
    expect(groupForEvent(event('planner_quality_checked'))).toBe('span')
    expect(groupForEvent(event('planner_progress'))).toBe('other')
  })
})

describe('errorBreakdown 与 providerBreakdown', () => {
  it('按次数倒序，未分类错误不会被隐藏', () => {
    const rows = errorBreakdown({
      error_code_histogram: { TOOL_UNAVAILABLE: 1, scenario_match: 3, UNCLASSIFIED: 1 },
      failed_provider_operations: {},
      failed_call_count: 0,
      average_failed_duration_ms: null,
      node_timeline: [],
      dangling_spans: [],
      retryable_failure_count: 0,
      observed_retry_count: 0,
    })

    expect(rows[0]).toEqual({ code: 'scenario_match', count: 3 })
    expect(rows.map((row) => row.code)).toContain('UNCLASSIFIED')
  })

  it('缺失 derived 时返回空数组而不是抛错', () => {
    expect(errorBreakdown(undefined)).toEqual([])
    expect(providerBreakdown(undefined)).toEqual([])
    expect(hasDanglingSpans(undefined)).toBe(false)
  })

  it('供应商维度按 provider 与 operation 排序', () => {
    const rows = providerBreakdown({
      error_code_histogram: {},
      failed_provider_operations: {
        amap: { search_poi: 2, get_weather: 1 },
        smart_horse: { assess_place_candidates: 1 },
      },
      failed_call_count: 4,
      average_failed_duration_ms: 200,
      node_timeline: [],
      dangling_spans: [],
      retryable_failure_count: 0,
      observed_retry_count: 0,
    })

    expect(rows.map((row) => row.provider)).toEqual(['amap', 'smart_horse'])
    expect(rows[0].operations[0]).toEqual({ operation: 'search_poi', count: 2 })
  })

  it('未配对的 span 会被识别出来', () => {
    expect(
      hasDanglingSpans({
        error_code_histogram: {},
        failed_provider_operations: {},
        failed_call_count: 0,
        average_failed_duration_ms: null,
        node_timeline: [],
        dangling_spans: [{ span_id: 'span_1', component: 'planner.context' }],
        retryable_failure_count: 0,
        observed_retry_count: 0,
      })
    ).toBe(true)
  })
})

describe('totalDurationMs 与 currentNodeName', () => {
  const event = (elapsed: number | null, name = 'span_completed'): TraceEvent => ({
    sequence: 1,
    timestamp: '',
    elapsed_ms: elapsed,
    event: name,
    component: 'c',
    status: 'ok',
    error_code: '',
    duration_ms: null,
    metadata: {},
  })

  it('优先使用服务端摘要时长', () => {
    expect(totalDurationMs([event(100)], 35266)).toBe(35266)
  })

  it('摘要缺失时取最后一个可用 elapsed', () => {
    expect(totalDurationMs([event(10), event(4242)], null)).toBe(4242)
    expect(totalDurationMs([event(10), event(null)], null)).toBe(10)
  })

  it('完全没有数据时返回 0 而不是 NaN', () => {
    expect(totalDurationMs(undefined, null)).toBe(0)
    expect(totalDurationMs([], undefined)).toBe(0)
  })

  it('取最后一个 node_started 作为"卡在哪"的提示', () => {
    expect(
      currentNodeName({
        error_code_histogram: {},
        failed_provider_operations: {},
        failed_call_count: 0,
        average_failed_duration_ms: null,
        node_timeline: [
          nodeEvent('node_started', 'intent_resolution', 1),
          nodeEvent('node_completed', 'intent_resolution', 2),
          nodeEvent('node_started', 'plan_generation', 3),
        ],
        dangling_spans: [],
        retryable_failure_count: 0,
        observed_retry_count: 0,
      })
    ).toBe('plan_generation')

    expect(currentNodeName(undefined)).toBe('')
  })
})

describe('detailLabel', () => {
  it('通用子分类有中文说明', () => {
    expect(detailLabel('READ_TIMEOUT')).toContain('读超时')
    expect(detailLabel('DNS_FAILURE')).toContain('连接建立失败')
  })

  it('高德业务错误码能直接说清原因', () => {
    expect(detailLabel('INVALID_USER_KEY')).toContain('高德 Key 无效')
    expect(detailLabel('CUQPS_HAS_EXCEEDED_THE_LIMIT')).toContain('QPS 超限')
    expect(detailLabel('DAILY_QUERY_OVER_LIMIT')).toContain('调用量已用尽')
  })

  it('未登记的码原样展示而不是隐藏', () => {
    expect(detailLabel('SOME_FUTURE_CODE')).toBe('SOME_FUTURE_CODE')
  })
})

describe('detailBreakdown', () => {
  const failed = (
    code: string,
    detail: string,
    name = 'span_completed',
    status = 'error'
  ): TraceEvent => ({
    sequence: 1,
    timestamp: '',
    elapsed_ms: 1,
    event: name,
    component: 'tool.amap.rest.search_poi',
    status,
    error_code: code,
    duration_ms: 12,
    metadata: detail ? { tool_error_detail: detail } : {},
  })

  it('把顶层错误码与安全子分类组织成两级', () => {
    const rows = detailBreakdown([
      failed('TOOL_UNAVAILABLE', 'READ_TIMEOUT'),
      failed('TOOL_UNAVAILABLE', 'CONNECT_TIMEOUT'),
      failed('TOOL_TIMEOUT', 'PROCESS_START_FAILED'),
    ])

    expect(rows[0].code).toBe('TOOL_UNAVAILABLE')
    expect(rows[0].count).toBe(2)
    expect(rows[0].details.map((item) => item.detail).sort()).toEqual([
      'CONNECT_TIMEOUT',
      'READ_TIMEOUT',
    ])
    expect(rows[1]).toEqual({
      code: 'TOOL_TIMEOUT',
      count: 1,
      details: [{ detail: 'PROCESS_START_FAILED', count: 1 }],
    })
  })

  it('终态事件不重复计入，避免一次失败被数两次', () => {
    const rows = detailBreakdown([
      failed('TimeoutError', '', 'run_finalized'),
      failed('TimeoutError', '', 'run_completed'),
      failed('TimeoutError', '', 'planner_degraded', 'degraded'),
    ])

    expect(rows).toEqual([{ code: 'TimeoutError', count: 1, details: [] }])
  })

  it('没有子分类时仍保留顶层错误码，未分类错误不被隐藏', () => {
    const rows = detailBreakdown([failed('scenario_match', '')])
    expect(rows).toEqual([{ code: 'scenario_match', count: 1, details: [] }])

    const unclassified = detailBreakdown([
      { ...failed('', ''), error_code: '' },
    ])
    expect(unclassified[0].code).toBe('UNCLASSIFIED')
  })

  it('缺失事件序列时返回空数组', () => {
    expect(detailBreakdown(undefined)).toEqual([])
    expect(detailBreakdown([])).toEqual([])
  })
})

describe('mergeRunEvents / lastSequence', () => {
  const ev = (sequence: number, name = 'span_completed'): TraceEvent => ({
    sequence,
    timestamp: '',
    elapsed_ms: sequence * 10,
    event: name,
    component: 'c',
    status: 'ok',
    error_code: '',
    duration_ms: null,
    metadata: {},
  })

  it('增量事件累加而不是替换', () => {
    const merged = mergeRunEvents([ev(1), ev(2)], [ev(3), ev(4)])
    expect(merged.map((e) => e.sequence)).toEqual([1, 2, 3, 4])
  })

  it('重复 sequence 不产生重复条目（轮询可能重叠）', () => {
    const merged = mergeRunEvents([ev(1), ev(2)], [ev(2), ev(3)])
    expect(merged.map((e) => e.sequence)).toEqual([1, 2, 3])
    expect(merged).toHaveLength(3)
  })

  it('乱序到达时按 sequence 排序', () => {
    const merged = mergeRunEvents([ev(2)], [ev(4), ev(3)])
    expect(merged.map((e) => e.sequence)).toEqual([2, 3, 4])
  })

  it('空的既有序列也能工作（首次加载）', () => {
    expect(mergeRunEvents(undefined, [ev(1)]).map((e) => e.sequence)).toEqual([1])
    expect(mergeRunEvents([ev(1)], undefined).map((e) => e.sequence)).toEqual([1])
    expect(mergeRunEvents(undefined, undefined)).toEqual([])
  })

  it('缺失 sequence 的事件追加到末尾而不是丢弃', () => {
    const noSeq: TraceEvent = { ...ev(0), sequence: null }
    const merged = mergeRunEvents([ev(1)], [noSeq])
    expect(merged).toHaveLength(2)
    expect(merged[1].sequence).toBeNull()
  })

  it('lastSequence 取最大值，空序列为 0', () => {
    expect(lastSequence([ev(1), ev(7), ev(3)])).toBe(7)
    expect(lastSequence([])).toBe(0)
    expect(lastSequence(undefined)).toBe(0)
  })
})

describe('summarizeRun 与 statusLabel', () => {
  const run: TraceRunSummary = {
    run_id: 'run_1',
    started_at: '2026-09-12T09:15:25.467408+00:00',
    execution_mode: 'fast',
    status: 'success',
    final_event: 'run_finalized',
    error_code: 'scenario_match',
    plan_id: 'plan_1',
    event_count: 45,
    error_count: 2,
    duration_ms: 35266,
    completed_nodes: ['intent_resolution', 'context_collection'],
  }

  it('有失败时标题直接给出错误码，而不是笼统的“成功”', () => {
    const summary = summarizeRun(run)
    expect(summary.tone).toBe('success')
    expect(summary.headline).toContain('scenario_match')
    expect(summary.headline).toContain('2')
  })

  it('无错误且未结束的运行明确标注仍在运行', () => {
    const summary = summarizeRun({ ...run, status: 'running', error_count: 0 })
    expect(summary.tone).toBe('running')
    expect(summary.headline).toBe('仍在运行')
  })

  it('常见状态都有中文标签', () => {
    expect(statusLabel('degraded')).toBe('降级')
    expect(statusLabel('canceled')).toBe('已取消')
    expect(statusLabel('weird')).toBe('weird')
  })
})

describe('buildNodeLanes（两级时间轴）', () => {
  const spanEvent = (
    event: string,
    spanId: string,
    parentId: string,
    component: string,
    elapsed: number,
    kind = 'node',
    extra: Record<string, unknown> = {}
  ): TraceEvent => ({
    sequence: elapsed,
    timestamp: '',
    elapsed_ms: elapsed,
    event,
    component,
    status: (extra.status as string) || 'ok',
    error_code: (extra.error_code as string) || '',
    duration_ms: null,
    metadata: { span_id: spanId, parent_span_id: parentId, kind, ...extra },
  })

  const node = (
    event: string,
    name: string,
    elapsed: number
  ): TraceNodeTimelineItem => ({
    event,
    node: name,
    elapsed_ms: elapsed,
    status: 'ok',
    error_code: '',
  })

  it('把节点内部 span 按 parent 链归属到对应节点', () => {
    const timeline = [
      node('node_started', 'context_collection', 100),
      node('node_completed', 'context_collection', 1000),
    ]
    const events = [
      spanEvent('span_started', 'root', '', 'planner.context_collection', 100),
      spanEvent('span_completed', 'root', '', 'planner.context_collection', 1000),
      // 直接子任务
      spanEvent('span_started', 'a', 'root', 'planner.llm.search', 120, 'llm', { provider: 'auto' }),
      spanEvent('span_completed', 'a', 'root', 'planner.llm.search', 800, 'llm'),
      // 孙任务（多层嵌套）也要归到同一个节点
      spanEvent('span_started', 'b', 'a', 'tool.amap.mcp.agent_maps_text_search', 200, 'tool', { provider: 'amap' }),
      spanEvent('span_completed', 'b', 'a', 'tool.amap.mcp.agent_maps_text_search', 300, 'tool'),
    ]

    const lanes = buildNodeLanes(timeline, events, 1000)
    expect(lanes).toHaveLength(1)
    expect(lanes[0].node).toBe('context_collection')
    expect(lanes[0].children.map((c) => c.component).sort()).toEqual([
      'planner.llm.search',
      'tool.amap.mcp.agent_maps_text_search',
    ])
  })

  it('别的节点的子任务不会被算进来', () => {
    const timeline = [
      node('node_started', 'intent_resolution', 10),
      node('node_completed', 'intent_resolution', 100),
      node('node_started', 'context_collection', 100),
      node('node_completed', 'context_collection', 1000),
    ]
    const events = [
      spanEvent('span_started', 'i', '', 'planner.intent_parse', 10),
      spanEvent('span_completed', 'i', '', 'planner.intent_parse', 100),
      spanEvent('span_started', 'ic', 'i', 'planner.llm.intent', 20, 'llm'),
      spanEvent('span_completed', 'ic', 'i', 'planner.llm.intent', 90, 'llm'),
      spanEvent('span_started', 'c', '', 'planner.context_collection', 100),
      spanEvent('span_completed', 'c', '', 'planner.context_collection', 1000),
    ]

    const lanes = buildNodeLanes(timeline, events, 1000)
    const intent = lanes.find((l) => l.node === 'intent_resolution')!
    const context = lanes.find((l) => l.node === 'context_collection')!
    expect(intent.children.map((c) => c.component)).toEqual(['planner.llm.intent'])
    expect(context.children).toEqual([])
  })

  it('未结束的子任务按轴末端截断并标记 running', () => {
    const timeline = [
      node('node_started', 'context_collection', 0),
      node('node_completed', 'context_collection', 1000),
    ]
    const events = [
      spanEvent('span_started', 'root', '', 'planner.context_collection', 0),
      spanEvent('span_completed', 'root', '', 'planner.context_collection', 1000),
      spanEvent('span_started', 'x', 'root', 'tool.amap.rest.search_poi', 500, 'tool', { provider: 'amap' }),
    ]

    const lanes = buildNodeLanes(timeline, events, 1000)
    const child = lanes[0].children[0]
    expect(child.running).toBe(true)
    expect(child.endMs).toBe(1000)
    expect(child.durationMs).toBe(500)
  })

  it('子任务按开始时间排序，便于看出"并发发出、先后返回"', () => {
    const timeline = [
      node('node_started', 'context_collection', 0),
      node('node_completed', 'context_collection', 1000),
    ]
    const events = [
      spanEvent('span_started', 'root', '', 'planner.context_collection', 0),
      spanEvent('span_completed', 'root', '', 'planner.context_collection', 1000),
      spanEvent('span_started', 'late', 'root', 'planner.llm.search', 700, 'llm'),
      spanEvent('span_completed', 'late', 'root', 'planner.llm.search', 900, 'llm'),
      spanEvent('span_started', 'early', 'root', 'planner.llm.search', 100, 'llm'),
      spanEvent('span_completed', 'early', 'root', 'planner.llm.search', 800, 'llm'),
    ]

    const children = buildNodeLanes(timeline, events, 1000)[0].children
    expect(children.map((c) => c.startMs)).toEqual([100, 700])
    // 并发时长的先后落幕：early 结束得比 late 早
    expect(children[0].endMs).toBe(800)
    expect(children[1].endMs).toBe(900)
  })

  it('失败的子任务带上错误码与子分类', () => {
    const timeline = [
      node('node_started', 'context_collection', 0),
      node('node_completed', 'context_collection', 1000),
    ]
    const events = [
      spanEvent('span_started', 'root', '', 'planner.context_collection', 0),
      spanEvent('span_completed', 'root', '', 'planner.context_collection', 1000),
      spanEvent('span_started', 'f', 'root', 'tool.amap.rest.search_poi', 100, 'tool', { provider: 'amap' }),
      spanEvent('span_completed', 'f', 'root', 'tool.amap.rest.search_poi', 190, 'tool', {
        status: 'error',
        error_code: 'TOOL_PROVIDER_REJECTED',
        tool_error_detail: 'CUQPS_HAS_EXCEEDED_THE_LIMIT',
      }),
    ]

    const child = buildNodeLanes(timeline, events, 1000)[0].children[0]
    expect(child.failed).toBe(true)
    expect(child.errorCode).toBe('TOOL_PROVIDER_REJECTED')
    expect(child.detail).toBe('CUQPS_HAS_EXCEEDED_THE_LIMIT')
  })

  it('没有事件时只返回节点条，不报错', () => {
    const timeline = [
      node('node_started', 'validation', 0),
      node('node_completed', 'validation', 5),
    ]
    const lanes = buildNodeLanes(timeline, [], 100)
    expect(lanes).toHaveLength(1)
    expect(lanes[0].children).toEqual([])
  })

  it('节点条与子任务使用同一条时间轴，位置可直接比较', () => {
    const timeline = [
      node('node_started', 'context_collection', 500),
      node('node_completed', 'context_collection', 1000),
    ]
    const events = [
      spanEvent('span_started', 'root', '', 'planner.context_collection', 500),
      spanEvent('span_completed', 'root', '', 'planner.context_collection', 1000),
      spanEvent('span_started', 'x', 'root', 'planner.llm.search', 500, 'llm'),
      spanEvent('span_completed', 'x', 'root', 'planner.llm.search', 1000, 'llm'),
    ]

    const lanes = buildNodeLanes(timeline, events, 1000)
    // 时间轴取 1000ms：子任务从 500ms 开始 = 50%
    expect(lanes[0].children[0].leftPercent).toBeCloseTo(50, 5)
    expect(lanes[0].leftPercent).toBeCloseTo(50, 5)
  })

  it('longestChildShare 反映节点时间被单个子任务占了多少', () => {
    const timeline = [
      node('node_started', 'context_collection', 0),
      node('node_completed', 'context_collection', 1000),
    ]
    const events = [
      spanEvent('span_started', 'root', '', 'planner.context_collection', 0),
      spanEvent('span_completed', 'root', '', 'planner.context_collection', 1000),
      spanEvent('span_started', 'x', 'root', 'planner.llm.search', 0, 'llm'),
      spanEvent('span_completed', 'x', 'root', 'planner.llm.search', 500, 'llm'),
    ]
    expect(longestChildShare(buildNodeLanes(timeline, events, 1000)[0])).toBeCloseTo(0.5, 5)
  })
})
