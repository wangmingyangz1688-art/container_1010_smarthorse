/** Conservative draft convenience, not a replacement for negotiated intent.
 * Only an explicit total at the start of a statement is adopted. Do not add
 * companion counts, resolve contradictions, or infer headcount from a scene.
 */
export function explicitGroupSize(text: string): number | '' {
  const clause = text.trim().split(/[，。；\n]/)[0]
  if (/(?:可能|大概|大约|如果|至少|至多|最多|最少|不确定|不是|不超过|或者|还是)/.test(clause)) return ''
  const counts = clause.match(/(?:\d+|[一二两三四五六七八九十百]+)\s*(?:个|人|位)/g) || []
  if (counts.length > 1 || /\d+\s*[-~至到]\s*\d+/.test(clause)) return ''
  if (/^(?:我)?(?:一个人|独自|独身)(?!.*(?:带|和|陪))/.test(clause)) return 1
  const match = clause.match(/^(?:(?:目前|这次|今天|我们|咱们|一共|总共|共有|共|是|有)\s*)*([0-9]+|[一二两三四五六七八九十]+)\s*(?:人(?!均|民|次|桌|餐|份)|(?:个|位)(?:男性朋友|女性朋友|男生|女生|男性|女性|朋友|哥们|人))/)
  if (!match) return ''
  const digits: Record<string, number> = { 一: 1, 二: 2, 两: 2, 三: 3, 四: 4, 五: 5, 六: 6, 七: 7, 八: 8, 九: 9 }
  const raw = match[1]
  const parts = raw.split('十')
  const count = /^\d+$/.test(raw) ? Number(raw) : parts.length === 2
    ? (parts[0] ? digits[parts[0]] : 1) * 10 + (parts[1] ? digits[parts[1]] : 0)
    : digits[raw]
  return Number.isSafeInteger(count) && count > 0 ? count : ''
}
