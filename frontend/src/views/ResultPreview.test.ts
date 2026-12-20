/** @vitest-environment jsdom */
import { mount, flushPromises } from '@vue/test-utils'
import { createRouter, createMemoryHistory } from 'vue-router'
import { defineComponent } from 'vue'
import { beforeEach, afterEach, describe, expect, it, vi } from 'vitest'
import Result from './Result.vue'
import { getVenuePhoto } from '@/services/api'

vi.mock('@/services/api', () => ({
  getVenuePhoto: vi.fn().mockResolvedValue({ success: true, data: { photo_urls: ['https://example.test/place.jpg'] } }),
  checkQueueStatus: vi.fn(), executeActions: vi.fn(), submitMemoryFeedback: vi.fn(),
}))
const assistant = defineComponent({ name: 'PlanningAssistant', props: ['plan', 'request'], emits: ['updated', 'preview', 'progress'], template: '<aside />' })
const map = defineComponent({ name: 'PlanMap', props: ['points', 'city'], template: '<div class="test-map">{{ points }}</div>' })
const oldPlan = { plan_id: 'old', plan_version_id: 'v1', city: '南京', date: '2026-09-27', start_time: '10:00', end_time: '12:00',
  budget: { total: 100 }, executable_actions: [], timeline: [
    { item_id: 'one', order: 1, activity_type: 'play', title: '游玩', venue_name: '原公园', venue_location: { longitude: 118.7, latitude: 32.1 }, start_time: '10:00', end_time: '12:00', estimated_cost: 100 },
    { item_id: 'two', order: 2, activity_type: 'eat', title: '午餐', venue_name: '保留餐厅', venue_location: { longitude: 118.9, latitude: 32.2 }, start_time: '12:10', end_time: '13:00', estimated_cost: 0 },
  ] }
const nextPlan = { ...oldPlan, plan_id: 'new', budget: { total: 80 }, timeline: [{ ...oldPlan.timeline[0], item_id: 'new-one', venue_name: '新博物馆', venue_location: { longitude: 118.8, latitude: 32.2 } }, oldPlan.timeline[1]] }
const change = { phase: 'preview', change: { operation: 'full_replan', change_id: 'c1' }, preview_plan: nextPlan, diff: [{ before: null, after: nextPlan.timeline[0] }] }

async function render() {
  const router = createRouter({ history: createMemoryHistory(), routes: [{ path: '/', component: Result }] })
  await router.push('/'); await router.isReady()
  const wrapper = mount(Result, { global: { plugins: [router], stubs: { PlanningAssistant: assistant, PlanMap: map } } })
  await flushPromises()
  return wrapper
}

describe('真实方案预览', () => {
  it('底部只保留确认安排，无待执行项目时不显示空操作栏', async () => {
    let w = await render()
    expect(w.find('.bottom-bar').exists()).toBe(false)
    w.unmount()
    sessionStorage.setItem('activityPlan', JSON.stringify({ ...oldPlan, executable_actions: [{ action_id: 'booking', action_type: 'restaurant_booking', description: '预约餐厅', is_optional: false, parameters: {} }] }))
    w = await render()
    expect(w.findAll('.bottom-bar button')).toHaveLength(1)
    expect(w.find('.bottom-bar button').text()).toContain('确认并一键安排')
    expect(w.find('.bottom-bar').text()).not.toContain('重新规划')
    expect(w.find('.bottom-bar').text()).not.toContain('换一套')
    w.unmount()
  })

  it('移除卡片更换入口，单站状态只标注实际目标，并在取消后清理', async () => {
    const w = await render()
    expect(w.find('.replace-btn').exists()).toBe(false)
    expect(w.find('.replace-reason-panel').exists()).toBe(false)
    expect(w.text()).toContain('在右侧小助手中选择站点')
    const running = { ...change, phase: 'running', stage: '正在搜索候选', change: { operation: 'replace_item', change_id: 'c1', target_item_id: 'one' } }
    w.findComponent(assistant).vm.$emit('progress', { change: running, reconnecting: false })
    await flushPromises()
    const cards = w.findAll('.timeline-card')
    expect(cards[0].find('.change-status').text()).toContain('正在更换这一站')
    expect(cards[1].find('.change-status').exists()).toBe(false)
    expect(w.find('.whole-plan-change').exists()).toBe(false)
    expect(w.text()).not.toContain('重构中')
    expect(JSON.parse(sessionStorage.getItem('activityPlan')!).plan_id).toBe('old')
    w.findComponent(assistant).vm.$emit('progress', { change: { ...running, phase: 'cancelled' }, reconnecting: false })
    await flushPromises()
    expect(w.find('.change-status').exists()).toBe(false)
    expect(w.find('.change-target').exists()).toBe(false)
    w.unmount()
  })

  it('整套重排只展示路线横幅，失败后停止动画且保留原方案', async () => {
    const w = await render()
    const running = { ...change, phase: 'running', stage: '生成新行程' }
    w.findComponent(assistant).vm.$emit('progress', { change: running, reconnecting: false })
    await flushPromises()
    expect(w.find('.whole-plan-change').text()).toContain('正在重新安排整套方案')
    expect(w.find('.whole-plan-change .spinning').exists()).toBe(true)
    expect(w.find('.timeline-card .change-status').exists()).toBe(false)
    w.findComponent(assistant).vm.$emit('progress', { change: { ...running, phase: 'failed' }, reconnecting: false })
    await flushPromises()
    expect(w.find('.whole-plan-change').text()).toContain('修改已停止')
    expect(w.find('.spinning').exists()).toBe(false)
    expect(w.find('.timeline').text()).toContain('原公园')
    w.unmount()
  })

  it('单站预览的新 ID 通过差异映射定位，保留站不标注', async () => {
    const w = await render()
    const preview = { ...change, change: { operation: 'replace_item', change_id: 'c1', target_item_id: 'one' }, diff: [{ item_id: 'one', before: oldPlan.timeline[0], after: nextPlan.timeline[0] }] }
    w.findComponent(assistant).vm.$emit('progress', { change: preview, reconnecting: false })
    w.findComponent(assistant).vm.$emit('preview', preview)
    await flushPromises()
    expect(w.find('.timeline-card .change-status').text()).toContain('预览已就绪')
    expect(w.findAll('.timeline-card')[1].find('.change-status').exists()).toBe(false)
    w.unmount()
  })

  beforeEach(() => {
    vi.mocked(getVenuePhoto).mockResolvedValue({ success: true, message: 'ok', data: { name: '测试地点', city: '南京', photo_url: 'https://example.test/place.jpg', photo_urls: ['https://example.test/place.jpg'], source: 'test' } })
    sessionStorage.setItem('activityPlan', JSON.stringify(oldPlan))
    sessionStorage.setItem('activityRequest', JSON.stringify({ city: '南京', message: '看展' }))
    vi.spyOn(console, 'log').mockImplementation(() => {})
  })
  afterEach(() => { sessionStorage.clear(); vi.restoreAllMocks() })

  it('渲染新地点卡片、照片、地图，切换原方案不覆盖正式缓存', async () => {
    const w = await render()
    w.findComponent(assistant).vm.$emit('preview', change)
    await flushPromises()
    expect(w.find('.preview-banner').text()).toContain('尚未采纳')
    expect(w.find('.timeline').text()).toContain('新博物馆')
    expect(w.find('.test-map').text()).toContain('118.8')
    expect(w.find('.card-image img').attributes('src')).toContain('place.jpg')
    expect(w.find('.timeline-card').classes()).toContain('preview-changed')
    expect(w.find('.bottom-bar').exists()).toBe(false)
    expect(w.findComponent(assistant).props('plan').plan_id).toBe('old')
    expect(JSON.parse(sessionStorage.getItem('activityPlan')!).plan_id).toBe('old')
    await w.findAll('.preview-controls button').find(b => b.text() === '查看原方案')!.trigger('click')
    await flushPromises()
    expect(w.find('.timeline').text()).toContain('原公园')
    expect(w.find('.test-map').text()).toContain('118.7')
    w.findComponent(assistant).vm.$emit('preview', null)
    await flushPromises()
    expect(w.find('.preview-banner').exists()).toBe(false)
    expect(w.find('.timeline').text()).toContain('原公园')
    w.unmount()
  })

  it('单人隐藏分享，多人默认折叠且仍可展开', async () => {
    sessionStorage.setItem('activityPlan', JSON.stringify({ ...oldPlan, parsed_intent: { group_size: 1 } }))
    let w = await render()
    expect(w.find('.share-section').exists()).toBe(false); w.unmount()
    sessionStorage.setItem('activityPlan', JSON.stringify({ ...oldPlan, parsed_intent: { group_size: 3 } }))
    w = await render()
    expect(w.find('.share-section').element.tagName).toBe('DETAILS')
    expect(w.find('.share-section').attributes('open')).toBeUndefined()
    w.unmount()
  })
  it('规则满分也不能显示为所有需求已满足', async () => {
    sessionStorage.setItem('activityPlan', JSON.stringify({ ...oldPlan,
      quality_report: { passed: true, score: 100, error_count: 0, warning_count: 1, needs_requirement_review: true, issues: [] } }))
    const w = await render()
    expect(w.text()).toContain('需求证据待核验 · 不代表全部满足')
    expect(w.text()).toContain('需求待核验 · 规则检查 100分')
    expect(w.text()).not.toContain('规则质检已通过')
    w.unmount()
  })
  it('只有采纳后的 updated 事件持久化新方案', async () => {
    const w = await render()
    w.findComponent(assistant).vm.$emit('preview', change)
    await flushPromises()
    const committed = { ...nextPlan, plan_version_id: 'v2' }
    w.findComponent(assistant).vm.$emit('updated', committed, { city: '南京' })
    w.findComponent(assistant).vm.$emit('preview', null)
    await flushPromises()
    expect(JSON.parse(sessionStorage.getItem('activityPlan')!).plan_id).toBe('new')
    expect(w.find('.timeline').text()).toContain('新博物馆')
    w.unmount()
  })
})
