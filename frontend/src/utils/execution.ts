import type { ActionResult, ExecutableAction } from '@/types'

export type ActionStateById = Record<string, Partial<ActionResult> | undefined>

function actionStatus(actionId: string, states: ActionStateById): string {
  return states[actionId]?.status || 'pending'
}

/**
 * 计算一次批量执行的安全默认范围：
 * - 已成功动作不重复执行；
 * - 必选动作默认加入；
 * - 可选动作只有被用户明确选择后才加入。
 */
export function selectBatchActionIds(
  actions: ExecutableAction[],
  states: ActionStateById,
  selectedOptionalActionIds: ReadonlySet<string>
): string[] {
  return actions
    .filter((action) => actionStatus(action.action_id, states) !== 'success')
    .filter(
      (action) =>
        !action.is_optional || selectedOptionalActionIds.has(action.action_id)
    )
    .map((action) => action.action_id)
}

function buildTerminalTimeline(
  status: 'success' | 'failed',
  now: string
): Array<Record<string, any>> {
  return [
    { status: 'pending', text: '待确认', time: now, done: true },
    { status: 'processing', text: '执行中', time: now, done: true },
    {
      status,
      text: status === 'success' ? '执行成功' : '执行失败',
      time: now,
      done: true,
    },
  ]
}

function failedActionResult(
  action: ExecutableAction | undefined,
  actionId: string,
  message: string,
  now: string
): ActionResult {
  return {
    action_id: actionId,
    action_type: action?.action_type || 'unknown',
    description: action?.description || '',
    status: 'failed',
    status_text: '执行失败',
    success: false,
    message,
    completed_at: now,
    timeline: buildTerminalTimeline('failed', now),
  }
}

/**
 * 将后端批量结果与请求动作逐项对账。
 *
 * Promise 结束后，每个 requestedActionId 都会得到 success/failed 终态；
 * 缺失或重复结果会被视为协议错误，未知的额外结果不会污染页面状态。
 */
export function reconcileExecutionResults(
  actions: ExecutableAction[],
  requestedActionIds: string[],
  results: ActionResult[],
  now: string = new Date().toISOString()
): Record<string, ActionResult> {
  const actionsById = new Map(actions.map((action) => [action.action_id, action]))
  const resultsById = new Map<string, ActionResult[]>()

  for (const result of results) {
    if (!requestedActionIds.includes(result.action_id)) continue
    const sameIdResults = resultsById.get(result.action_id) || []
    sameIdResults.push(result)
    resultsById.set(result.action_id, sameIdResults)
  }

  const updates: Record<string, ActionResult> = {}
  for (const actionId of requestedActionIds) {
    const action = actionsById.get(actionId)
    const matchedResults = resultsById.get(actionId) || []

    if (matchedResults.length === 0) {
      updates[actionId] = failedActionResult(
        action,
        actionId,
        '服务端未返回该动作的执行结果',
        now
      )
      continue
    }

    if (matchedResults.length > 1) {
      updates[actionId] = failedActionResult(
        action,
        actionId,
        '服务端返回了重复的动作执行结果',
        now
      )
      continue
    }

    const result = matchedResults[0]
    const success = result.success === true && result.status !== 'failed'
    const status: 'success' | 'failed' = success ? 'success' : 'failed'
    updates[actionId] = {
      ...result,
      action_id: actionId,
      action_type: result.action_type || action?.action_type || 'unknown',
      description: result.description || action?.description || '',
      success,
      status,
      status_text:
        result.status_text || (success ? '执行成功' : '执行失败'),
      message:
        result.message || (success ? '执行成功' : '执行失败，未返回原因'),
      completed_at: result.completed_at || now,
      timeline: result.timeline || buildTerminalTimeline(status, now),
    }
  }

  return updates
}

/**
 * 网络或 HTTP 整体失败时，把本次请求范围全部回收到 failed 终态。
 */
export function failExecutionActions(
  actions: ExecutableAction[],
  requestedActionIds: string[],
  message: string,
  now: string = new Date().toISOString()
): Record<string, ActionResult> {
  const actionsById = new Map(actions.map((action) => [action.action_id, action]))
  return Object.fromEntries(
    requestedActionIds.map((actionId) => [
      actionId,
      failedActionResult(actionsById.get(actionId), actionId, message, now),
    ])
  )
}
