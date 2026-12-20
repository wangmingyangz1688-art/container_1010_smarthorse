/** @vitest-environment jsdom */
import { mount, flushPromises } from '@vue/test-utils'
import { beforeEach, afterEach, describe, expect, it, vi } from 'vitest'
import PlanningAssistant from './PlanningAssistant.vue'
import PlanningClarification from './PlanningClarification.vue'

const api = vi.hoisted(() => ({
  attachLegacyPlan: vi.fn(), getPlanningState: vi.fn(), chatWithPlanner: vi.fn(),
  proposePlanningChange: vi.fn(), startPlanningChange: vi.fn(), getPlanningChange: vi.fn(),
  applyPlanningChange: vi.fn(), cancelPlanningChange: vi.fn(), lockPlanningItems: vi.fn(),
  createPlanningSession: vi.fn(), clarifyPlanningSession: vi.fn(), supplyRouteInput: vi.fn(),
}))
vi.mock('@/services/planningSession', () => api)

const plan = { plan_id: 'p1', plan_version_id: 'v1', session_id: 's1', budget: { total: 100 }, timeline: [
  { item_id: 'i1', activity_type: 'play', venue_name: '老展馆', start_time: '14:00', end_time: '15:00' },
  { item_id: 'i2', activity_type: 'eat', venue_name: '原餐厅', start_time: '15:20', end_time: '16:20' },
] }
function state(pending: any = null) {
  return { session: { session_id: 's1', status: 'reviewing', original_request: { city: '南京' }, confirmed_constraints: {}, locked_item_ids: [], recent_messages: [] }, plan, pending_change: pending }
}
function proposal(phase = 'pending_confirmation') {
  return { change: { change_id: 'c1', operation: 'replace_item', target_item_id: 'i1', feedback_text: '想安静一点', derived_constraints: {}, status: 'pending_confirmation' },
    phase, stage: '搜索候选', diff: [], error: '', warnings: [] }
}
async function mountAssistant(pending: any = null) {
  api.attachLegacyPlan.mockResolvedValue(state(pending))
  const wrapper = mount(PlanningAssistant, { props: { plan, request: { city: '南京' } } })
  await flushPromises()
  await wrapper.find('.helper-launcher').trigger('click')
  return wrapper
}

describe('规划协商的人机确认与恢复', () => {
  it('证据与条件问题显示待决策，并将原要求和失败原因带回对话，不擅自执行', async () => {
    const w = await mountAssistant({ ...proposal('failed'), error: '尚无地点详情支持该活动',
      failure: { code: 'requirement_evidence_incomplete', retryable: false, kind: 'decision', choices: ['讨论尚未满足的条件'] } })
    expect(w.text()).toContain('需要和你确认下一步')
    expect(w.text()).not.toContain('从检查点重试')
    api.cancelPlanningChange.mockResolvedValue(state())
    await w.findAll('button').find(b => b.text() === '讨论尚未满足的条件')!.trigger('click')
    await flushPromises()
    const input = w.find('textarea')
    expect((input.element as HTMLTextAreaElement).value).toContain('想安静一点')
    expect((input.element as HTMLTextAreaElement).value).toContain('尚无地点详情支持该活动')
    expect(api.startPlanningChange).not.toHaveBeenCalled()
    expect(api.applyPlanningChange).not.toHaveBeenCalled()
    w.unmount()
  })

  it('模型或服务异常不显示为用户需求有误', async () => {
    const w = await mountAssistant({ ...proposal('failed'), error: '模型输出格式无效',
      failure: { code: 'invalid_candidate_selection', retryable: true, kind: 'service' } })
    expect(w.text()).toContain('服务暂未完成，请重试')
    expect(w.text()).toContain('从检查点重试')
    w.unmount()
  })

  it('恢复、进度断线和失败都向结果页同步真实操作状态', async () => {
    vi.useFakeTimers()
    const w = await mountAssistant(proposal('running'))
    expect(w.emitted('progress')?.at(-1)?.[0]).toEqual({ change: proposal('running'), reconnecting: false })
    api.getPlanningChange.mockRejectedValueOnce(new Error('网络中断'))
    await vi.advanceTimersByTimeAsync(1600); await flushPromises()
    expect(w.emitted('progress')?.at(-1)?.[0]).toEqual({ change: proposal('running'), reconnecting: true })
    api.getPlanningChange.mockResolvedValueOnce(proposal('failed'))
    await vi.advanceTimersByTimeAsync(1600); await flushPromises()
    expect(w.emitted('progress')?.at(-1)?.[0]).toEqual({ change: proposal('failed'), reconnecting: false })
    w.unmount()
  })

  beforeEach(() => { vi.clearAllMocks(); sessionStorage.clear() })
  afterEach(() => { vi.useRealTimers() })

  it('处理中展示动态阶段，失败后停止动画并保留可选下一步', async () => {
    vi.useFakeTimers()
    const w = await mountAssistant(proposal('running'))
    expect(w.find('.assistant-activity').exists()).toBe(true)
    expect(w.find('.dock-header').text()).toContain('正在为你寻找')
    api.getPlanningChange.mockResolvedValue({ ...proposal('failed'), error: '候选交通耗时过长，不足30分钟停留', failure: { code: 'candidate_travel_too_long', retryable: false } })
    await vi.advanceTimersByTimeAsync(1600); await flushPromises()
    expect(w.find('.assistant-activity').exists()).toBe(false)
    expect(w.text()).toContain('本次处理已停止')
    expect(w.text()).toContain('原方案保持不变')
    expect(w.text()).toContain('让整套行程一起调整')
    expect(w.text()).not.toContain('从检查点重试')
    w.unmount()
  })

  it('失败后整体调整只建立待确认请求，不自动执行或采纳', async () => {
    const failed = { ...proposal('failed'), error: '时间不足', failure: { code: 'candidate_travel_too_long', retryable: false } }
    const w = await mountAssistant(failed)
    api.cancelPlanningChange.mockResolvedValue(state())
    api.proposePlanningChange.mockResolvedValue({ ...proposal(), change: { ...proposal().change, operation: 'full_replan', change_id: 'c2' } })
    await w.findAll('button').find(b => b.text() === '让整套行程一起调整')!.trigger('click'); await flushPromises()
    expect(api.cancelPlanningChange).toHaveBeenCalledWith('s1', 'c1')
    expect(api.proposePlanningChange).toHaveBeenCalledWith('s1', expect.objectContaining({ operation: 'full_replan', feedback_text: expect.stringContaining('想安静一点') }))
    expect(w.text()).toContain('确认修改意图')
    expect(api.startPlanningChange).not.toHaveBeenCalled()
    expect(api.applyPlanningChange).not.toHaveBeenCalled()
    w.unmount()
  })

  it('失败后调整条件保留原目标和理由到输入框', async () => {
    const w = await mountAssistant({ ...proposal('failed'), failure: { retryable: false } })
    api.cancelPlanningChange.mockResolvedValue(state())
    await w.findAll('button').find(b => b.text() === '调整条件再试')!.trigger('click'); await flushPromises()
    expect((w.find('textarea').element as HTMLTextAreaElement).value).toContain('老展馆')
    expect((w.find('textarea').element as HTMLTextAreaElement).value).toContain('想安静一点')
    expect(api.proposePlanningChange).not.toHaveBeenCalled()
    w.unmount()
  })

  it('校验补问展示选项，回答只继续协商，不自动执行', async () => {
    api.chatWithPlanner.mockResolvedValueOnce({
      reply: '活动安排几小时？', proposal: null, choices: ['安排4小时'],
      clarification: { question: '活动安排几小时？', choices: ['安排4小时'], issues: [{ field: 'duration_hours', code: 'invalid' }] },
    }).mockResolvedValueOnce({ reply: '已生成待确认修改', proposal: proposal(), clarification: null, choices: [] })
    const wrapper = await mountAssistant()
    await wrapper.find('textarea').setValue('想换一套，玩久一点')
    await wrapper.find('.helper-composer').trigger('submit'); await flushPromises()
    expect(wrapper.text()).toContain('取消这次补充')
    await wrapper.findAll('button').find(b => b.text() === '安排4小时')!.trigger('click')
    await flushPromises()
    expect(api.chatWithPlanner).toHaveBeenLastCalledWith('s1', '安排4小时', undefined)
    expect(wrapper.text()).toContain('确认修改意图')
    expect(api.startPlanningChange).not.toHaveBeenCalled()
    expect(api.applyPlanningChange).not.toHaveBeenCalled()
    wrapper.unmount()
  })

  it('刷新后恢复未解决的澄清选项，并可取消补充', async () => {
    api.attachLegacyPlan.mockResolvedValue({ ...state(), clarification: {
      question: '几小时？', choices: ['安排4小时'], issues: [],
    } })
    api.chatWithPlanner.mockResolvedValue({ reply: '已取消补充', proposal: null, clarification: null, choices: [] })
    const wrapper = mount(PlanningAssistant, { props: { plan, request: {} } })
    await flushPromises()
    await wrapper.find('.helper-launcher').trigger('click')
    expect(wrapper.text()).toContain('安排4小时')
    await wrapper.findAll('button').find(b => b.text() === '取消这次补充')!.trigger('click')
    await flushPromises()
    expect(api.chatWithPlanner).toHaveBeenLastCalledWith('s1', '取消澄清', undefined)
    expect(api.startPlanningChange).not.toHaveBeenCalled()
    wrapper.unmount()
  })

  it('缺交通信息显示补问，补充后恢复同一次修改', async () => {
    const waiting = { ...proposal('waiting_input'), input_required: [
      { field: 'departure', message: '请补充出发地点' },
      { field: 'departure_mode', message: '请选择交通方式' },
    ] }
    api.supplyRouteInput.mockResolvedValue(proposal('running'))
    const wrapper = await mountAssistant(waiting)
    const form = wrapper.find('.route-input-form')
    const selects = form.findAll('select')
    await selects[0].setValue('omit')
    await selects[1].setValue('driving')
    await form.trigger('submit')
    await flushPromises()
    expect(api.supplyRouteInput).toHaveBeenCalledWith('s1', 'c1', { departure_policy: 'omit', departure_mode: 'driving' })
    expect(api.proposePlanningChange).not.toHaveBeenCalled()
    expect(api.applyPlanningChange).not.toHaveBeenCalled()
    wrapper.unmount()
  })

  it('不可重试错误不提供盲目重试按钮', async () => {
    const wrapper = await mountAssistant({ ...proposal('failed'), error: '交通数据缺失', failure: { retryable: false, code: 'TOOL_INVALID_RESPONSE' } })
    expect(wrapper.text()).not.toContain('从检查点重试')
    expect(wrapper.text()).toContain('交通数据缺失')
    wrapper.unmount()
  })

  it('解释性对话不触发修改执行', async () => {
    api.chatWithPlanner.mockResolvedValue({ reply: '这条路线保留了看展和用餐时间。', proposal: null })
    const wrapper = await mountAssistant()
    await wrapper.find('textarea').setValue('为什么选择这个展馆？')
    await wrapper.find('form').trigger('submit')
    await flushPromises()
    expect(wrapper.text()).toContain('这条路线保留了看展')
    expect(api.startPlanningChange).not.toHaveBeenCalled()
    expect(api.applyPlanningChange).not.toHaveBeenCalled()
    wrapper.unmount()
  })

  it('建议、执行预览、采纳是独立步骤，保持稳定的目标ID', async () => {
    api.proposePlanningChange.mockResolvedValue(proposal())
    const preview = { ...proposal('preview'), preview_plan: { ...plan, budget: { total: 80 } }, diff: [{ item_id: 'i1', before: plan.timeline[0], after: { ...plan.timeline[0], venue_name: '新展馆' } }] }
    api.startPlanningChange.mockResolvedValue(preview)
    api.applyPlanningChange.mockResolvedValue({ state: { ...state(), plan: { ...plan, plan_version_id: 'v2' } } })
    const wrapper = await mountAssistant()
    await (wrapper.vm as any).propose('replace_item', 'i1', '想安静一点')
    await flushPromises()
    expect(api.proposePlanningChange).toHaveBeenCalledWith('s1', expect.objectContaining({ target_item_id: 'i1', base_plan_version_id: 'v1' }))
    expect(api.startPlanningChange).not.toHaveBeenCalled()
    const confirm = wrapper.findAll('button').find(b => b.text() === '确认修改意图')!
    await confirm.trigger('click'); await flushPromises()
    expect(wrapper.emitted('preview')?.at(-1)?.[0]).toEqual(preview)
    expect(wrapper.text()).toContain('主页面展示')
    expect(api.applyPlanningChange).not.toHaveBeenCalled()
    const apply = wrapper.findAll('button').find(b => b.text() === '采纳修改')!
    await apply.trigger('click'); await flushPromises()
    expect(api.applyPlanningChange).toHaveBeenCalledWith('s1', 'c1')
    const updates = wrapper.emitted('updated') || []
    expect(updates[updates.length - 1]?.[0]).toMatchObject({ plan_version_id: 'v2' })
    wrapper.unmount()
  })

  it('刷新后恢复预览，取消不提交新方案', async () => {
    api.cancelPlanningChange.mockResolvedValue(state())
    const wrapper = await mountAssistant({ ...proposal('preview'), preview_plan: plan })
    expect(wrapper.text()).toContain('预览已生成')
    const cancel = wrapper.findAll('button').find(b => b.text() === '取消这次修改')!
    await cancel.trigger('click'); await flushPromises()
    expect(api.cancelPlanningChange).toHaveBeenCalledWith('s1', 'c1')
    expect(api.startPlanningChange).not.toHaveBeenCalled()
    expect(api.applyPlanningChange).not.toHaveBeenCalled()
    wrapper.unmount()
  })

  it('修改预览读取后端 total_estimated 费用字段', async () => {
    api.attachLegacyPlan.mockResolvedValue({
      ...state({ ...proposal('preview'), preview_plan: { ...plan, budget: { total_estimated: 80 } } }),
      plan: { ...plan, budget: { total_estimated: 100 } },
    })
    const wrapper = mount(PlanningAssistant, { props: { plan, request: { city: '南京' } } })
    await flushPromises()
    await wrapper.find('.helper-launcher').trigger('click')
    expect(wrapper.text()).toContain('费用：¥100 → ¥80')
    wrapper.unmount()
  })

  it('待处理修改阻止预约确认，避免预约旧方案', async () => {
    const wrapper = await mountAssistant(proposal())
    await expect((wrapper.vm as any).acceptCurrentPlan()).rejects.toThrow('待处理修改')
    expect(api.applyPlanningChange).not.toHaveBeenCalled()
    wrapper.unmount()
  })

  it('过期版本提交失败时保留预览并显示错误', async () => {
    api.applyPlanningChange.mockRejectedValue(new Error('当前方案版本已变化'))
    const wrapper = await mountAssistant({ ...proposal('preview'), preview_plan: plan })
    await wrapper.findAll('button').find(b => b.text() === '采纳修改')!.trigger('click')
    await flushPromises()
    expect(wrapper.find('[role="alert"]').text()).toContain('版本已变化')
    expect(wrapper.text()).toContain('预览已生成')
    wrapper.unmount()
  })

  it('助手建议中的人数和同行信息先回填，再由用户确认提交', async () => {
    api.createPlanningSession.mockResolvedValue({ session_id: 's-new' })
    api.chatWithPlanner.mockResolvedValue({ reply: '请确认4人出行', proposal: { clarification: {
      group_size: 4, group_info: { has_elderly: true }, date: '2026-10-01', group_type: 'family',
    } } })
    api.clarifyPlanningSession.mockImplementation(async (_id, constraints) => ({ confirmed_constraints: constraints }))
    const wrapper = mount(PlanningClarification, { props: { request: {
      city: '南京', message: '看展', group_info: { dietary_restrictions: ['海鲜过敏'] },
    } } })
    await flushPromises()
    await (wrapper.vm as any).begin(); await flushPromises()
    await wrapper.find('[aria-label="向助手提问"]').setValue('4人，带老人，10月1日出发')
    await wrapper.find('form').trigger('submit'); await flushPromises()
    expect(api.clarifyPlanningSession).not.toHaveBeenCalled()
    await wrapper.findAll('button').find(b => b.text() === '采纳到需求草稿')!.trigger('click')
    expect((wrapper.find('[aria-label="出行人数"]').element as HTMLInputElement).value).toBe('4')
    expect(wrapper.text()).toContain('带老人：是')
    expect(wrapper.text()).toContain('海鲜过敏')
    await wrapper.find('.clarify-start').trigger('click'); await flushPromises()
    expect(api.clarifyPlanningSession).toHaveBeenCalledWith('s-new', expect.objectContaining({
      group_size: 4, date: '2026-10-01', group_type: 'family',
      group_info: { has_elderly: true, dietary_restrictions: ['海鲜过敏'] },
    }), expect.any(String), expect.objectContaining({ group_size: 4 }))
    expect(wrapper.emitted('confirm')?.[0]?.[0]).toMatchObject({ group_size: 4 })
    wrapper.unmount()
  })

  it('无效人数不发起规划，失败的聊天可重试', async () => {
    api.createPlanningSession.mockResolvedValue({ session_id: 's-new' })
    api.chatWithPlanner.mockRejectedValue(new Error('服务暂不可用'))
    const wrapper = mount(PlanningClarification, { props: { request: { city: '南京', message: '看展' } } })
    await flushPromises()
    await (wrapper.vm as any).begin(); await flushPromises()
    await wrapper.find('[aria-label="出行人数"]').setValue('0')
    await wrapper.find('.clarify-start').trigger('click'); await flushPromises()
    expect(api.clarifyPlanningSession).not.toHaveBeenCalled()
    expect(wrapper.text()).toContain('人数请填写大于零的整数')
    await wrapper.find('[aria-label="向助手提问"]').setValue('我们4人')
    await wrapper.find('form').trigger('submit'); await flushPromises()
    expect((wrapper.find('[aria-label="向助手提问"]').element as HTMLInputElement).value).toBe('我们4人')
    wrapper.unmount()
  })

  it('首页助手常驻但懒创建会话，收起不会丢失聊天，主表单更新带到下一轮', async () => {
    api.createPlanningSession.mockResolvedValue({ session_id: 's-dock' })
    api.chatWithPlanner.mockResolvedValue({ reply: '可以慢慢逛', proposal: null })
    const wrapper = mount(PlanningClarification, { props: { request: { city: '南京', message: '看展' } } })
    expect(wrapper.find('.helper-launcher').exists()).toBe(true)
    expect(api.createPlanningSession).not.toHaveBeenCalled()
    await wrapper.find('.helper-launcher').trigger('click')
    await wrapper.find('[aria-label="向助手提问"]').setValue('有哪些注意事项')
    await wrapper.find('form').trigger('submit'); await flushPromises()
    await wrapper.find('[aria-label="收起小马助手"]').trigger('click')
    await wrapper.find('.helper-launcher').trigger('click')
    expect(wrapper.text()).toContain('可以慢慢逛')
    await wrapper.setProps({ request: { city: '上海', message: '改去看电影' } })
    await wrapper.find('[aria-label="向助手提问"]').setValue('现在呢')
    await wrapper.find('form').trigger('submit'); await flushPromises()
    expect(api.createPlanningSession).toHaveBeenCalledTimes(1)
    expect(api.chatWithPlanner).toHaveBeenLastCalledWith('s-dock', '现在呢', undefined, expect.objectContaining({ city: '上海', message: '改去看电影' }))
    expect(wrapper.find('.clarify-backdrop').exists()).toBe(false)
    wrapper.unmount()
  })

  it('规划前只在确认后提交表单与补充理由', async () => {
    api.createPlanningSession.mockResolvedValue({ session_id: 's-new' })
    api.clarifyPlanningSession.mockResolvedValue({ confirmed_constraints: { city: '南京', budget_limit: 200, message: '想安静一点' } })
    const wrapper = mount(PlanningClarification, { props: { request: { city: '南京', message: '想看展' } } })
    await flushPromises()
    await (wrapper.vm as any).begin(); await flushPromises()
    await wrapper.find('.clarify-note textarea').setValue('想安静一点')
    expect(wrapper.emitted('confirm')).toBeUndefined()
    await wrapper.find('.clarify-start').trigger('click'); await flushPromises()
    expect(api.clarifyPlanningSession).toHaveBeenCalledWith('s-new', expect.objectContaining({ city: '南京' }), '想安静一点', expect.objectContaining({ message: '想看展' }))
    expect(wrapper.emitted('confirm')?.[0]?.[0]).toMatchObject({ session_id: 's-new', message: '想安静一点' })
    wrapper.unmount()
  })
})
