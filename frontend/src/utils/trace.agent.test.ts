/**
 * 用真实 agent 模式运行（75 条事件、5 个节点、最短节点 43 秒）驱动两级时间轴。
 *
 * 这份 fixture 的存在意义：fast 运行的上下文节点只有几百毫秒、几乎没有子调用，
 * 无法证明"节点内部逐条可见"。agent 运行才是用户抱怨"卡住几十秒"的那种场景。
 */

import { describe, expect, it } from 'vitest'

import fixture from './__fixtures__/real_agent_run.json'
import type { TraceRunDetailResponse } from '@/types'
import {
  buildNodeLanes,
  externalCallSummary,
  longestChildShare,
  totalDurationMs,
} from './trace'

const detail = (fixture as unknown as { run_detail: TraceRunDetailResponse }).run_detail

describe('真实 agent 运行下的两级时间轴', () => {
  const total = totalDurationMs(detail.events, detail.run.duration_ms)
  const lanes = buildNodeLanes(detail.derived.node_timeline, detail.events, total)

  it('fixture 是真实的 agent 长运行', () => {
    expect(detail.run.execution_mode).toBe('agent')
    expect(detail.run.completed_nodes).toHaveLength(5)
    expect(total).toBeGreaterThan(60_000)
  })

  it('上下文节点内部有大量子调用，不是一片空白', () => {
    const context = lanes.find((lane) => lane.node === 'context_collection')!
    expect(context).toBeDefined()
    expect(context.durationMs).toBeGreaterThan(30_000)
    // 真实数据里这个节点内部有 LLM 并发搜索 + 高德检索 + 天气等
    expect(context.children.length).toBeGreaterThanOrEqual(8)
  })

  it('子调用覆盖 LLM 与工具两类，且带 provider', () => {
    const context = lanes.find((lane) => lane.node === 'context_collection')!
    const kinds = new Set(context.children.map((child) => child.kind))
    expect(kinds.has('llm')).toBe(true)
    expect(kinds.has('tool')).toBe(true)
    expect(context.children.some((child) => child.provider === 'amap')).toBe(true)
  })

  it('子调用落在父节点的时间范围之内', () => {
    const context = lanes.find((lane) => lane.node === 'context_collection')!
    for (const child of context.children) {
      expect(child.startMs).toBeGreaterThanOrEqual(context.startMs - 1)
      expect(child.endMs).toBeLessThanOrEqual(context.endMs + 1)
    }
  })

  it('并发发出、先后返回：同一 component 的多次调用结束时间不同', () => {
    const context = lanes.find((lane) => lane.node === 'context_collection')!
    const searches = context.children.filter(
      (child) => child.component === 'planner.llm.search'
    )
    expect(searches.length).toBeGreaterThanOrEqual(3)
    const ends = new Set(searches.map((child) => Math.round(child.endMs)))
    // 若它们同时结束，说明"并发"这件事在界面上看不出来
    expect(ends.size).toBeGreaterThan(1)
  })

  it('最长子调用占掉节点时长的可观比例（说明时间花在哪）', () => {
    const context = lanes.find((lane) => lane.node === 'context_collection')!
    expect(longestChildShare(context)).toBeGreaterThan(0.3)
  })

  it('每个节点都能给出层号与总数，便于显示 3/5 这样的进度', () => {
    for (const lane of lanes) {
      expect(lane.index).toBeGreaterThan(0)
      expect(lane.total).toBe(6)
    }
  })

  it('已完成的运行里没有仍在进行的子调用', () => {
    for (const lane of lanes) {
      for (const child of lane.children) {
        expect(child.running).toBe(false)
      }
    }
  })
})

describe('调用链与来源区分', () => {
  const total = totalDurationMs(detail.events, detail.run.duration_ms)
  const lanes = buildNodeLanes(detail.derived.node_timeline, detail.events, total)
  const context = lanes.find((lane) => lane.node === 'context_collection')!

  it('子任务带上从节点根到自身的完整调用链', () => {
    const amapCalls = context.children.filter(
      (child) => child.component === 'tool.amap.mcp.agent_maps_text_search'
    )
    expect(amapCalls.length).toBeGreaterThan(0)
    for (const call of amapCalls) {
      // 链首固定是节点根 span，链尾是自身
      expect(call.chain[0]).toBe('planner.context_collection')
      expect(call.chain[call.chain.length - 1]).toBe(
        'tool.amap.mcp.agent_maps_text_search'
      )
      // 真实链路中间必须经过"包裹层 → 搜索 Agent(LLM)"，这才是慢的真正所在
      expect(call.chain).toContain('planner.llm.search')
      expect(
        call.chain.some((component) => component.endsWith('_results'))
      ).toBe(true)
      // 链上不能出现无关节点
      expect(call.chain.some((component) => component.includes('plan_generation'))).toBe(false)
    }
  })

  it('真实外部调用与模型调用被正确区分', () => {
    const amapCall = context.children.find(
      (child) => child.component === 'tool.amap.mcp.agent_maps_text_search'
    )!
    const llmCall = context.children.find(
      (child) => child.component === 'planner.llm.search'
    )!
    expect(amapCall.external).toBe(true)
    expect(amapCall.provider).toBe('amap')
    // 搜索 Agent 是模型调用，虽然它顶着 tool 包裹层的名字
    expect(llmCall.external).toBe(false)
    expect(llmCall.kind).toBe('llm')
  })

  it('时间归属统计能直接回答"慢在接口还是模型"', () => {
    const summary = externalCallSummary(context)
    // 真实数据：高德调用每次约 0.3s（合计几秒），模型每次 30s 级（合计约 3 分钟）
    expect(summary.externalCount).toBeGreaterThan(0)
    expect(summary.modelCount).toBeGreaterThan(0)
    expect(summary.modelMs).toBeGreaterThan(30_000)
    // 核心结论：外部接口耗时可忽略，时间是花在"包着工具的模型"上。
    // 用倍数关系而不是绝对阈值，避免把某一次的绝对耗时写死进测试。
    expect(summary.modelMs).toBeGreaterThan(summary.externalMs * 20)
    // 单次外部调用都是亚秒级
    for (const child of context.children.filter((c) => c.external)) {
      expect(child.durationMs).toBeLessThan(2_000)
    }
  })

  it('没有 provider 的项目内包裹层不算真实外部调用', () => {
    const wrapper = context.children.find(
      (child) => child.component === 'planner.tool.availability_info'
    )!
    expect(wrapper.external).toBe(false)
  })
})
