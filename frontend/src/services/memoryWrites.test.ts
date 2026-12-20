/** @vitest-environment jsdom */
import { afterEach, expect, it, vi } from 'vitest'
import { memoryRequestId, writeFeedback } from './memoryWrites'
afterEach(() => { vi.useRealTimers(); vi.unstubAllGlobals() })
it('兼容没有randomUUID的HTTP页面，生成独立去重ID', () => {
  vi.stubGlobal('crypto', { getRandomValues: (bytes: Uint8Array) => bytes.fill(42) })
  expect(memoryRequestId()).toBe('memory_' + '2a'.repeat(16))
})
it('反馈请求10秒超时中止，提示结果未确认而非假定失败', async () => {
  vi.useFakeTimers()
  vi.stubGlobal('fetch', vi.fn((_url: string, options: RequestInit) => new Promise((_resolve, reject) => {
    options.signal!.addEventListener('abort', () => reject(new DOMException('aborted', 'AbortError')))
  })))
  const assertion = expect(writeFeedback('s', { request_id: 'r' })).rejects.toThrow('尚未确认提交结果')
  await vi.advanceTimersByTimeAsync(10000); await assertion
  expect(fetch).toHaveBeenCalledTimes(1)
})
