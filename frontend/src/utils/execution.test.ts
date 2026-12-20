import { describe, expect, it } from 'vitest'

import type { ActionResult, ExecutableAction } from '@/types'
import {
  failExecutionActions,
  reconcileExecutionResults,
  selectBatchActionIds,
} from './execution'

const actions: ExecutableAction[] = [
  {
    action_id: 'required',
    action_type: 'book_restaurant',
    description: '预订餐厅',
    params: {},
  },
  {
    action_id: 'optional',
    action_type: 'check_queue',
    description: '查询排队',
    is_optional: true,
    params: {},
  },
  {
    action_id: 'done',
    action_type: 'book_activity',
    description: '已购票',
    params: {},
  },
]

describe('selectBatchActionIds', () => {
  it('默认排除可选动作和已成功动作', () => {
    expect(
      selectBatchActionIds(
        actions,
        { done: { status: 'success' } },
        new Set()
      )
    ).toEqual(['required'])
  })

  it('只有用户明确选择后才加入可选动作', () => {
    expect(
      selectBatchActionIds(
        actions,
        { done: { status: 'success' } },
        new Set(['optional'])
      )
    ).toEqual(['required', 'optional'])
  })
})

describe('reconcileExecutionResults', () => {
  it('按 action_id 合并结果，并将缺失结果转为失败终态', () => {
    const results: ActionResult[] = [
      {
        action_id: 'required',
        action_type: 'book_restaurant',
        description: '预订餐厅',
        success: true,
        message: '成功',
      },
      {
        action_id: 'unknown',
        action_type: 'check_queue',
        description: '未知动作',
        success: true,
        message: '不应写入',
      },
    ]

    const updates = reconcileExecutionResults(
      actions,
      ['required', 'optional'],
      results,
      '2026-07-23T10:00:00.000Z'
    )

    expect(updates.required.status).toBe('success')
    expect(updates.optional.status).toBe('failed')
    expect(updates.optional.message).toContain('未返回')
    expect(updates.unknown).toBeUndefined()
  })

  it('将重复结果视为协议错误，不遗留 processing', () => {
    const duplicate: ActionResult = {
      action_id: 'required',
      action_type: 'book_restaurant',
      description: '预订餐厅',
      success: true,
      message: '成功',
    }

    const updates = reconcileExecutionResults(
      actions,
      ['required'],
      [duplicate, duplicate]
    )

    expect(updates.required.status).toBe('failed')
    expect(updates.required.message).toContain('重复')
  })
})

describe('failExecutionActions', () => {
  it('在整体请求失败时回收全部请求动作', () => {
    const updates = failExecutionActions(
      actions,
      ['required', 'optional'],
      '执行异常: HTTP 500'
    )

    expect(Object.values(updates).map((item) => item.status)).toEqual([
      'failed',
      'failed',
    ])
    expect(updates.required.message).toContain('HTTP 500')
  })
})
