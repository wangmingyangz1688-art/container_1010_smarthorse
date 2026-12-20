"""Bounded selection protocol: refusal, malformed output and service errors differ."""
from math import isfinite
from .planning_decisions import PlanningDecisionRequired, PlanningServiceError


INSTRUCTION = '''从提供的 candidates 中选择一个地点，只能使用真实候选 id。
遵循 effective_requirements 和空间测量，不把 memory_context 软偏好升级为硬限制。
provider 证据不足不能编造；参考价格不是最终报价。
输出 JSON {"poi_id":"候选ID或空字符串", "reason":"选择或拒选的具体依据", "estimated_cost":非负总费用}。
不能满足时返回空 ID 和具体原因；不要把内部格式问题归咎于用户条件。'''


def select_candidate(llm, context, candidates, target, checkpoint, persist):
    context = {**context, 'candidates': candidates}
    attempts = checkpoint.setdefault('selection_attempts', [])
    for attempt in range(2):
        answer = llm('replacement_selection', INSTRUCTION, context)
        if isinstance(answer, dict):
            identity, reason = answer.get('poi_id'), answer.get('reason')
            selected = next((c for c in candidates if c['id'] == identity), None)
            cost = answer.get('estimated_cost', target.get('estimated_cost', 0))
            valid_cost = isinstance(cost, (int, float)) and not isinstance(cost, bool) and isfinite(cost) and cost >= 0
            refusal = identity == '' and isinstance(reason, str) and bool(reason.strip())
        else:
            identity, reason, selected, cost, valid_cost, refusal = None, '', None, None, False, False
        attempts.append({'poi_id': identity if isinstance(identity, str) else None,
                         'reason': reason[:1000] if isinstance(reason, str) else '',
                         'status': 'refused' if refusal else 'selected' if selected and valid_cost else 'invalid_response'})
        persist()
        if refusal:
            raise PlanningDecisionRequired('candidate_constraints_unresolved',
                '本轮候选尚未选出符合条件的地点，并不代表附近一定没有。原方案未改变。候选评估理由（模型判断）：' + reason[:500],
                choices=['保留要求，讨论其他搜索方向', '和小马讨论哪些条件可以调整'],
                diagnostics={'selection_attempts': attempts[-2:], 'candidate_count': len(candidates)})
        if selected and valid_cost and isinstance(reason, str) and reason.strip():
            return selected, reason[:1000], int(cost)
        context = {**context, 'format_correction': '上次输出不是有效选择。请返回候选内的 ID、非空 reason 和非负数字 estimated_cost；确实无法选择时返回空 ID 并解释原因。'}
    raise PlanningServiceError('invalid_candidate_selection', '模型返回的候选选择格式无效，已自动纠正一次。可重试，不需要修改你的要求。')
