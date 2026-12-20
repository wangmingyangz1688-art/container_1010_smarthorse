/** @vitest-environment jsdom */
import { mount, flushPromises } from '@vue/test-utils'
import { beforeEach, describe, expect, it, vi } from 'vitest'
import PlanningClarification from './PlanningClarification.vue'
import * as api from '@/services/planningSession'

vi.mock('@/services/planningSession', () => ({
  createPlanningSession: vi.fn(), chatWithPlanner: vi.fn(), clarifyPlanningSession: vi.fn(),
}))
const request = { city: '南京', message: '一个人想去看展，然后找个咖啡馆坐', date: '2026-09-28', start_time: '11:30', duration_hours: 5 }

describe('规划前主动协商', () => {
  beforeEach(() => {
    sessionStorage.clear(); vi.resetAllMocks()
    vi.mocked(api.createPlanningSession).mockResolvedValue({ session_id: 'session-test' })
    vi.mocked(api.chatWithPlanner).mockResolvedValue({ reply: '知道你是一个人去看展，想看哪种展？也可以直接开始。', choices: ['艺术展', '历史展'], proposal: null })
    vi.mocked(api.clarifyPlanningSession).mockResolvedValue({ confirmed_constraints: {} })
  })
  it('自动检查鉴权失败不暴露内部指令，保留草稿并等待修复后重查', async () => {
    sessionStorage.setItem('planningAssistantOpen', 'true')
    vi.mocked(api.chatWithPlanner).mockRejectedValueOnce(Object.assign(new Error('模型服务鉴权失败'), { code: 'MODEL_AUTH_FAILED' }))
    const w = mount(PlanningClarification, { props: { request: { ...request, message: '目前是4个男性朋友，打算打麻将和一起吃个饭' } } })
    const input = w.find('textarea[aria-label="向助手提问"]')
    await input.setValue('想吃烧烤')
    await (w.vm as any).begin(); await flushPromises()
    expect(w.find('.summary-tags').text()).toContain('4 人')
    expect((input.element as HTMLTextAreaElement).value).toBe('想吃烧烤')
    expect(w.text()).not.toContain('请检查当前需求，先提炼')
    expect(w.find('.clarify-start').attributes('disabled')).toBeDefined()
    expect(w.emitted('confirm')).toBeUndefined()
    expect(api.clarifyPlanningSession).not.toHaveBeenCalled()
    await w.find('.clarify-retry').trigger('click'); await flushPromises()
    expect(w.find('.clarify-start').attributes('disabled')).toBeUndefined()
    expect((input.element as HTMLTextAreaElement).value).toBe('想吃烧烤')
    expect(w.find('.clarify-error').exists()).toBe(false)
    w.unmount()
  })
  it('手动发送失败保留用户原话，不清空需求', async () => {
    sessionStorage.setItem('planningAssistantOpen', 'true')
    vi.mocked(api.chatWithPlanner).mockRejectedValueOnce(new Error('响应超时'))
    const w = mount(PlanningClarification, { props: { request } })
    const input = w.find('textarea[aria-label="向助手提问"]')
    await input.setValue('想吃烧烤')
    await w.find('form').trigger('submit'); await flushPromises()
    expect((input.element as HTMLTextAreaElement).value).toBe('想吃烧烤')
    expect(w.find('.request-message').text()).toBe(request.message)
    expect(w.emitted('confirm')).toBeUndefined()
    w.unmount()
  })
  it('点击左侧入口会主动检查而不只是播放动画，明确单人不重复待确认', async () => {
    const w = mount(PlanningClarification, { props: { request } })
    await (w.vm as any).begin(); await flushPromises()
    expect(api.chatWithPlanner).toHaveBeenCalledTimes(1)
    expect(vi.mocked(api.chatWithPlanner).mock.calls[0][3].group_size).toBe(1)
    expect(w.find('.summary-tags').text()).toContain('1 人')
    expect(w.find('.summary-tags').text()).not.toContain('人数待确认')
    expect(w.text()).toContain('艺术展')
    await w.findAll('button').find(b => b.text() === '历史展')!.trigger('click')
    await flushPromises()
    expect(vi.mocked(api.chatWithPlanner).mock.calls[1][1]).toBe('历史展')
    w.unmount()
  })
  it('信息足够可以直接确认，系统检查提示不混入用户补充', async () => {
    const w = mount(PlanningClarification, { props: { request } })
    await (w.vm as any).begin(); await flushPromises()
    await w.find('.clarify-start').trigger('click'); await flushPromises()
    expect(vi.mocked(api.clarifyPlanningSession).mock.calls[0][2]).toBe('')
    expect(w.emitted('confirm')?.[0][0]).toMatchObject({ group_size: 1, session_id: 'session-test' })
    w.unmount()
  })
  it('直接开始选项会确认规划而不是再发一次聊天', async () => {
    vi.mocked(api.chatWithPlanner).mockResolvedValue({ reply: '信息够了', choices: ['直接开始规划'], proposal: null })
    const w = mount(PlanningClarification, { props: { request } })
    await (w.vm as any).begin(); await flushPromises()
    await w.findAll('button').find(b => b.text() === '直接开始规划')!.trigger('click'); await flushPromises()
    expect(api.chatWithPlanner).toHaveBeenCalledTimes(1)
    expect(w.emitted('confirm')).toHaveLength(1)
    w.unmount()
  })
  it('分类示例不写入需求，多轮结构化偏好保留到确认', async () => {
    const activities = { kind: 'activity', values: ['看展'], source_text: '看展' }
    const cuisine = { kind: 'food', values: ['西餐'], strength: 'preferred', source_text: '想吃西餐' }
    vi.mocked(api.chatWithPlanner)
      .mockResolvedValueOnce({ reply: '想补充哪类？', choices: ['活动偏好（如看展、手作、看电影等）'] })
      .mockResolvedValueOnce({ reply: '想做什么？', choices: ['看展'] })
      .mockResolvedValueOnce({ reply: '看展，饮食呢？', choices: ['想吃西餐'], proposal: { clarification: { requirements: { activities } } } })
      .mockResolvedValueOnce({ reply: '已整理西餐偏好', choices: ['现在就够了'], proposal: { clarification: { requirements: { cuisine } } } })
    const w = mount(PlanningClarification, { props: { request } })
    await (w.vm as any).begin(); await flushPromises()
    for (const label of ['活动偏好（如看展、手作、看电影等）', '看展', '想吃西餐', '现在就够了']) {
      await w.findAll('button').find(b => b.text() === label)!.trigger('click')
      await flushPromises()
    }
    expect(vi.mocked(api.chatWithPlanner).mock.calls[3][3].requirements.activities).toEqual(activities)
    const confirmation = vi.mocked(api.clarifyPlanningSession).mock.calls[0]
    expect(confirmation[1].requirements).toEqual({ activities, cuisine })
    expect(confirmation[2]).toBe('')
    expect(JSON.stringify(confirmation)).not.toContain('看电影')
    w.unmount()
  })
  it('没有新增需求的追问不清空先前待确认偏好', async () => {
    const cuisine = { kind: 'food', values: ['西餐'], source_text: '想吃西餐' }
    vi.mocked(api.chatWithPlanner)
      .mockResolvedValueOnce({ reply: '已整理', choices: ['还缺什么？'], proposal: { clarification: { requirements: { cuisine } } } })
      .mockResolvedValueOnce({ reply: '可以开始了', proposal: null })
    const w = mount(PlanningClarification, { props: { request } })
    await (w.vm as any).begin(); await flushPromises()
    await w.findAll('button').find(b => b.text() === '还缺什么？')!.trigger('click'); await flushPromises()
    await w.find('.clarify-start').trigger('click'); await flushPromises()
    expect(vi.mocked(api.clarifyPlanningSession).mock.calls[0][1].requirements.cuisine).toEqual(cuisine)
    w.unmount()
  })
  it('信息已足够时显示明确状态，仍等待用户确认才规划', async () => {
    vi.mocked(api.chatWithPlanner).mockResolvedValue({ reply: '已足够，也可以继续聊', readiness: { can_plan: true }, choices: ['现在开始规划'] })
    const w = mount(PlanningClarification, { props: { request } })
    await (w.vm as any).begin(); await flushPromises()
    expect(w.text()).toContain('必要信息已经足够')
    expect(w.emitted('confirm')).toBeUndefined()
    await w.findAll('button').find(b => b.text() === '现在开始规划')!.trigger('click')
    await flushPromises()
    expect(w.emitted('confirm')).toHaveLength(1)
    w.unmount()
  })
  it('助手推断人数立即显示为待采纳，确认时才进入执行草稿', async () => {
    const requirements = { a: { kind: 'activity', values: ['尽情点歌'], source_text: '尽情点歌', capability_map: { '尽情点歌': 'singing' } } }
    vi.mocked(api.chatWithPlanner).mockResolvedValue({
      reply: '理解为两人，供你确认。',
      fact_updates: { group_size: { value: 2, source_text: '我和伴侣', certainty: 'inferred' } },
      proposal: { clarification: { group_size: 2, requirements } },
    })
    const w = mount(PlanningClarification, { props: { request: { ...request, message: '我和伴侣想尽情点歌' } } })
    await (w.vm as any).begin(); await flushPromises()
    expect(w.find('.summary-tags').text()).toContain('2 人 · 待采纳')
    expect(w.emitted('confirm')).toBeUndefined()
    expect(api.clarifyPlanningSession).not.toHaveBeenCalled()
    await w.find('.clarify-start').trigger('click'); await flushPromises()
    expect(vi.mocked(api.clarifyPlanningSession).mock.calls[0][1]).toMatchObject({ group_size: 2, requirements })
    expect(w.emitted('confirm')?.[0][0]).toMatchObject({ group_size: 2, requirements })
    expect(w.find('.summary-tags').text()).not.toContain('待采纳')
    w.unmount()
  })
  it('手填人数优先于旧提议，不会在点击开始时被覆盖', async () => {
    const requirements = { a: { kind: 'activity', values: ['唱歌'], source_text: '唱歌', capability_map: { '唱歌': 'singing' } } }
    vi.mocked(api.chatWithPlanner).mockResolvedValue({ reply: '两人？', proposal: { clarification: { group_size: 2, requirements } } })
    const w = mount(PlanningClarification, { props: { request: { ...request, message: '和伴侣见朋友' } } })
    await (w.vm as any).begin(); await flushPromises()
    await w.find('input[aria-label="出行人数"]').setValue(4)
    expect(w.find('.summary-tags').text()).toContain('4 人')
    await w.find('.clarify-start').trigger('click'); await flushPromises()
    expect(vi.mocked(api.clarifyPlanningSession).mock.calls[0][1].group_size).toBe(4)
    expect(vi.mocked(api.clarifyPlanningSession).mock.calls[0][1].requirements).toEqual(requirements)
    w.unmount()
  })
  it('拒绝推断人数不会提交它', async () => {
    vi.mocked(api.chatWithPlanner).mockResolvedValue({ reply: '两人？', proposal: { clarification: { group_size: 2 } } })
    const w = mount(PlanningClarification, { props: { request: { ...request, message: '和伴侣见朋友' } } })
    await (w.vm as any).begin(); await flushPromises()
    await w.findAll('button').find(b => b.text() === '暂不采纳')!.trigger('click')
    await w.find('.clarify-start').trigger('click'); await flushPromises()
    expect(vi.mocked(api.clarifyPlanningSession).mock.calls[0][1].group_size).toBeUndefined()
    w.unmount()
  })
  it('结构化需求被确认后带入初次规划', async () => {
    const requirements = { cuisine: { kind: 'food', values: ['湘菜'], excluded: [], source_text: '想吃湘菜' } }
    vi.mocked(api.chatWithPlanner).mockResolvedValue({ reply: '已整理', proposal: { clarification: { requirements } } })
    const w = mount(PlanningClarification, { props: { request } })
    await (w.vm as any).begin(); await flushPromises()
    await w.find('.clarify-start').trigger('click'); await flushPromises()
    expect(vi.mocked(api.clarifyPlanningSession).mock.calls[0][1].requirements).toEqual(requirements)
    w.unmount()
  })
})
