/**
 * TraceViewer 组件渲染验证（jsdom）。
 *
 * 目的与边界：这台容器里无法运行真实浏览器（Chromium 渲染进程崩溃、
 * Firefox 缺 GTK 依赖），因此用 jsdom 挂载真实 Vue 组件来覆盖同一类缺陷
 * ——`window` 缺失、computed 引用错、模板绑定错、数据流接错。`vue-tsc`
 * 发现不了这些，纯函数测试也发现不了。
 *
 * 它**不能**替代真实浏览器的视觉确认：几何像素、字体、滚动与响应式断点
 * 仍需人工在浏览器里看一眼。
 *
 * @vitest-environment jsdom
 */

import { mount, flushPromises } from '@vue/test-utils'
import { describe, expect, it, vi, beforeEach } from 'vitest'

import fixture from '@/utils/__fixtures__/real_trace_run.json'
import agentFixture from '@/utils/__fixtures__/real_agent_run.json'
import TraceViewer from '@/views/TraceViewer.vue'

const detail = (fixture as any).run_detail
const listing = (fixture as any).run_list

const apiMock = vi.hoisted(() => ({
  getTraceViewerCapability: vi.fn(),
  listTraceRuns: vi.fn(),
  getTraceRun: vi.fn(),
  getTraceRunEvents: vi.fn(),
  ApiError: class ApiError extends Error {
    status: number
    constructor(message: string, status: number) {
      super(message)
      this.status = status
    }
  },
}))

vi.mock('@/services/api', () => ({
  getTraceViewerCapability: apiMock.getTraceViewerCapability,
  listTraceRuns: apiMock.listTraceRuns,
  getTraceRun: apiMock.getTraceRun,
  getTraceRunEvents: apiMock.getTraceRunEvents,
  ApiError: apiMock.ApiError,
}))

const RunWithError = {
  ...listing.runs[0],
  status: 'success',
  error_count: 4,
  error_code: 'TOOL_PROVIDER_REJECTED',
}

async function mountUnlocked() {
  apiMock.getTraceViewerCapability.mockResolvedValue({
    enabled: true,
    privacy_contract: 'identity_free_scalars_only',
  })
  apiMock.listTraceRuns.mockResolvedValue({
    runs: [RunWithError],
    dropped_event_count: 0,
    privacy_contract: 'identity_free_scalars_only',
  })
  apiMock.getTraceRun.mockResolvedValue(detail)

  const wrapper = mount(TraceViewer, {
    global: {
      stubs: { 'router-link': { template: '<a><slot /></a>' } },
    },
  })
  await flushPromises()
  await wrapper.find('.token-form input.token-input').setValue('demo-token')
  await wrapper.find('.token-form').trigger('submit')
  await flushPromises()
  return wrapper
}

describe('TraceViewer 组件渲染', () => {
  beforeEach(() => {
    for (const fn of Object.values(apiMock)) {
      if (typeof fn === 'function' && 'mockReset' in fn) (fn as any).mockReset()
    }
  })

  it('查看器开启时先显示令牌闸门，且不渲染任何运行数据', async () => {
    apiMock.getTraceViewerCapability.mockResolvedValue({ enabled: true, privacy_contract: 'x' })
    const wrapper = mount(TraceViewer, {
      global: { stubs: { 'router-link': { template: '<a><slot /></a>' } } },
    })
    await flushPromises()

    expect(wrapper.find('.token-form').exists()).toBe(true)
    expect(wrapper.text()).toContain('需要访问令牌')
    expect(wrapper.find('.run-item').exists()).toBe(false)
    // 能力位探测不需要令牌
    expect(apiMock.getTraceViewerCapability).toHaveBeenCalled()
    expect(apiMock.listTraceRuns).not.toHaveBeenCalled()
  })

  it('查看器关闭时直接说明需要打开哪个开关', async () => {
    apiMock.getTraceViewerCapability.mockResolvedValue({ enabled: false, privacy_contract: 'x' })
    const wrapper = mount(TraceViewer, {
      global: { stubs: { 'router-link': { template: '<a><slot /></a>' } } },
    })
    await flushPromises()

    expect(wrapper.text()).toContain('查看器未启用')
    expect(wrapper.text()).toContain('TRACE_VIEWER_ENABLED=true')
    expect(wrapper.find('.token-form').exists()).toBe(false)
  })

  it('输入令牌后渲染运行列表、时间轴、诊断与折叠的 Raw', async () => {
    const wrapper = await mountUnlocked()

    // 运行列表
    expect(wrapper.findAll('.run-item').length).toBe(1)
    const runItem = wrapper.find('.run-item')
    expect(runItem.text()).toContain('成功')
    // 第一眼诊断必须出现在列表里，而不是只藏在详情页
    expect(runItem.find('.headline').text()).toContain('4 个错误')
    expect(runItem.find('.headline').text()).toContain('TOOL_PROVIDER_REJECTED')

    // 顶部摘要读到真实数值
    const labels = wrapper.findAll('.summary-cell .label').map((n) => n.text())
    const values = wrapper.findAll('.summary-cell .value').map((n) => n.text())
    const summary = Object.fromEntries(labels.map((label, i) => [label, values[i]]))
    expect(summary['模式']).toBe('fast')
    expect(summary['节点完成']).toBe('4 个')
    // 与 fixture 一致的评测口径：4 node / 2 llm / 9 tool span。
    // 标签刻意不写「工具会话」：Tool Sessions 在评测里是另一个数，
    // 这里显示的是 span 计数，两者不能混用同一个名字。
    expect(summary['LLM span']).toBe('2')
    expect(summary['工具 span']).toBe('9')
    expect(Object.keys(summary)).not.toContain('工具会话')
    expect(wrapper.text()).toContain('与评测报告同一口径')

    // 时间轴：四个节点各一条泳道（标签带展开箭头，因此用包含匹配）
    const lanes = wrapper.findAll('.node-lane')
    expect(lanes.length).toBe(4)
    const laneLabels = lanes.map((lane) => lane.find('.lane-label').text())
    for (const name of ['intent_resolution', 'context_collection', 'plan_generation', 'validation']) {
      expect(laneLabels.some((label) => label.includes(name))).toBe(true)
    }
    for (const lane of lanes) {
      expect(lane.find('.bar').exists()).toBe(true)
      // 时长后面可能跟"进行中"/"N 次内部调用"，因此用包含匹配
      expect(lane.find('.bar-duration').text()).toMatch(/\d+(\.\d+)?(ms|s)/)
    }

    // 轴刻度从 0 起算
    expect(wrapper.findAll('.axis-tick')[0].text()).toBe('0ms')
  })

  it('诊断栏把质检失败显示为错误码，Raw Events 默认折叠', async () => {
    const wrapper = await mountUnlocked()

    const diagnose = wrapper.findAll('.diagnose-list .diagnose-item')
    expect(diagnose.length).toBe(1)
    expect(diagnose[0].text()).toContain('scenario_match')
    expect(diagnose[0].text()).toContain('× 1')

    // Raw 默认不渲染表格，点击后才出现
    expect(wrapper.find('.raw-table').exists()).toBe(false)
    await wrapper.find('.raw-toggle').trigger('click')
    expect(wrapper.find('.raw-table').exists()).toBe(true)
    expect(wrapper.findAll('.raw-table tbody tr').length).toBe(detail.events.length)
  })

  it('已完成节点默认折叠、可点开看到节点内部的子任务', async () => {
    const wrapper = await mountUnlocked()

    // 该 fixture 的运行已结束 → 默认全部折叠，没有子泳道
    expect(wrapper.findAll('.sub-lane')).toHaveLength(0)

    // 其中 context_collection 在真实数据里有子调用
    const contextLane = wrapper
      .findAll('.node-lane')
      .find((lane) => lane.find('.lane-label').text().includes('context_collection'))!
    expect(contextLane.find('.node-label').text()).toContain('▸')

    await contextLane.find('.node-label').trigger('click')
    await flushPromises()

    const subLanes = wrapper.findAll('.sub-lane')
    expect(subLanes.length).toBeGreaterThan(0)
    // 子任务显示 LLM / 工具的真实 component 名
    const subText = subLanes.map((lane) => lane.text()).join(' ')
    expect(subText).toMatch(/llm|tool|amap|search/)

    // 再点一次收起
    const reopened = wrapper
      .findAll('.node-lane')
      .find((lane) => lane.find('.lane-label').text().includes('context_collection'))!
    await reopened.find('.node-label').trigger('click')
    await flushPromises()
    expect(wrapper.findAll('.sub-lane')).toHaveLength(0)
  })

  it('子任务名保留区分度：显示操作名而不是被 provider 前缀吃满', async () => {
    const agentDetail = (agentFixture as any).run_detail
    apiMock.getTraceViewerCapability.mockResolvedValue({ enabled: true, privacy_contract: 'x' })
    apiMock.listTraceRuns.mockResolvedValue({
      runs: [agentDetail.run],
      dropped_event_count: 0,
      privacy_contract: 'x',
    })
    apiMock.getTraceRun.mockResolvedValue(agentDetail)

    const wrapper = mount(TraceViewer, {
      global: { stubs: { 'router-link': { template: '<a><slot /></a>' } } },
    })
    await flushPromises()
    await wrapper.find('.token-form input.token-input').setValue('t')
    await wrapper.find('.token-form').trigger('submit')
    await flushPromises()

    const expandAll = wrapper.findAll('.link-btn').find((b) => b.text().includes('全部展开'))!
    await expandAll.trigger('click')
    await flushPromises()

    const names = wrapper.findAll('.sub-lane .sub-name').map((n) => n.text())
    expect(names.length).toBeGreaterThan(0)

    // 高德检索应显示操作名（maps_text_search / agent_maps_text_search 的收敛形式），
    // 而不是退化成 "amap.sea…" 这种看不出区别的前缀
    expect(names.some((name) => name.includes('maps'))).toBe(true)
    expect(names.some((name) => name.startsWith('amap.sea'))).toBe(false)

    // 完整调用链仍在 title 里，悬停可查（所有节点已展开，直接查全部子标签）
    const titles = wrapper
      .findAll('.sub-lane .sub-label')
      .map((label) => label.attributes('title') || '')
    expect(titles.some((title) => title.includes('planner.context_collection'))).toBe(true)
    // 链路必须是"根 → 叶子"的顺序，便于一眼看懂谁在等谁
    const aChain = titles.find((title) => title.includes('planner.context_collection'))!
    expect(aChain.indexOf('planner.context_collection')).toBeLessThan(
      aChain.lastIndexOf('→')
    )
  })

  it('全部展开按钮能一次展开所有节点的子任务', async () => {
    const wrapper = await mountUnlocked()
    expect(wrapper.findAll('.sub-lane')).toHaveLength(0)

    const expandAll = wrapper.findAll('.link-btn').find((b) => b.text().includes('全部展开'))!
    await expandAll.trigger('click')
    await flushPromises()

    // fixture 里多个节点都有子调用，展开后应出现若干子泳道
    expect(wrapper.findAll('.sub-lane').length).toBeGreaterThan(0)

    const collapseAll = wrapper.findAll('.link-btn').find((b) => b.text().includes('全部折叠'))!
    await collapseAll.trigger('click')
    await flushPromises()
    expect(wrapper.findAll('.sub-lane')).toHaveLength(0)
  })

  it('跟随进行中的运行：用增量接口累加事件，而不是全量重拉', async () => {
    vi.useFakeTimers()
    try {
      const runningRun = { ...listing.runs[0], status: 'running' }
      const runningDetail = {
        ...detail,
        run: { ...detail.run, status: 'running' },
        events: detail.events.slice(0, 3),
      }
      apiMock.getTraceViewerCapability.mockResolvedValue({ enabled: true, privacy_contract: 'x' })
      apiMock.listTraceRuns.mockResolvedValue({
        runs: [runningRun],
        dropped_event_count: 0,
        privacy_contract: 'x',
      })
      apiMock.getTraceRun.mockResolvedValue(runningDetail)
      apiMock.getTraceRunEvents.mockResolvedValue({
        events: detail.events.slice(3, 6),
      })

      const wrapper = mount(TraceViewer, {
        global: { stubs: { 'router-link': { template: '<a><slot /></a>' } } },
      })
      await flushPromises()
      await wrapper.find('.token-form input.token-input').setValue('demo-token')
      await wrapper.find('.token-form').trigger('submit')
      await flushPromises()

      // 选中运行后应启动跟随，并带上正确的游标（已有 3 条，最大 sequence 为 3）
      // 轮询间隔是 600ms；假定时器下多推进一段并多刷一次微任务，避免依赖精确时序。
      await vi.advanceTimersByTimeAsync(2000)
      await flushPromises()
      expect(apiMock.getTraceRunEvents).toHaveBeenCalled()
      const firstCall = apiMock.getTraceRunEvents.mock.calls[0]
      expect(firstCall[2]).toBe(3)

      // 事件必须累加：3 条原始 + 3 条增量 = 6 条，不能被替换掉
      await wrapper.find('.raw-toggle').trigger('click')
      await flushPromises()
      expect(wrapper.findAll('.raw-table tbody tr').length).toBe(6)

      // 展开 Raw 后能看到增量事件（span_started/span_completed），
      // 且它们在原 3 条之外——证明是累积而不是被替换
      const tableText = wrapper.find('.raw-table').text()
      expect(tableText).toContain('span_started')
      expect(tableText).toContain('span_completed')

      wrapper.unmount()
    } finally {
      vi.useRealTimers()
    }
  })

  it('渲染出的 DOM 不含用户输入、城市与地点身份', async () => {
    const wrapper = await mountUnlocked()
    const html = wrapper.html()
    for (const needle of ['玄武湖', '爸妈', '南京', '玄武区', '13800138000']) {
      expect(html).not.toContain(needle)
    }
  })

  it('令牌错误（403）给出可读提示而不是空白', async () => {
    apiMock.getTraceViewerCapability.mockResolvedValue({ enabled: true, privacy_contract: 'x' })
    apiMock.listTraceRuns.mockRejectedValue(new apiMock.ApiError('forbidden', 403))

    const wrapper = mount(TraceViewer, {
      global: { stubs: { 'router-link': { template: '<a><slot /></a>' } } },
    })
    await flushPromises()
    await wrapper.find('.token-form input.token-input').setValue('wrong')
    await wrapper.find('.token-form').trigger('submit')
    await flushPromises()

    expect(wrapper.text()).toContain('令牌无效')
    // 提示里要带上被拒的字符数，便于发现粘贴多了空格或漏了字符
    expect(wrapper.text()).toContain('5 个字符')
  })

  it('提交给接口的正是输入框里的值（去掉首尾空白）', async () => {
    apiMock.getTraceViewerCapability.mockResolvedValue({ enabled: true, privacy_contract: 'x' })
    apiMock.listTraceRuns.mockResolvedValue({
      runs: [],
      dropped_event_count: 0,
      privacy_contract: 'x',
    })

    const wrapper = mount(TraceViewer, {
      global: { stubs: { 'router-link': { template: '<a><slot /></a>' } } },
    })
    await flushPromises()
    await wrapper.find('.token-form input.token-input').setValue('  demo-token  ')
    // 字符数提示应在输入时反映去空白后的长度
    expect(wrapper.find('.token-hint').text()).toContain('10 个字符')
    expect(wrapper.find('.token-hint').text()).toContain('含首尾空白')

    await wrapper.find('.token-form').trigger('submit')
    await flushPromises()

    expect(apiMock.listTraceRuns).toHaveBeenCalledWith('demo-token', 50, false)
  })
})

describe('TraceViewer 用真实 agent 运行渲染两级时间轴', () => {
  it('展开上下文节点后能看到它内部的 LLM 与工具调用子泳道', async () => {
    const agentDetail = (agentFixture as any).run_detail
    apiMock.getTraceViewerCapability.mockResolvedValue({ enabled: true, privacy_contract: 'x' })
    apiMock.listTraceRuns.mockResolvedValue({
      runs: [agentDetail.run],
      dropped_event_count: 0,
      privacy_contract: 'x',
    })
    apiMock.getTraceRun.mockResolvedValue(agentDetail)

    const wrapper = mount(TraceViewer, {
      global: { stubs: { 'router-link': { template: '<a><slot /></a>' } } },
    })
    await flushPromises()
    await wrapper.find('.token-form input.token-input').setValue('t')
    await wrapper.find('.token-form').trigger('submit')
    await flushPromises()

    // 已完成的运行默认折叠
    expect(wrapper.findAll('.sub-lane')).toHaveLength(0)

    const contextLane = wrapper
      .findAll('.node-lane')
      .find((lane) => lane.find('.lane-label').text().includes('context_collection'))!
    // 节点标签上应提示内部调用次数（完整文案"N 次内部调用"在 title 里，
    // 视觉上只显示"N 次"以免在窄轨道上被裁切）
    const countChip = contextLane.find('.child-count')
    expect(countChip.exists()).toBe(true)
    expect(countChip.text()).toMatch(/\d+ 次/)
    expect(countChip.attributes('title')).toMatch(/\d+ 次内部调用/)

    await contextLane.find('.node-label').trigger('click')
    await flushPromises()

    const subLanes = wrapper.findAll('.sub-lane')
    expect(subLanes.length).toBeGreaterThanOrEqual(8)
    // LLM 与工具用不同色调，便于区分"等模型"和"等外部接口"
    const html = wrapper.html()
    expect(html).toContain('tone-llm')
    expect(html).toContain('tone-tool')
  })
})
