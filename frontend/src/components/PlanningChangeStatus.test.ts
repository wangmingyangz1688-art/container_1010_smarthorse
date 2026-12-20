/** @vitest-environment jsdom */
import { mount } from '@vue/test-utils'
import { describe, expect, it } from 'vitest'
import PlanningChangeStatus from './PlanningChangeStatus.vue'
import type { PlanningChange } from '@/services/planningSession'

function change(phase: string, operation = 'replace_item'): PlanningChange {
  return { change: { change_id: 'c1', operation, target_item_id: 'i1', feedback_text: '', status: phase, derived_constraints: {} }, phase, stage: '核对相邻路线', error: '', diff: [], warnings: [] }
}

describe('更换状态展示', () => {
  it('单站与整套采用不同标题，只在运行中旋转', async () => {
    const w = mount(PlanningChangeStatus, { props: { change: change('running'), compact: true } })
    expect(w.text()).toContain('正在更换这一站')
    expect(w.text()).toContain('核对相邻路线')
    expect(w.find('.spinning').exists()).toBe(true)
    await w.setProps({ change: change('running', 'full_replan') })
    expect(w.text()).toContain('正在重新安排整套方案')
    await w.setProps({ reconnecting: true })
    expect(w.text()).toContain('进度正在重连')
    expect(w.find('.spinning').exists()).toBe(false)
    expect(w.text()).not.toContain('核对相邻路线')
    await w.find('button').trigger('click')
    expect(w.emitted('open')).toHaveLength(1)
    w.unmount()
  })

  it.each([
    ['pending_confirmation', '待确认修改'],
    ['waiting_input', '等待补充'],
    ['preview', '预览已就绪'],
    ['failed', '修改已停止'],
  ])('%s 不伪装成仍在处理', (phase, label) => {
    const w = mount(PlanningChangeStatus, { props: { change: change(phase) } })
    expect(w.text()).toContain(label)
    expect(w.find('.spinning').exists()).toBe(false)
    expect(w.text()).not.toContain('核对相邻路线')
    w.unmount()
  })

  it.each(['applied', 'cancelled', 'rejected'])('%s 后移除状态卡', phase => {
    const w = mount(PlanningChangeStatus, { props: { change: change(phase) } })
    expect(w.find('.change-status').exists()).toBe(false)
    w.unmount()
  })
})
