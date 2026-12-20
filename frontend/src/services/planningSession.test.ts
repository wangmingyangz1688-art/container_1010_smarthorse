import { afterEach, describe, expect, it, vi } from 'vitest'
import { chatWithPlanner, PlanningSessionError } from './planningSession'

afterEach(() => vi.unstubAllGlobals())

describe('planning session HTTP errors', () => {
  it('preserves safe diagnostic code and message for the assistant', async () => {
    vi.stubGlobal('fetch', vi.fn().mockResolvedValue({ ok: false, json: async () => ({ detail: {
      message: '模型服务鉴权失败', code: 'MODEL_AUTH_FAILED', retryable: false, error_id: 'diagnostic-id',
    } }) }))
    const error = await chatWithPlanner('session', 'test').catch(e => e)
    expect(error).toBeInstanceOf(PlanningSessionError)
    expect(error).toMatchObject({ message: '模型服务鉴权失败', code: 'MODEL_AUTH_FAILED', retryable: false, errorId: 'diagnostic-id' })
  })
  it('continues to handle legacy text errors', async () => {
    vi.stubGlobal('fetch', vi.fn().mockResolvedValue({ ok: false, json: async () => ({ detail: '会话不存在' }) }))
    await expect(chatWithPlanner('session', 'test')).rejects.toThrow('会话不存在')
  })
})
