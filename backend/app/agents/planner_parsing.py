"""Stateless input, JSON, and time parsing helpers for the Planner."""

from __future__ import annotations

import json
import re
from typing import Optional


def sanitize_user_input(text: str, max_length: int = 500) -> str:
    """清洗用户输入，防止 prompt 注入"""
    if not text:
        return ""
    text = text[:max_length]
    injection_patterns = [
        r"(?i)ignore\s+(all\s+)?previous\s+instructions?",
        r"(?i)forget\s+(all\s+)?previous\s+instructions?",
        r"(?i)disregard\s+(all\s+)?previous",
        r"(?i)you\s+are\s+now\s+a",
        r"(?i)new\s+system\s+prompt",
        r"(?i)system\s*:\s*",
        r"(?i)assistant\s*:\s*",
        r"(?i)\[TOOL_CALL",
        r"(?i)```json",
        r"(?i)```\w*\n",
    ]
    for pattern in injection_patterns:
        text = re.sub(pattern, "[已过滤]", text)
    text = re.sub(r"[\x00-\x08\x0b\x0c\x0e-\x1f\x7f]", "", text)
    return text.strip()


def _repair_truncated_json(json_str: str) -> str:
    """尝试修复被截断的 JSON 字符串"""
    if not json_str:
        return json_str
    try:
        json.loads(json_str)
        return json_str
    except json.JSONDecodeError:
        pass

    print("  [FIX] 尝试修复截断的JSON...")
    s = json_str.rstrip()

    in_string = False
    escape_next = False
    for ch in s:
        if escape_next:
            escape_next = False
            continue
        if ch == "\\" and in_string:
            escape_next = True
            continue
        if ch == '"':
            in_string = not in_string

    if in_string:
        for index in range(len(s) - 1, -1, -1):
            if s[index] == '"':
                truncated = (
                    s[:index].rstrip().rstrip(":").rstrip().rstrip(",").rstrip()
                )
                s = truncated
                break

    s = s.rstrip()
    while s and s[-1] == ",":
        s = s[:-1].rstrip()

    if s and s[-1] == ":":
        index = s.rfind('"', 0, len(s) - 1)
        if index > 0:
            previous_index = s.rfind('"', 0, index)
            if previous_index >= 0:
                s = s[:previous_index].rstrip().rstrip(",").rstrip()

    stack: list[str] = []
    in_string = False
    escape_next = False
    for ch in s:
        if escape_next:
            escape_next = False
            continue
        if ch == "\\" and in_string:
            escape_next = True
            continue
        if ch == '"':
            in_string = not in_string
            continue
        if in_string:
            continue
        if ch in ("{", "["):
            stack.append(ch)
        elif ch == "}":
            if stack and stack[-1] == "{":
                stack.pop()
        elif ch == "]":
            if stack and stack[-1] == "[":
                stack.pop()

    closing = ""
    for bracket in reversed(stack):
        closing += "}" if bracket == "{" else "]"

    repaired = s + closing
    try:
        json.loads(repaired)
        print("  [OK] JSON修复成功!")
        return repaired
    except json.JSONDecodeError:
        pass

    return _aggressive_repair(json_str)


def _aggressive_repair(json_str: str) -> str:
    """逐步从末尾删除字符直到能解析"""
    print("  [FIX] 尝试激进修复...")
    s = json_str.rstrip()

    for end_pos in range(len(s), max(len(s) // 2, 100), -1):
        candidate = s[:end_pos].rstrip().rstrip(",").rstrip()

        stack: list[str] = []
        in_string = False
        escape_next = False
        valid = True
        for ch in candidate:
            if escape_next:
                escape_next = False
                continue
            if ch == "\\" and in_string:
                escape_next = True
                continue
            if ch == '"':
                in_string = not in_string
                continue
            if in_string:
                continue
            if ch in ("{", "["):
                stack.append(ch)
            elif ch == "}":
                if stack and stack[-1] == "{":
                    stack.pop()
                else:
                    valid = False
                    break
            elif ch == "]":
                if stack and stack[-1] == "[":
                    stack.pop()
                else:
                    valid = False
                    break

        if not valid or in_string:
            continue

        closing = ""
        for bracket in reversed(stack):
            closing += "}" if bracket == "{" else "]"

        try:
            result = candidate + closing
            json.loads(result)
            print(
                f"  [OK] 激进修复成功! "
                f"(截断了 {len(s) - end_pos} 字符)"
            )
            return result
        except json.JSONDecodeError:
            continue

    print("  [ERR] 激进修复也失败了")
    return json_str


def _extract_json(text: str) -> Optional[str]:
    """从 LLM 回复中提取 JSON 字符串"""
    cleaned = _strip_reasoning_blocks(text)
    fenced_blocks = re.findall(
        r"```(?:json)?\s*(.*?)(?:```|$)",
        cleaned,
        flags=re.IGNORECASE | re.DOTALL,
    )
    candidates = [*fenced_blocks, cleaned]

    for candidate in candidates:
        first_key = re.search(
            r'(?m)^\s*"(?:\\.|[^"\\])+"\s*:',
            candidate,
        )
        first_brace = candidate.find("{")
        if first_key and (
            first_brace == -1 or first_key.start() < first_brace
        ):
            # The root brace is missing, but nested objects may still exist.
            return "{" + candidate[first_key.start():].strip()

    for candidate in candidates:
        balanced = _find_balanced_json_object(candidate)
        if balanced:
            return balanced

    for candidate in candidates:
        if "{" in candidate:
            return candidate[candidate.find("{"):].strip()
    return None


def _strip_reasoning_blocks(text: str) -> str:
    """Remove model reasoning wrappers before locating the JSON payload."""
    cleaned = re.sub(
        r"<(?:think|analysis)\b[^>]*>.*?</(?:think|analysis)>",
        "",
        str(text or ""),
        flags=re.IGNORECASE | re.DOTALL,
    )
    # Also tolerate gateways that retain the closing tag but drop its opener.
    cleaned = re.sub(
        r"^.*?</(?:think|analysis)>",
        "",
        cleaned,
        count=1,
        flags=re.IGNORECASE | re.DOTALL,
    )
    return cleaned.strip()


def _find_balanced_json_object(text: str) -> Optional[str]:
    """Return the first complete JSON object, ignoring braces in strings."""
    for start, char in enumerate(text):
        if char != "{":
            continue
        depth = 0
        in_string = False
        escape_next = False
        for index in range(start, len(text)):
            current = text[index]
            if escape_next:
                escape_next = False
                continue
            if current == "\\" and in_string:
                escape_next = True
                continue
            if current == '"':
                in_string = not in_string
                continue
            if in_string:
                continue
            if current == "{":
                depth += 1
            elif current == "}":
                depth -= 1
                if depth == 0:
                    return text[start:index + 1]
                if depth < 0:
                    break
    return None


def _safe_parse_json(text: str) -> Optional[dict]:
    """安全地从 LLM 响应中解析出 JSON dict"""
    raw = _extract_json(text)
    if not raw:
        return None
    try:
        return json.loads(raw)
    except json.JSONDecodeError:
        repaired = _repair_truncated_json(raw)
        try:
            return json.loads(repaired)
        except json.JSONDecodeError:
            return None


def _normalize_cn_number(text: str) -> str:
    """2026-06-04: 将常见中文数字转成阿拉伯数字，服务一句话时间解析。"""
    mapping = {
        "零": "0",
        "一": "1",
        "二": "2",
        "两": "2",
        "三": "3",
        "四": "4",
        "五": "5",
        "六": "6",
        "七": "7",
        "八": "8",
        "九": "9",
        "十": "10",
    }
    for key, value in mapping.items():
        text = text.replace(key, value)
    return text


def _infer_hour(hour: int, meridiem: str = "") -> int:
    """根据上午/下午/晚上等上下文推断 24 小时制。"""
    if meridiem in ("凌晨", "早上", "上午"):
        return hour if hour < 12 else hour
    if meridiem in ("中午",):
        return 12 if hour in (0, 12) else (hour + 12 if hour < 11 else hour)
    if meridiem in ("下午", "傍晚", "晚上", "今晚"):
        return hour + 12 if 1 <= hour <= 11 else hour
    return hour


def parse_time_intent_from_message(
    message: str,
    fallback_start: str,
    fallback_duration: int,
) -> dict:
    """2026-06-04: 附近快排从一句话中抽取时间，避免用户说 1 点但仍走默认 14:00。"""
    text = _normalize_cn_number(message or "")
    periods = ["上午", "下午", "晚上", "今晚", "中午", "早上", "凌晨", "傍晚"]
    period_re = "|".join(re.escape(item) for item in periods)
    result = {
        "start_time": fallback_start,
        "duration_hours": fallback_duration,
        "source": "default",
        "matched_text": "",
    }

    range_pattern = re.compile(
        rf"({period_re})?\s*(\d{{1,2}})(?:[:：点](\d{{1,2}})?)?"
        r"\s*(?:到|至|-|~|—)\s*"
        rf"({period_re})?\s*(\d{{1,2}})(?:[:：点](\d{{1,2}})?)?"
    )
    match = range_pattern.search(text)
    if match:
        (
            start_meridiem,
            start_hour,
            start_minute,
            end_meridiem,
            end_hour,
            end_minute,
        ) = match.groups()
        meridiem = start_meridiem or end_meridiem or ""
        start_h = _infer_hour(int(start_hour), start_meridiem or meridiem)
        end_h = _infer_hour(int(end_hour), end_meridiem or meridiem)
        start_m = int(start_minute or 0)
        end_m = int(end_minute or 0)
        if (
            end_h <= start_h
            and not end_meridiem
            and start_meridiem in ("下午", "晚上", "今晚", "傍晚")
        ):
            end_h += 12
        duration_minutes = max(
            60,
            (end_h * 60 + end_m) - (start_h * 60 + start_m),
        )
        result.update(
            {
                "start_time": f"{start_h:02d}:{start_m:02d}",
                "duration_hours": max(1, round(duration_minutes / 60)),
                "source": "message_range",
                "matched_text": match.group(0),
            }
        )
        return result

    point_pattern = re.compile(
        rf"({period_re})\s*(\d{{1,2}})(?:[:：点](\d{{1,2}})?)?"
    )
    match = point_pattern.search(text)
    if match:
        meridiem, hour, minute = match.groups()
        start_h = _infer_hour(int(hour), meridiem)
        start_m = int(minute or 0)
        result.update(
            {
                "start_time": f"{start_h:02d}:{start_m:02d}",
                "source": "message_point",
                "matched_text": match.group(0),
            }
        )

    duration_patterns = [
        (r"(\d{1,2})\s*(?:个)?小时", 1),
        (r"(\d{1,2})\s*[-~到至]\s*(\d{1,2})\s*(?:个)?小时", 2),
    ]
    for pattern, group_count in duration_patterns:
        duration_match = re.search(pattern, text)
        if duration_match:
            if group_count == 2:
                result["duration_hours"] = round(
                    (
                        int(duration_match.group(1))
                        + int(duration_match.group(2))
                    )
                    / 2
                )
            else:
                result["duration_hours"] = int(duration_match.group(1))
            if result["source"] == "default":
                result["source"] = "message_duration"
            result["matched_text"] = (
                result["matched_text"] or duration_match.group(0)
            )
            break

    if result["source"] == "default":
        if any(word in text for word in ["上午", "早上"]):
            result.update(
                {
                    "start_time": "09:00",
                    "source": "message_period",
                    "matched_text": "上午/早上",
                }
            )
        elif "中午" in text:
            result.update(
                {
                    "start_time": "12:00",
                    "source": "message_period",
                    "matched_text": "中午",
                }
            )
        elif any(word in text for word in ["晚上", "今晚", "傍晚"]):
            result.update(
                {
                    "start_time": "18:30",
                    "source": "message_period",
                    "matched_text": "晚上/傍晚",
                }
            )
        elif "下午" in text:
            result.update(
                {
                    "start_time": "14:00",
                    "source": "message_period",
                    "matched_text": "下午",
                }
            )

    if (
        any(word in text for word in ["几个小时", "玩会", "转转", "逛逛"])
        and result["source"] != "message_range"
    ):
        result["duration_hours"] = fallback_duration or 4

    return result
