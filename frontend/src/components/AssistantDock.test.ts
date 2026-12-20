/** @vitest-environment jsdom */
import { mount, flushPromises } from '@vue/test-utils'
import { describe, expect, it, beforeEach, vi } from 'vitest'
import AssistantDock from './AssistantDock.vue'

describe('右侧助手面板', () => {
  beforeEach(() => sessionStorage.clear())

  it('焦点不在助手里时 Escape 仍可收起，卸载后移除监听', async () => {
    const changed = vi.fn()
    const wrapper = mount(AssistantDock, { props: { modelValue: true, 'onUpdate:modelValue': changed } })
    document.dispatchEvent(new KeyboardEvent('keydown', { key: 'Escape' }))
    await flushPromises()
    expect(changed).toHaveBeenCalledExactlyOnceWith(false)
    wrapper.unmount()
    document.dispatchEvent(new KeyboardEvent('keydown', { key: 'Escape' }))
    expect(changed).toHaveBeenCalledTimes(1)
  })

  it('收起时不拦截 Escape，展开状态可以供下一页恢复', async () => {
    const wrapper = mount(AssistantDock, { props: { modelValue: false } })
    document.dispatchEvent(new KeyboardEvent('keydown', { key: 'Escape' }))
    expect(wrapper.emitted('update:modelValue')).toBeUndefined()
    await wrapper.setProps({ modelValue: true })
    await flushPromises()
    expect(sessionStorage.getItem('planningAssistantOpen')).toBe('true')
    expect(wrapper.find('.dock-scroll').exists()).toBe(true)
    expect(wrapper.find('.dock-footer').exists()).toBe(true)
    wrapper.unmount()
  })
})
