import { afterEach, describe, expect, it, vi } from 'vitest'

import { executeActions, executeAllActions, planActivityStream } from './api'
import type { ActivityPlan, SSEEvent } from '@/types'

const plan: ActivityPlan = {
  city: '南京',
  date: '2026-07-22',
  start_time: '14:00',
  end_time: '18:00',
  timeline: [],
}

function responseFromChunks(chunks: string[]): Response {
  const encoder = new TextEncoder()
  const body = new ReadableStream<Uint8Array>({
    start(controller) {
      for (const chunk of chunks) controller.enqueue(encoder.encode(chunk))
      controller.close()
    },
  })
  return new Response(body, {
    status: 200,
    headers: { 'Content-Type': 'text/event-stream' },
  })
}

afterEach(() => {
  vi.unstubAllGlobals()
})

describe('planActivityStream', () => {
  it('跨 chunk 还原事件，并且 complete 只回调一次', async () => {
    const progress = JSON.stringify({
      type: 'progress',
      step: 1,
      total: 2,
      percent: 50,
      message: '正在规划',
    })
    const complete = JSON.stringify({
      type: 'complete',
      success: true,
      message: '完成',
      data: plan,
    })
    const fetchMock = vi.fn().mockResolvedValue(responseFromChunks([
      'data: ' + progress.slice(0, 18),
      progress.slice(18) + '\n\ndata: ' + complete + '\n\n',
      'data: ' + complete + '\n\n',
    ]))
    vi.stubGlobal('fetch', fetchMock)
    const events: SSEEvent[] = []

    const result = await planActivityStream(
      { message: '下午出去走走', city: '南京' },
      (event) => events.push(event)
    )

    expect(result).toEqual(plan)
    expect(events.map((event) => event.type)).toEqual(['progress', 'complete'])
    expect(fetchMock).toHaveBeenCalledTimes(1)
  })

  it('没有 complete 时显式失败且不会自动发起第二次请求', async () => {
    const progress = JSON.stringify({
      type: 'progress',
      step: 1,
      total: 2,
      percent: 50,
      message: '正在规划',
    })
    const fetchMock = vi.fn().mockResolvedValue(
      responseFromChunks(['data: ' + progress + '\n\n'])
    )
    vi.stubGlobal('fetch', fetchMock)

    await expect(
      planActivityStream({ message: '下午出去走走', city: '南京' })
    ).rejects.toThrow('未获取到活动方案')
    expect(fetchMock).toHaveBeenCalledTimes(1)
  })

  it('将 degraded 事件保留为可重试的 503 错误', async () => {
    const errorEvent = JSON.stringify({
      type: 'error',
      success: false,
      message: '规划服务暂时无法生成可信方案，请稍后重试',
      error_code: 'PLAN_DEGRADED',
      retryable: true,
    })
    const fetchMock = vi.fn().mockResolvedValue(
      responseFromChunks(['data: ' + errorEvent + '\n\n'])
    )
    vi.stubGlobal('fetch', fetchMock)

    await expect(
      planActivityStream({ message: '下午出去走走', city: '南京' })
    ).rejects.toMatchObject({
      status: 503,
      errorCode: 'PLAN_DEGRADED',
      retryable: true,
    })
    expect(fetchMock).toHaveBeenCalledTimes(1)
  })

  it('将后端 error 事件作为显式错误透传且只请求一次', async () => {
    const errorEvent = JSON.stringify({
      type: 'error',
      success: false,
      message: '地图服务暂时不可用',
    })
    const fetchMock = vi.fn().mockResolvedValue(
      responseFromChunks(['data: ' + errorEvent + '\n\n'])
    )
    vi.stubGlobal('fetch', fetchMock)

    await expect(
      planActivityStream({ message: '下午出去走走', city: '南京' })
    ).rejects.toThrow('地图服务暂时不可用')
    expect(fetchMock).toHaveBeenCalledTimes(1)
  })
})
describe('execution API', () => {
  it('executeAllActions 默认不提交可选动作', async () => {
    const fetchMock = vi.fn().mockResolvedValue(
      new Response(JSON.stringify({
        success: true,
        message: '完成',
        plan_id: 'plan-1',
        all_success: true,
        results: [],
      }), {
        status: 200,
        headers: { 'Content-Type': 'application/json' },
      })
    )
    vi.stubGlobal('fetch', fetchMock)

    await executeAllActions({
      ...plan,
      plan_id: 'plan-1',
      executable_actions: [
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
      ],
    })

    const [, options] = fetchMock.mock.calls[0]
    expect(JSON.parse(String(options?.body)).action_ids).toEqual(['required'])
  })

  it('只有可选动作时不发送空 action_ids 请求', async () => {
    const fetchMock = vi.fn()
    vi.stubGlobal('fetch', fetchMock)

    const response = await executeAllActions({
      ...plan,
      plan_id: 'plan-optional',
      executable_actions: [
        {
          action_id: 'optional',
          action_type: 'check_queue',
          description: '查询排队',
          is_optional: true,
          params: {},
        },
      ],
    })

    expect(fetchMock).not.toHaveBeenCalled()
    expect(response.results).toEqual([])
    expect(response.summary).toBe('未发送执行请求')
  })

  it('将 HTTP 错误详情作为 ApiError 透传', async () => {
    const fetchMock = vi.fn().mockResolvedValue(
      new Response(JSON.stringify({ detail: '执行服务暂时不可用' }), {
        status: 503,
        statusText: 'Service Unavailable',
        headers: { 'Content-Type': 'application/json' },
      })
    )
    vi.stubGlobal('fetch', fetchMock)

    await expect(
      executeActions({
        plan_id: 'plan-1',
        plan,
        action_ids: ['required'],
      })
    ).rejects.toMatchObject({
      name: 'ApiError',
      status: 503,
      message: '执行服务暂时不可用',
    })
  })
})
