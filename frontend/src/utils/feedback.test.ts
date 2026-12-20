import { describe, expect, it } from 'vitest'

import { inferFeedbackEventType } from './feedback'

describe('inferFeedbackEventType', () => {
  it.each([
    '不喜欢这个地方',
    '这家餐厅不合适',
    '这里不适合孩子',
    '我不是很喜欢这个安排',
    '这个安排不是很合适',
    '整体不太满意',
    '没有那么喜欢这家店',
    '整体不满意',
    '价格太贵',
    '排队太久',
    '不要再推荐这里',
  ])('将否定反馈识别为 dislike：%s', (text) => {
    expect(inferFeedbackEventType(text)).toBe('dislike')
  })

  it.each([
    '很喜欢这个地方',
    '这家餐厅不错',
    '这个安排很合适',
    '适合孩子',
    '整体满意',
    '这个方案可以',
  ])('将肯定反馈识别为 like：%s', (text) => {
    expect(inferFeedbackEventType(text)).toBe('like')
  })

  it.each(['', '   ', '希望增加一个室内活动'])('将无明确倾向的反馈保留为 feedback：%s', (text) => {
    expect(inferFeedbackEventType(text)).toBe('feedback')
  })
})
