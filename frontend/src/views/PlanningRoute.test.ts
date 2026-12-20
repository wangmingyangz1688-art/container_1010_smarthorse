/** @vitest-environment jsdom */
import { mount, flushPromises } from '@vue/test-utils'
import { createRouter, createMemoryHistory } from 'vue-router'
import { beforeEach, afterEach, describe, expect, it, vi } from 'vitest'
import App from '@/App.vue'
import Home from '@/views/Home.vue'
import Result from '@/views/Result.vue'

vi.mock('@/services/api', () => ({
  getVenuePhoto: vi.fn().mockResolvedValue({ success: true, data: { photo_urls: [] } }),
  planActivityStream: vi.fn(), checkQueueStatus: vi.fn(), executeActions: vi.fn(), submitMemoryFeedback: vi.fn(),
}))

const request = { city: '南京', message: '看展', start_time: '14:00', duration_hours: 4 }
const plan = { plan_id: 'route-plan', city: '南京', date: '2026-09-26', start_time: '14:00', end_time: '18:00',
  budget: { total: 0 }, timeline: [], executable_actions: [], share_message: '', overall_tips: '' }

async function appAt(path: string) {
  const router = createRouter({ history: createMemoryHistory(), routes: [
    { path: '/', component: Home }, { path: '/result', component: Result },
  ] })
  await router.push(path)
  await router.isReady()
  const warn = vi.fn()
  const wrapper = mount(App, { global: { plugins: [router], config: { warnHandler: warn }, stubs: {
    // Keep the real out-in Transition: the default stub hides fragment-root failures.
    transition: false,
    PlanMap: true,
    PlanningAssistant: { template: '<aside class="assistant-test">规划助手</aside>' },
    PlanningClarification: true,
  } } })
  await flushPromises()
  return { wrapper, router, warn }
}

describe('完整规划路由的页面过渡', () => {
  beforeEach(() => {
    vi.useFakeTimers()
    sessionStorage.setItem('activityPlan', JSON.stringify(plan))
    sessionStorage.setItem('activityRequest', JSON.stringify(request))
    vi.spyOn(console, 'log').mockImplementation(() => {})
  })
  afterEach(() => { vi.clearAllTimers(); vi.useRealTimers(); vi.restoreAllMocks(); sessionStorage.clear() })

  it('从首页进入结果页后，方案和助手均显示且没有非元素根节点警告', async () => {
    const { wrapper, router, warn } = await appAt('/')
    try {
      expect(wrapper.find('.home-page').exists()).toBe(true)
      await router.push('/result')
      await flushPromises()
      await vi.advanceTimersByTimeAsync(500)
      await flushPromises()
      expect(wrapper.find('.summary-title').text()).toContain('南京活动方案')
      expect(wrapper.find('.assistant-test').exists()).toBe(true)
      expect(warn.mock.calls.some(call => String(call[0]).includes('non-element root'))).toBe(false)
      await router.push('/')
      await vi.advanceTimersByTimeAsync(500)
      await flushPromises()
      expect(wrapper.find('.home-page').exists()).toBe(true)
    } finally { wrapper.unmount() }
  })

  it('直接打开结果页支持有缓存和无缓存两种状态', async () => {
    const loaded = await appAt('/result')
    try {
      expect(loaded.wrapper.find('.summary-title').text()).toContain('南京活动方案')
      expect(loaded.warn.mock.calls.some(call => String(call[0]).includes('non-element root'))).toBe(false)
    } finally { loaded.wrapper.unmount() }
    sessionStorage.clear()
    const empty = await appAt('/result')
    try { expect(empty.wrapper.text()).toContain('暂无活动方案') }
    finally { empty.wrapper.unmount() }
  })
})
