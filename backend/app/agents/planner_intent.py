"""Intent-domain runtime for activity planning."""

from __future__ import annotations

import json
import re
from dataclasses import dataclass
from typing import Any, Callable, List, Optional, Protocol

from .planner_poi_rules import reconcile_hard_keywords_with_trip


_EXPERIENCE_RULES = (
    (
        "散步",
        (
            "散步",
            "慢走",
            "漫步",
            "遛弯",
            "走一走",
            "走走",
            "citywalk",
        ),
    ),
)


def _experience_requirement_for_keyword(value: str) -> str:
    """Map model activity words that describe behavior, not POI identity."""
    normalized = "".join(str(value or "").casefold().split())
    for canonical, aliases in _EXPERIENCE_RULES:
        normalized_aliases = {
            "".join(alias.casefold().split())
            for alias in aliases
        }
        normalized_aliases.update({
            "公园散步",
            "户外散步",
            "休闲散步",
            "水边散步",
            "慢走散步",
        })
        if normalized in normalized_aliases:
            return canonical
    return ""


class PlannerIntentHost(Protocol):
    """Planner capabilities used by the intent runtime."""

    intent_agent: Any


@dataclass(frozen=True, slots=True)
class PlannerIntentServices:
    """External and shared dependencies for intent resolution."""

    run_agent_observed: Callable[..., Any]
    safe_parse_json: Callable[[Any], Optional[dict]]
    append_unique: Callable[[List[str], List[str]], List[str]]
    canonical_hard_trip_items: Callable[[str], List[dict]]
    message_has_positive_trigger: Callable[[str, List[str]], bool]


class PlannerIntentRuntime:
    """Resolve intent without retaining request-scoped state."""

    __slots__ = ("_host", "_services")

    def __init__(
        self,
        host: PlannerIntentHost,
        *,
        services: PlannerIntentServices,
    ) -> None:
        self._host = host
        self._services = services

    def apply_message_hard_requirements(
        self,
        parsed_intent: dict,
        message: str,
    ) -> dict:
        """Protect explicit requirements from memory or model drift."""
        parsed_intent = dict(parsed_intent or {})
        text = message or ""
        preferred = [
            str(item)
            for item in parsed_intent.get("preferred_activities", [])
            if item
        ]
        dining = [
            str(item)
            for item in parsed_intent.get("dining_preferences", [])
            if item
        ]
        hard_activities = [
            str(item)
            for item in parsed_intent.get("hard_activity_keywords", [])
            if item
        ]
        hard_food = [
            str(item)
            for item in parsed_intent.get("hard_food_keywords", [])
            if item
        ]
        declared_hard_experiences = [
            str(item)
            for item in parsed_intent.get(
                "hard_experience_requirements",
                [],
            )
            if item
        ]
        hard_experiences: List[str] = []
        for keyword in declared_hard_experiences:
            experience = _experience_requirement_for_keyword(keyword)
            if not experience:
                hard_experiences = self._services.append_unique(
                    hard_experiences,
                    [keyword],
                )
                continue
            triggers = dict(_EXPERIENCE_RULES)[experience]
            if self._services.message_has_positive_trigger(
                text,
                list(triggers),
            ):
                hard_experiences = self._services.append_unique(
                    hard_experiences,
                    [experience],
                )

        # Experiences describe what happens at a place. They must not be
        # sent to Amap as if they were physical POI categories.
        poi_hard_activities: List[str] = []
        for keyword in hard_activities:
            experience = _experience_requirement_for_keyword(keyword)
            if experience:
                triggers = dict(_EXPERIENCE_RULES)[experience]
                if self._services.message_has_positive_trigger(
                    text,
                    list(triggers),
                ):
                    hard_experiences = self._services.append_unique(
                        hard_experiences,
                        [experience],
                    )
                continue
            poi_hard_activities.append(keyword)
        hard_activities = poi_hard_activities

        for experience, triggers in _EXPERIENCE_RULES:
            if self._services.message_has_positive_trigger(
                text,
                list(triggers),
            ):
                hard_experiences = self._services.append_unique(
                    hard_experiences,
                    [experience],
                )

        activity_rules = [
            (
                ["电影", "看电影", "影院", "影城", "IMAX", "imax"],
                ["电影院", "影城"],
                ["电影院"],
            ),
            (
                ["麻将", "打麻将", "棋牌"],
                ["棋牌室", "麻将馆"],
                ["棋牌室"],
            ),
            (
                ["拍照", "出片", "打卡"],
                ["拍照打卡", "网红打卡"],
                ["网红打卡地"],
            ),
            (
                ["展览", "看展", "展览馆", "美术馆", "艺术馆", "博物馆"],
                ["展览馆"],
                ["展览"],
            ),
            (["密室"], ["密室逃脱"], ["密室逃脱"]),
            (["剧本杀"], ["剧本杀"], ["剧本杀"]),
            (["KTV", "唱歌"], ["KTV"], ["KTV"]),
            (["桌游"], ["桌游吧"], ["桌游"]),
            (["台球"], ["台球厅"], ["台球"]),
            (
                ["电玩", "游戏厅", "电玩城"],
                ["电玩城", "游戏厅"],
                ["电玩"],
            ),
            (["保龄球"], ["保龄球馆"], ["保龄球"]),
            (
                ["按摩", "足疗", "洗脚"],
                ["足疗按摩"],
                ["按摩足疗"],
            ),
        ]
        food_rules = [
            (["烧烤", "烤肉"], ["烧烤"], ["烧烤"]),
            (["火锅"], ["火锅"], ["火锅"]),
            (["日料", "寿司"], ["日本料理", "日料"], ["日料"]),
            (["西餐", "牛排"], ["西餐厅", "西餐"], ["西餐"]),
            (["咖啡"], ["咖啡馆"], ["咖啡"]),
            (
                ["喝酒", "酒吧", "清吧", "小酒馆"],
                ["小酒馆", "清吧"],
                ["喝酒聊天"],
            ),
            (["夜宵", "宵夜"], ["夜宵"], ["夜宵"]),
            (["茶馆", "喝茶"], ["茶馆"], ["茶馆"]),
            (
                ["轻食", "减肥", "减脂", "低卡"],
                ["轻食", "健康餐"],
                ["健康低卡"],
            ),
        ]

        for triggers, keywords, preferences in activity_rules:
            if self._services.message_has_positive_trigger(text, triggers):
                hard_activities = self._services.append_unique(
                    hard_activities,
                    keywords,
                )
                preferred = self._services.append_unique(
                    preferred,
                    preferences,
                )
        for triggers, keywords, preferences in food_rules:
            if self._services.message_has_positive_trigger(text, triggers):
                hard_food = self._services.append_unique(
                    hard_food,
                    keywords,
                )
                dining = self._services.append_unique(
                    dining,
                    preferences,
                )

        hard_trip_items = self._services.canonical_hard_trip_items(text)
        hard_activities = reconcile_hard_keywords_with_trip(
            hard_activities,
            hard_trip_items,
            category="venue",
        )
        hard_food = reconcile_hard_keywords_with_trip(
            hard_food,
            hard_trip_items,
            category="restaurant",
        )
        if any(
            item.get("kind") == "venue" and item.get("keyword") == "公园"
            for item in hard_trip_items
        ):
            hard_activities = self._services.append_unique(
                hard_activities,
                ["公园"],
            )
            preferred = self._services.append_unique(preferred, ["公园"])

        parsed_intent["preferred_activities"] = preferred
        parsed_intent["dining_preferences"] = dining
        parsed_intent["hard_activity_keywords"] = hard_activities
        parsed_intent["hard_food_keywords"] = hard_food
        parsed_intent["hard_experience_requirements"] = hard_experiences
        parsed_intent["hard_trip_items"] = hard_trip_items
        return parsed_intent

    def rule_based_intent(
        self,
        message: str,
        group_type_hint: str,
        group_info_hint: dict,
    ) -> dict:
        """Build the existing fast-mode rule fallback."""
        text = message or ""
        is_family = any(
            word in text
            for word in [
                "孩子",
                "娃",
                "亲子",
                "老婆",
                "老公",
                "父母",
                "爸妈",
                "一家",
                "带爸",
                "带妈",
            ]
        )
        has_child = any(
            word in text for word in ["孩子", "娃", "亲子", "小孩"]
        )
        has_elderly = any(
            word in text
            for word in ["父母", "爸妈", "老人", "妈妈", "爸爸"]
        )
        group_type = group_type_hint or (
            "family" if is_family else "friends"
        )
        if any(
            word in text
            for word in ["女朋友", "男朋友", "约会", "情侣"]
        ):
            group_size = 2
        elif has_elderly and has_child:
            group_size = 4
        elif has_child:
            group_size = 3
        elif any(word in text for word in ["一个人", "自己", "独自"]):
            group_size = 1
        else:
            match = re.search(r"(\d+)\s*个?人", text)
            group_size = (
                int(match.group(1))
                if match
                else (3 if group_type == "family" else 4)
            )

        dietary: List[str] = []
        if any(
            word in text
            for word in ["减肥", "减脂", "低卡", "清淡", "健康"]
        ):
            dietary.extend(["健康低卡", "清淡少油"])
        if "素食" in text:
            dietary.append("素食")

        preferred: List[str] = []
        if any(
            word in text
            for word in ["电影", "看电影", "影院", "影城", "IMAX", "imax"]
        ):
            preferred.append("电影院")
        if any(word in text for word in ["散步", "散心", "放松", "公园"]):
            preferred.append("公园")
        if any(word in text for word in ["拍照", "出片", "网红"]):
            preferred.append("网红打卡")
        if any(word in text for word in ["夜景", "晚上"]):
            preferred.append("夜景")
        if any(word in text for word in ["展", "展览"]):
            preferred.append("展览")
        if has_child:
            preferred.append("亲子乐园")

        return {
            "group_type": group_type,
            "group_size": group_size,
            "group_details": group_info_hint
            or {
                "has_children": has_child,
                "children_ages": [],
                "has_elderly": has_elderly,
                "dietary_restrictions": dietary,
                "gender_split": "",
            },
            "preferred_activities": list(dict.fromkeys(preferred))
            or ["公园", "商圈"],
            "dining_preferences": dietary
            or (["亲子友好"] if has_child else []),
            "constraints": (
                ["别太远"]
                if any(
                    word in text
                    for word in ["附近", "别太远", "近一点", "周围"]
                )
                else []
            ),
            "mood": "轻松休闲",
            "special_requests": [],
        }

    def fast_intent_with_llm(
        self,
        message: str,
        group_type_hint: str,
        group_info_hint: dict,
    ) -> dict:
        """Resolve fast intent with the existing rule-first fallback."""
        fallback = self.rule_based_intent(
            message,
            group_type_hint,
            group_info_hint,
        )
        prompt = f"""
你是本地生活快排的意图抽取器。请只根据用户这一次输入抽取硬需求，不要根据历史偏好脑补。

用户输入：{message}
表单群体类型：{group_type_hint}
表单群体信息：{json.dumps(group_info_hint or {}, ensure_ascii=False)}

请输出 JSON：
{{
  "group_type": "family/friends",
  "group_size": 2,
  "preferred_activities": ["电影院"],
  "dining_preferences": ["烧烤"],
  "hard_activity_keywords": ["电影院", "影城"],
  "hard_food_keywords": ["烧烤"],
  "hard_experience_requirements": ["散步"],
  "constraints": ["别太远"],
  "mood": "轻松约会",
  "special_requests": []
}}

要求：
- 2026-06-06：用户原话里明确出现的活动/餐饮/娱乐项目都属于硬需求，必须写入 hard_activity_keywords 或 hard_food_keywords。
- 例如“看电影/电影/影院”必须包含“电影院”或“影城”；“打麻将/麻将/棋牌”必须包含“棋牌室”或“麻将馆”；“唱歌/KTV/桌游/台球/电玩城/密室/剧本杀”也要保留。
- 例如“烧烤/火锅/咖啡/日料/西餐/小酒馆/喝酒/夜宵”必须包含对应餐饮词。
- “散步/慢走/漫步/遛弯/citywalk”属于体验硬需求，写入 hard_experience_requirements，不要写入 hard_activity_keywords。
- 如果用户只是说“拍拍照/出片”，不要写电影院；如果用户只是说“喝酒”，不要自动写麻将。
- 不要把历史记忆、常见约会偏好写成硬需求；硬需求只能来自用户本次原话。
"""
        try:
            response = self._services.run_agent_observed(
                self._host.intent_agent,
                prompt,
                component="planner.llm.fast_intent",
                purpose="fast_intent_parse",
            )
            parsed = self._services.safe_parse_json(response) or {}
            if not isinstance(parsed, dict):
                return fallback
            merged = {**fallback, **parsed}
            merged["preferred_activities"] = list(
                dict.fromkeys(
                    [
                        str(item)
                        for item in parsed.get(
                            "preferred_activities",
                            [],
                        )
                        if item
                    ]
                    or fallback.get("preferred_activities", [])
                )
            )
            merged["dining_preferences"] = list(
                dict.fromkeys(
                    [
                        str(item)
                        for item in parsed.get(
                            "dining_preferences",
                            [],
                        )
                        if item
                    ]
                    or fallback.get("dining_preferences", [])
                )
            )
            merged["hard_activity_keywords"] = list(
                dict.fromkeys(
                    [
                        str(item)
                        for item in fallback.get(
                            "hard_activity_keywords",
                            [],
                        )
                        if item
                    ]
                    + [
                        str(item)
                        for item in parsed.get(
                            "hard_activity_keywords",
                            [],
                        )
                        if item
                    ]
                )
            )
            merged["hard_food_keywords"] = list(
                dict.fromkeys(
                    [
                        str(item)
                        for item in fallback.get(
                            "hard_food_keywords",
                            [],
                        )
                        if item
                    ]
                    + [
                        str(item)
                        for item in parsed.get(
                            "hard_food_keywords",
                            [],
                        )
                        if item
                    ]
                )
            )
            merged["hard_experience_requirements"] = list(
                dict.fromkeys(
                    [
                        str(item)
                        for item in fallback.get(
                            "hard_experience_requirements",
                            [],
                        )
                        if item
                    ]
                    + [
                        str(item)
                        for item in parsed.get(
                            "hard_experience_requirements",
                            [],
                        )
                        if item
                    ]
                )
            )
            merged["fast_intent_source"] = "llm"
            return merged
        except Exception as exc:
            print(
                "  [WARN] 极速模式轻量意图 LLM 失败，"
                f"回退规则意图: {exc}"
            )
            fallback["fast_intent_source"] = "rules"
            return fallback

    @staticmethod
    def default_intent(
        group_type_hint: str,
        group_info_hint: dict,
    ) -> dict:
        """Return the existing fallback intent when parsing fails."""
        group_type = group_type_hint if group_type_hint else "family"
        return {
            "group_type": group_type,
            "group_size": 3 if group_type == "family" else 4,
            "group_details": group_info_hint
            if group_info_hint
            else {
                "has_children": group_type == "family",
                "children_ages": [5] if group_type == "family" else [],
                "has_elderly": False,
                "dietary_restrictions": [],
                "gender_split": (
                    "" if group_type == "family" else "2男2女"
                ),
            },
            "preferred_activities": (
                ["公园", "亲子乐园"]
                if group_type == "family"
                else ["展览", "citywalk"]
            ),
            "dining_preferences": (
                ["适合孩子"] if group_type == "family" else []
            ),
            "hard_experience_requirements": [],
            "constraints": ["别离家太远"],
            "mood": "轻松休闲",
            "special_requests": [],
        }
