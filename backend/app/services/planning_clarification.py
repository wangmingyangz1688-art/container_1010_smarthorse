"""Turn invalid assistant proposals into actionable, durable questions."""
from pydantic import ValidationError


QUESTIONS = {
    "group_size": ("总人数", "这次一共几个人？请告诉我明确人数，例如“4人”。", []),
    "group_info": ("同行信息", "请补充同行人数，以及是否有孩子、老人或饮食禁忌；已确定的信息不用重说。", []),
    "start_time": ("开始时间", "希望几点开始？请告诉我具体时间，例如“下午2点”。", []),
    "duration_hours": ("活动时长", "这次安排几小时？目前支持1到12小时；超过这个范围需要拆分安排。", ["安排4小时", "安排6小时"]),
    "budget_limit": ("总预算", "这次总预算是多少元？也可以明确告诉我不设上限。", ["不设预算上限"]),
    "date": ("出行日期", "希望哪一天出发？请给出具体日期。", []),
    "target_item_id": ("修改站点", "你想更换哪一站？可以说地点名称，或在站点选择框中选中它。", []),
    "requirements": ("需求范围", "请明确这项要求的内容，以及是只用于这一站还是整套方案；不确定的部分我不会擅自修改。", []),
}


def validation_issues(exc):
    if isinstance(exc, ValidationError):
        issues = []
        for error in exc.errors(include_input=False, include_url=False):
            path = [str(v) for v in error["loc"]]
            field = next((v for v in path if v in QUESTIONS), path[-1] if path else "request")
            issues.append({"field": field, "path": ".".join(path), "code": error["type"]})
        return issues
    text = str(exc)
    field = "requirements" if "需求" in text else "request"
    if "人数" in text:
        field = "group_size"
    elif "站" in text or "活动或餐厅" in text:
        field = "target_item_id"
    elif "预算" in text:
        field = "budget_limit"
    elif "时间" in text:
        field = "start_time"
    return [{"field": field, "path": field, "code": "invalid_proposal"}]


def clarification_reply(issues):
    field = issues[0]["field"] if issues else "request"
    _, question, choices = QUESTIONS.get(field, (
        "修改内容", "这次想修改哪一部分，具体改成什么？你可以分开说，我会保留其他已确认需求。", []))
    return "当前方案没有改变，已确认需求也保持不变。" + question, choices
