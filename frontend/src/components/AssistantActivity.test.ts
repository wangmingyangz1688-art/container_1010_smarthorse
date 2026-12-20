/** @vitest-environment jsdom */
import { mount } from '@vue/test-utils'
import { describe, it, expect, vi } from 'vitest'
import AssistantActivity from './AssistantActivity.vue'
describe('助手处理中提示', () => {
  it('显示真实等待时长且卸载后清理计时器', async () => {
    vi.useFakeTimers()
    const w = mount(AssistantActivity, { props: { label: '正在搜索候选' } })
    expect(w.find('.activity-spinner').exists()).toBe(true)
    await vi.advanceTimersByTimeAsync(22000)
    expect(w.text()).toContain('已等待 22 秒')
    expect(w.text()).toContain('仍在等待处理结果')
    w.unmount(); expect(vi.getTimerCount()).toBe(0)
    vi.useRealTimers()
  })
})
