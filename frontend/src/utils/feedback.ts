export type FeedbackEventType = 'like' | 'dislike' | 'feedback'

const NEGATIVE_FEEDBACK_PATTERN =
  /(不(?:是|算)?(?:太|很|怎么|够)?(?:喜欢|合适|适合|满意|可以)|没(?:有)?(?:那么|太|很)?(?:喜欢|合适|适合|满意)|不好|太远|太贵|太累|太吵|别推|不要|油腻|排队(?:久|太久|时间长))/

const POSITIVE_FEEDBACK_PATTERN = /(喜欢|不错|合适|满意|可以|适合)/

/**
 * 将用户自然语言反馈归一为记忆事件类型。
 *
 * 否定表达必须先于肯定关键词匹配，避免“不喜欢”因包含“喜欢”而污染偏好记忆。
 */
export function inferFeedbackEventType(text: string): FeedbackEventType {
  const normalized = text.trim()
  if (!normalized) return 'feedback'
  if (NEGATIVE_FEEDBACK_PATTERN.test(normalized)) return 'dislike'
  if (POSITIVE_FEEDBACK_PATTERN.test(normalized)) return 'like'
  return 'feedback'
}
