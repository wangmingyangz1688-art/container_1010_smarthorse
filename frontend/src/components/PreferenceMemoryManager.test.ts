/** @vitest-environment jsdom */
import { mount, flushPromises } from '@vue/test-utils'
import { beforeEach, describe, expect, it, vi } from 'vitest'
import PreferenceMemoryManager from './PreferenceMemoryManager.vue'
const api = vi.hoisted(() => ({ listMemories: vi.fn(), decideMemory: vi.fn(), memoryScope: vi.fn(() => '情侣约会') }))
vi.mock('@/services/memoryWrites', () => api)
async function expand(w: any) {
  w.find('details').element.open = true
  await w.find('details').trigger('toggle'); await flushPromises()
}
beforeEach(() => { vi.clearAllMocks(); api.listMemories.mockResolvedValue({ preferences: [] }); api.decideMemory.mockResolvedValue({}) })
describe('独立偏好管理', () => {
  it('没有反馈也能打开管理，默认折叠且只在展开后读取', async () => {
    const w = mount(PreferenceMemoryManager, { props: { sessionId: 's1' } })
    expect(w.find('details').element.open).toBe(false)
    expect(api.listMemories).not.toHaveBeenCalled()
    await expand(w)
    expect(api.listMemories).toHaveBeenCalledWith('s1')
    expect(w.text()).toContain('暂时没有整理好的偏好')
    expect(w.find('textarea').exists()).toBe(false)
    w.unmount()
  })
  it('提取完成只提示有更新，不强行展开管理', async () => {
    const w = mount(PreferenceMemoryManager, { props: { sessionId: 's1', refreshToken: 0 } })
    await w.setProps({ refreshToken: 1 })
    expect(w.text()).toContain('有待查看')
    expect(w.find('details').element.open).toBe(false)
    expect(api.listMemories).not.toHaveBeenCalled()
    await expand(w)
    expect(w.find('.preference-badge').exists()).toBe(false)
    w.unmount()
  })
  it('冲突确认显示旧偏好并明确传递被替代的记录', async () => {
    api.listMemories.mockResolvedValue({ preferences: [
      { id: 'old', scope: 'scene', scenario: 'couple_date', subject: '餐厅', status: 'active', description: '喜欢热闹', conflicts_with: [] },
      { id: 'new', scope: 'scene', scenario: 'couple_date', subject: '餐厅', status: 'candidate', description: '喜欢安静', conflicts_with: ['old'] },
    ] })
    const w = mount(PreferenceMemoryManager, { props: { sessionId: 's1' } })
    await expand(w)
    expect(w.find('.preference-error').text()).toContain('喜欢热闹')
    await w.findAll('button').find(b => b.text() === '替代上述旧偏好并记住')!.trigger('click')
    await flushPromises()
    expect(api.decideMemory).toHaveBeenCalledWith('s1', 'new', 'confirm', ['old'])
    w.unmount()
  })
  it('切换会话后不展示旧会话迟到的结果', async () => {
    let resolve!: (value: any) => void
    api.listMemories.mockImplementationOnce(() => new Promise(r => { resolve = r }))
    const w = mount(PreferenceMemoryManager, { props: { sessionId: 's1' } })
    await expand(w)
    await w.setProps({ sessionId: 's2' })
    resolve({ preferences: [{ id: 'old', description: '旧会话偏好', conflicts_with: [] }] })
    await flushPromises()
    expect(w.text()).not.toContain('旧会话偏好')
    expect(w.find('details').element.open).toBe(false)
    w.unmount()
  })
})
