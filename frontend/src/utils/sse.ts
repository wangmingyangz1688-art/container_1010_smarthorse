export class SSEParseError extends Error {
  readonly payload: string

  constructor(payload: string) {
    super('SSE data 不是有效的 JSON')
    this.name = 'SSEParseError'
    this.payload = payload
  }
}

/**
 * 解析当前后端使用的单行 JSON SSE 协议，并跨网络 chunk 保存未完成行。
 */
export class SSEJsonLineParser<T> {
  private buffer = ''

  push(chunk: string): T[] {
    this.buffer += chunk
    return this.drain(false)
  }

  finish(chunk = ''): T[] {
    this.buffer += chunk
    return this.drain(true)
  }

  private drain(flush: boolean): T[] {
    const lines = this.buffer.split('\n')
    this.buffer = flush ? '' : (lines.pop() || '')

    const events: T[] = []
    for (const rawLine of lines) {
      const line = rawLine.endsWith('\r') ? rawLine.slice(0, -1) : rawLine
      if (!line.startsWith('data:')) continue

      const payload = line.slice(5).trimStart()
      if (!payload) continue

      try {
        events.push(JSON.parse(payload) as T)
      } catch {
        throw new SSEParseError(payload)
      }
    }
    return events
  }
}

/**
 * 使用流式 TextDecoder 读取 SSE，确保 UTF-8 字符和 JSON 都可跨 chunk。
 */
export async function readSSEJsonStream<T>(
  stream: ReadableStream<Uint8Array>,
  onEvent: (event: T) => void
): Promise<void> {
  const reader = stream.getReader()
  const decoder = new TextDecoder()
  const parser = new SSEJsonLineParser<T>()

  const dispatch = (events: T[]) => {
    for (const event of events) onEvent(event)
  }

  try {
    while (true) {
      const { value, done } = await reader.read()
      if (done) break
      dispatch(parser.push(decoder.decode(value, { stream: true })))
    }

    dispatch(parser.finish(decoder.decode()))
  } catch (error) {
    try {
      await reader.cancel()
    } catch {
      // 原始解析或业务错误优先，不用取消流失败覆盖它。
    }
    throw error
  } finally {
    reader.releaseLock()
  }
}
