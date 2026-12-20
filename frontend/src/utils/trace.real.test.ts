/**
 * 用真实后端响应驱动前端纯函数的集成测试。
 *
 * fixture 由一次真实 fast 规划请求产生（后端 /api/observability/runs/{run_id}
 * 的原始响应），包含 45 条事件与 4 个节点。它存在的意义是：几何布局、诊断
 * 分组与 span 计数必须在真实数据形状上成立，而不是只在我构造的样本上成立。
 */

import { describe, expect, it } from 'vitest'

import fixture from './__fixtures__/real_trace_run.json'
import type { TraceRunDetailResponse, TraceRunListResponse } from '@/types'
import {
  buildAxisTicks,
  buildTimeline,
  currentNodeName,
  detailBreakdown,
  errorBreakdown,
  formatDuration,
  providerBreakdown,
  spanCounts,
  statusLabel,
  summarizeRun,
  toneForStatus,
  totalDurationMs,
} from './trace'

const detail = (fixture as unknown as { run_detail: TraceRunDetailResponse })
  .run_detail
const listing = (fixture as unknown as { run_list: TraceRunListResponse }).run_list

describe('真实 trace fixture 的形状前提', () => {
  it('fixture 是脱敏后的真实响应，且不含用户输入与城市', () => {
    const raw = JSON.stringify(fixture)
    for (const needle of ['玄武湖', '爸妈', '南京', '玄武区']) {
      expect(raw).not.toContain(needle)
    }
  })

  it('保留了本次运行的关键事实', () => {
    expect(detail.events.length).toBe(45)
    expect(detail.run.completed_nodes).toEqual([
      'intent_resolution',
      'context_collection',
      'plan_generation',
      'validation',
    ])
    expect(listing.runs[0].run_id).toBe(detail.run.run_id)
  })
})

describe('真实数据下的时间轴', () => {
  const total = totalDurationMs(detail.events, detail.run.duration_ms)
  const bars = buildTimeline(detail.derived.node_timeline, total)

  it('四个节点都能画成横条，且时长非负', () => {
    expect(bars).toHaveLength(4)
    expect(bars.map((bar) => bar.node)).toEqual([
      'intent_resolution',
      'context_collection',
      'plan_generation',
      'validation',
    ])
    for (const bar of bars) {
      expect(bar.durationMs).toBeGreaterThanOrEqual(0)
      expect(Number.isNaN(bar.durationMs)).toBe(false)
    }
  })

  it('横条按开始时间有序且不越界', () => {
    const starts = bars.map((bar) => bar.startMs)
    expect([...starts].sort((a, b) => a - b)).toEqual(starts)

    for (const bar of bars) {
      expect(bar.leftPercent).toBeGreaterThanOrEqual(0)
      expect(bar.leftPercent + bar.widthPercent).toBeLessThanOrEqual(101)
    }
  })

  it('耗时结构符合真实运行：intent 与 plan_generation 是两大段', () => {
    const byNode = Object.fromEntries(bars.map((bar) => [bar.node, bar.durationMs]))
    // 真实运行里 intent 约 12.5s、plan_generation 约 25.5s、context 约 0.66s
    expect(byNode.intent_resolution).toBeGreaterThan(10_000)
    expect(byNode.plan_generation).toBeGreaterThan(20_000)
    expect(byNode.context_collection).toBeLessThan(2_000)
    // 总时长约 38.8s
    expect(total).toBeGreaterThan(37_000)
    expect(total).toBeLessThan(40_000)
  })

  it('时间轴刻度覆盖整段运行且从 0 起算', () => {
    const ticks = buildAxisTicks(total, 5)
    expect(ticks[0]).toBe(0)
    expect(ticks[ticks.length - 1]).toBe(total)
    // 刻度文案在真实量级下仍是秒而不是 NaN
    expect(formatDuration(ticks[2])).toMatch(/s$|ms$/)
  })

  it('最后进入的节点是 validation（本次运行走完全部节点）', () => {
    expect(currentNodeName(detail.derived)).toBe('validation')
  })
})

describe('真实数据下的诊断', () => {
  it('把质检问题显示为 scenario_match 并带出分数', () => {
    const rows = detailBreakdown(detail.events)
    expect(rows).toHaveLength(1)
    expect(rows[0].code).toBe('scenario_match')
    expect(rows[0].count).toBe(1)

    const quality = detail.events.find(
      (event) => event.event === 'planner_quality_checked'
    )
    expect(quality?.status).toBe('error')
    expect(quality?.metadata.passed).toBe(false)
    expect(quality?.metadata.score).toBe(82)
  })

  it('顶层错误直方图与事件一致，且没有把成功运行误报为失败', () => {
    expect(errorBreakdown(detail.derived)).toEqual([
      { code: 'scenario_match', count: 1 },
    ])
    // 运行本身是 success，同时存在 1 个质检错误——这正是需要并排展示的事实
    expect(detail.run.status).toBe('success')
    expect(detail.run.error_count).toBe(1)
    expect(toneForStatus(detail.run.status)).toBe('success')
    expect(summarizeRun(detail.run).headline).toContain('scenario_match')
  })

  it('本次运行没有工具失败，因此供应商诊断为空（不是缺数据）', () => {
    expect(providerBreakdown(detail.derived)).toEqual([])
    expect(detail.derived.error_detail_histogram ?? {}).toEqual({})
  })

  it('没有未收尾的 span', () => {
    expect(detail.derived.dangling_spans).toEqual([])
  })
})

describe('真实数据下的 span 计数（评测口径）', () => {
  it('按 kind 计数且节点事件不参与', () => {
    const counts = spanCounts(detail.events)
    // 真实 fast 运行：4 个节点 span、2 次 LLM（intent + fast_selection）、9 个工具 span
    expect(counts.node).toBe(4)
    expect(counts.llm).toBe(2)
    expect(counts.tool).toBe(9)
  })

  it('工具 span 的构成可核对：4 次高德 POI 检索 + 1 次天气 + 4 个项目边界工具', () => {
    const toolSpans = detail.events.filter(
      (event) => event.event === 'span_completed' && event.metadata.kind === 'tool'
    )
    const byComponent = new Map<string, number>()
    for (const span of toolSpans) {
      byComponent.set(span.component, (byComponent.get(span.component) ?? 0) + 1)
    }
    expect(byComponent.get('tool.amap.rest.search_poi')).toBe(4)
    expect(byComponent.get('tool.amap.rest.get_weather')).toBe(1)
    expect(byComponent.get('planner.tool.venues')).toBe(1)
    expect(byComponent.get('planner.tool.restaurants')).toBe(1)
    expect(byComponent.get('planner.tool.weather_response')).toBe(1)
    expect(byComponent.get('planner.tool.availability_info')).toBe(1)
  })

  it('工具 span 总数不是评测里的 Tool Sessions 口径', () => {
    // Tool Sessions = 只计带 provider 的 provider_call span；
    // 固定回放评测中它为 0，而工具 span 总数不为 0。两者不能互相替代，
    // 因此页面上的标签是「工具 span」而不是「工具会话」。
    const providerCallSpans = detail.events.filter(
      (event) =>
        event.event === 'span_completed' &&
        event.metadata.kind === 'tool' &&
        event.metadata.scope === 'provider_call'
    )
    const allToolSpans = spanCounts(detail.events).tool
    expect(providerCallSpans).toHaveLength(5)
    expect(allToolSpans).toBe(9)
    expect(providerCallSpans.length).not.toBe(allToolSpans)
  })

  it('页面的 span 计数与后端 observability_summary 同一套过滤（契约）', () => {
    // 后端 evaluation/runner.py 的 tool_session_count = observability["tool"]["call_count"]，
    // 而 observability_summary() 只统计 event == "span_completed" 且 metadata.kind 匹配的 span。
    // 这里用同一套过滤在前端重算，确认两者逐项一致——若未来任一侧改了过滤条件，本测试会失败。
    const backendCounts = { node: 0, llm: 0, tool: 0 }
    for (const event of detail.events) {
      if (event.event !== 'span_completed') continue
      const kind = event.metadata?.kind
      if (kind === 'node' || kind === 'llm' || kind === 'tool') {
        backendCounts[kind as 'node' | 'llm' | 'tool'] += 1
      }
    }
    expect(spanCounts(detail.events)).toEqual(backendCounts)

    // 只有 span_completed 参与计数：span_started 数量相同但不算
    const started = detail.events.filter((event) => event.event === 'span_started')
    const completed = detail.events.filter((event) => event.event === 'span_completed')
    expect(started.length).toBe(completed.length)
    const totalCounted =
      backendCounts.node + backendCounts.llm + backendCounts.tool
    expect(totalCounted).toBe(completed.length)

    // 节点生命周期事件不是 span，改动它们不会动摇上面的数字
    const lifecycle = detail.events.filter((event) =>
      ['node_started', 'node_completed', 'node_rejected', 'run_state_changed'].includes(
        event.event
      )
    )
    expect(lifecycle.length).toBeGreaterThan(0)
    expect(spanCounts([...detail.events])).toEqual(
      spanCounts(detail.events.filter((event) => !lifecycle.includes(event)))
    )
  })

  it('节点生命周期事件不影响计数（它们不是 span）', () => {
    const nodeEvents = detail.events.filter((event) =>
      ['node_started', 'node_completed', 'run_state_changed'].includes(event.event)
    )
    expect(nodeEvents.length).toBeGreaterThan(0)

    const counts = spanCounts(detail.events)
    const withoutNodeEvents = spanCounts(
      detail.events.filter((event) => !nodeEvents.includes(event))
    )
    expect(withoutNodeEvents).toEqual(counts)
  })

  it('状态标签覆盖真实出现的状态值', () => {
    const statuses = new Set(detail.events.map((event) => event.status))
    for (const status of statuses) {
      expect(statusLabel(status)).not.toBe('')
    }
    expect(statusLabel(detail.run.status)).toBe('成功')
  })
})
