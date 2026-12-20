/** @vitest-environment jsdom */
import { mount } from '@vue/test-utils'
import { describe, expect, it } from 'vitest'
import MemoryReadExplanation from './MemoryReadExplanation.vue'
const selected = { memory_id: 'm', task_id: 'meal', task_label: '吃饭', description: '约会时喜欢湘菜', use: 'search', reason: '与用餐相关' }
describe('本次偏好使用说明', () => {
  it('不把旧版命中标签当作可解释的实际使用', () => {
    const w = mount(MemoryReadExplanation, { props: { context: { used_labels: ['湘菜'] } } })
    expect(w.find('details').exists()).toBe(false)
  })
  it('默认折叠，分开显示搜索、排序与缺少地点证据', () => {
    const w = mount(MemoryReadExplanation, { props: { context: { policy_version: 'decision_memory_v1', selected: [selected],
      outcomes: [{ ...selected, search_queries: ['湘菜'], rank_changed: true, status: 'not_verified', explanation: '已选地点尚无充分证据证明满足该偏好', selected_evidence: [] }] } } })
    expect(w.find('details').attributes('open')).toBeUndefined()
    expect(w.text()).toContain('保留基础搜索')
    expect(w.text()).toContain('尚无充分证据')
    expect(w.find('.evidence-supported').exists()).toBe(false)
  })
  it('未采用的偏好解释不会被显示成已满足', () => {
    const w = mount(MemoryReadExplanation, { props: { context: { policy_version: 'decision_memory_v1', selected: [],
      omitted: [{ memory_id: 'old', description: '喜欢咖啡馆', explanation: '本次没有咖啡环节' }] } } })
    expect(w.text()).toContain('本次未采用历史偏好')
    expect(w.text()).toContain('本次没有咖啡环节')
    expect(w.text()).toContain('不等于删除记忆')
  })
})
