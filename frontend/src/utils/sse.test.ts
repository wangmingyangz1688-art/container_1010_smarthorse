import { describe, expect, it } from 'vitest'

import { readSSEJsonStream, SSEJsonLineParser, SSEParseError } from './sse'

interface TestEvent {
  type: string
  message?: string
}

describe('SSEJsonLineParser', () => {
  it('保留跨 chunk 的不完整 JSON 行', () => {
    const parser = new SSEJsonLineParser<TestEvent>()

    expect(parser.push('data: {"type":"pro')).toEqual([])
    expect(parser.push('gress","message":"正在规划"}\n')).toEqual([
      { type: 'progress', message: '正在规划' },
    ])
  })

  it('支持 CRLF、多事件和结尾无换行', () => {
    const parser = new SSEJsonLineParser<TestEvent>()
    const events = parser.finish(
      'data: {"type":"progress"}\r\n\r\ndata: {"type":"complete"}'
    )

    expect(events).toEqual([
      { type: 'progress' },
      { type: 'complete' },
    ])
  })

  it('对损坏的 data JSON 给出显式错误', () => {
    const parser = new SSEJsonLineParser<TestEvent>()

    expect(() => parser.finish('data: {broken}')).toThrow(SSEParseError)
  })
})

describe('readSSEJsonStream', () => {
  it('能够处理逐字节切分的 UTF-8 SSE 数据', async () => {
    const source = [
      'data: {"type":"progress","message":"正在规划"}\n\n',
      'data: {"type":"complete","message":"完成"}\n\n',
    ].join('')
    const bytes = new TextEncoder().encode(source)
    const stream = new ReadableStream<Uint8Array>({
      start(controller) {
        for (const byte of bytes) controller.enqueue(Uint8Array.of(byte))
        controller.close()
      },
    })
    const events: TestEvent[] = []

    await readSSEJsonStream<TestEvent>(stream, (event) => events.push(event))

    expect(events).toEqual([
      { type: 'progress', message: '正在规划' },
      { type: 'complete', message: '完成' },
    ])
  })
})
