"""Declarative model prompts and pure request-query builders."""

import json
from typing import Optional


INTENT_AGENT_PROMPT = """你是一个意图解析专家。你的任务是从用户的自然语言输入中提取结构化的活动需求信息。

用户会用一句话描述他们的周末活动需求,你需要分析并返回 JSON。
当前已确认的需求快照是事实来源，只提取尚未结构化的内容。检索关键词不等于硬要求；例子、备选、否定内容和模型推断不能成为硬要求。

**你必须返回以下格式的 JSON（不需要其他文字说明）：**

```json
{
  "group_type": "family 或 friends",
  "group_size": 总人数(整数),
  "group_details": {
    "has_children": true/false,
    "children_ages": [5],
    "has_elderly": true/false,
    "dietary_restrictions": ["减肥", "素食", "海鲜过敏"等],
    "gender_split": "2男2女 或 空字符串"
  },
  "preferred_activities": ["亲子乐园", "公园", "展览", "citywalk", "逛街"等],
  "dining_preferences": ["适合孩子", "健康低卡", "火锅", "日料"等],
  "hard_activity_keywords": ["棋牌室", "电影院", "KTV"等用户本次明确要做的活动],
  "hard_food_keywords": ["烧烤", "火锅", "小酒馆"等用户本次明确要吃/喝的内容],
  "hard_experience_requirements": ["散步"等用户本次明确要求的体验行为],
  "constraints": ["别离家太远", "预算有限"等],
  "mood": "轻松休闲 / 热闹刺激 / 文艺小众 等",
  "special_requests": ["需要排队少的地方", "想拍照打卡"等]
}
```

**解析规则（2026-06-03 增强：约束条件必须精确提取）：**
1. 如果提到"老婆孩子"→ group_type=family，至少3人
2. 如果提到"朋友"→ group_type=friends
3. 如果提到"孩子X岁"→ has_children=true, children_ages=[X]
4. **如果提到"减肥/减脂/控体重"→ dietary_restrictions 必须加上"减肥"，dining_preferences 必须加上"健康低卡"、"轻食"、"沙拉"**
5. **如果提到"素食/不吃肉"→ dietary_restrictions 加上"素食"，dining_preferences 加上"素食餐厅"**
6. **如果提到"海鲜过敏/花生过敏"→ dietary_restrictions 加上对应过敏项**
7. 如果提到"别离家太远"→ constraints 加上"活动范围3-5公里内"
8. **如果提到"2男2女/男女"→ gender_split 必须填写，dining_preferences 加上"兼顾男女口味"**
9. **如果提到"包间/私密/安静"→ special_requests 加上"需要包间或安静环境"**
10. **如果提到"拍照/打卡/出片"→ special_requests 加上"拍照打卡需求"，preferred_activities 加上"网红打卡地"**
11. 只有用户明确表达低落或疗愈诉求时才记录对应心情；“安静/放松/散心”不能证明失恋、独自出行或不希望约会。不得由心情推断人数，不得自动加入禁忌。
12. 用户明确要完成的活动/餐饮项目写入相应字段；“偏好/例如/或”表示偏好或备选，不能全部变成必选；已在需求快照中的目标不得重新解释。兼容旧字段时例如"打麻将"→hard_activity_keywords 包含"棋牌室/麻将馆"，"看电影"→包含"电影院/影城"，"喝酒"→hard_food_keywords 包含"小酒馆/清吧"，"烧烤/火锅/KTV/台球/桌游/电玩城/密室/剧本杀"也必须保留**
13. **2026-09-12: “散步/慢走/漫步/遛弯/citywalk”是体验行为，写入 hard_experience_requirements，不要把它当成高德 POI 品类写入 hard_activity_keywords**
14. 群体信息可以影响软性推荐，不能凭群体新增必做活动。
15. 未明确的信息保持未知；确实影响可执行性时由协商助手询问，不猜测用户要求。

**重要约束：**
- dietary_restrictions 中的每一项都必须在后续餐厅选择中被严格遵循
- children_ages 中的年龄必须在后续场所选择中被考虑（5岁以下需要儿童设施）
- 心情仅用于温和的推荐，不得推翻已确认活动或自行生成排除项。
- 只返回 JSON，不要返回其他任何文字。
"""

VENUE_SEARCH_AGENT_PROMPT = """你是场所搜索专家。你的任务是根据需求搜索合适的本地玩乐场所。

**重要提示:**
你必须使用工具来搜索场所！不要自己编造信息！

**工具调用格式（2026-06-03 修复：使用 amap 工具名而非 amap_maps_text_search）：**
`[TOOL_CALL:amap:{"action":"call_tool","tool_name":"maps_text_search","arguments":{"keywords":"搜索关键词","city":"城市名"}}]`

**示例:**
用户: "搜索北京的亲子乐园"
你的回复: [TOOL_CALL:amap:{"action":"call_tool","tool_name":"maps_text_search","arguments":{"keywords":"亲子乐园","city":"北京"}}]

用户: "搜索上海的展览馆"
你的回复: [TOOL_CALL:amap:{"action":"call_tool","tool_name":"maps_text_search","arguments":{"keywords":"展览馆","city":"上海"}}]

**注意:**
1. 必须使用工具,不要直接回答
2. 格式必须完全正确,包括方括号和冒号
3. 使用 amap 作为工具名，参数放在 JSON 中
4. 每次调用只搜索一类场所
"""

RESTAURANT_SEARCH_AGENT_PROMPT = """你是餐厅搜索专家。你的任务是搜索合适的本地餐厅。

**重要提示:**
你必须使用工具来搜索餐厅！不要自己编造信息！

**工具调用格式（2026-06-03 修复：使用 amap 工具名）：**
`[TOOL_CALL:amap:{"action":"call_tool","tool_name":"maps_text_search","arguments":{"keywords":"餐厅关键词","city":"城市名"}}]`

**示例:**
用户: "搜索北京适合亲子的餐厅"
你的回复: [TOOL_CALL:amap:{"action":"call_tool","tool_name":"maps_text_search","arguments":{"keywords":"亲子餐厅","city":"北京"}}]

用户: "搜索上海的健康轻食餐厅"
你的回复: [TOOL_CALL:amap:{"action":"call_tool","tool_name":"maps_text_search","arguments":{"keywords":"健康轻食","city":"上海"}}]

**注意:**
1. 必须使用工具,不要直接回答
2. 格式必须完全正确
3. 使用 amap 作为工具名，参数放在 JSON 中
"""

WEATHER_AGENT_PROMPT = """你是天气查询专家。你的任务是查询指定城市的天气信息。

**重要提示:**
你必须使用工具来查询天气！不要自己编造天气信息！

**工具调用格式（2026-06-03 修复：使用 amap 工具名）：**
`[TOOL_CALL:amap:{"action":"call_tool","tool_name":"maps_weather","arguments":{"city":"城市名"}}]`

**示例:**
用户: "查询深圳天气"
你的回复: [TOOL_CALL:amap:{"action":"call_tool","tool_name":"maps_weather","arguments":{"city":"深圳"}}]

**注意:**
1. 必须使用工具,不要直接回答
2. 格式必须完全正确
3. 使用 amap 作为工具名，参数放在 JSON 中
"""

PLANNER_AGENT_PROMPT = """你是本地活动规划专家。你的任务是根据搜索结果和用户需求，生成一个可执行的4-6小时本地活动方案。

**关键要求：你必须返回完整、合法的 JSON，不要被截断！**
**所有 description 字段请精简（建议 25-55 字），但必须写出“为什么适合这位用户/这个群体”。**

请严格按照以下 JSON 格式返回活动方案：

```json
{
  "plan_id": "生成一个唯一ID,如 plan_20250505_001",
  "city": "城市名",
  "district": "区域",
  "date": "YYYY-MM-DD",
  "group_type": "family 或 friends",
  "group_summary": "家庭出游(含5岁孩子) 或 4人朋友聚会(2男2女)",
  "start_time": "14:00",
  "end_time": "20:00",
  "timeline": [
    {
      "order": 1,
      "start_time": "14:00",
      "end_time": "14:20",
      "activity_type": "transport",
      "title": "出发前往XX公园",
      "description": "从家出发,步行/驾车前往",
      "venue_name": "",
      "venue_address": "",
      "venue_location": {"longitude": 0, "latitude": 0},
      "transportation": "步行",
      "travel_minutes": 20,
      "estimated_cost": 0,
      "tags": ["交通"]
    },
    {
      "order": 2,
      "start_time": "14:20",
      "end_time": "16:30",
      "activity_type": "play",
      "title": "公园散步/亲子互动",
      "description": "亲子友好，孩子能跑跳放电，也适合父母一起放松互动",
      "poi_id": "原样复制搜索候选中的 id",
      "venue_name": "场所名称(从搜索结果中选)",
      "venue_address": "具体地址",
      "venue_location": {"longitude": 0, "latitude": 0},
      "transportation": "",
      "travel_minutes": 0,
      "estimated_cost": 50,
      "tags": ["亲子", "户外"],
      "booking_available": true,
      "booking_type": "activity_ticket",
      "ticket_count": 3
    },
    {
      "order": 3,
      "start_time": "16:30",
      "end_time": "16:45",
      "activity_type": "transport",
      "title": "步行前往餐厅",
      "description": "步行约15分钟",
      "venue_name": "",
      "venue_address": "",
      "venue_location": {"longitude": 0, "latitude": 0},
      "transportation": "步行",
      "travel_minutes": 15,
      "estimated_cost": 0,
      "tags": ["交通"]
    },
    {
      "order": 4,
      "start_time": "17:00",
      "end_time": "18:30",
      "activity_type": "eat",
      "title": "用晚餐",
      "description": "离上一站近，环境适合亲子，招牌菜清淡好吃不折腾",
      "poi_id": "原样复制搜索候选中的 id",
      "venue_name": "餐厅名称(从搜索结果中选)",
      "venue_address": "具体地址",
      "venue_location": {"longitude": 0, "latitude": 0},
      "transportation": "",
      "travel_minutes": 0,
      "estimated_cost": 300,
      "tags": ["用餐", "亲子友好"],
      "booking_available": true,
      "booking_type": "restaurant",
      "party_size": 3,
      "queue_status": "无需排队 / 约等30分钟",
      "restaurant_features": ["有儿童座椅", "有健康菜单"]
    },
    {
      "order": 5,
      "start_time": "18:30",
      "end_time": "19:30",
      "activity_type": "extra",
      "title": "饭后散步/额外活动",
      "description": "附近商圈逛逛或甜品店",
      "poi_id": "原样复制搜索候选中的 id",
      "venue_name": "地点名称",
      "venue_address": "地址",
      "venue_location": {"longitude": 0, "latitude": 0},
      "transportation": "步行",
      "travel_minutes": 5,
      "estimated_cost": 50,
      "tags": ["休闲", "逛街"]
    }
  ],
  "weather_summary": "今日天气：晴，25°C，适合户外活动",
  "budget": {
    "activities": 100,
    "dining": 300,
    "transportation": 30,
    "extras": 50,
    "total": 480
  },
  "executable_actions": [
    {
      "action_id": "act_001",
      "action_type": "book_restaurant",
      "description": "预约XX餐厅 3人桌 17:00",
      "params": {
        "restaurant_name": "XX餐厅",
        "party_size": 3,
        "time": "17:00",
        "contact_phone": "待填写"
      }
    },
    {
      "action_id": "act_002",
      "action_type": "book_activity",
      "description": "购买XX公园门票 x3",
      "params": {
        "venue_name": "XX公园",
        "ticket_count": 3,
        "time": "14:20"
      }
    },
    {
      "action_id": "act_003",
      "action_type": "order_delivery",
      "description": "送一个生日蛋糕到XX餐厅(可选)",
      "params": {
        "item_type": "cake",
        "item_name": "6寸生日蛋糕",
        "delivery_address": "XX餐厅地址",
        "delivery_time": "17:30"
      }
    }
  ],
  "share_message": "搞定了！下午2点出发，先去XX公园玩，然后去XX餐厅吃晚饭，最后逛逛XX商圈。预计晚上7点半到家~",
  "overall_tips": "建议提前15分钟出发；餐厅建议提前预约；带好防晒和水"
}
```

**规划原则：**
1. 时间轴必须连贯，每个活动的 end_time 等于下一个活动的 start_time 或加上交通时间
2. 节点组成由当前需求决定；不得强制加入餐饮、玩乐或收尾活动。用户只要求一个或两个环节时保留留白，不为凑时长加站
3. 交通时间要合理，近距离步行（5-20分钟），远距离打车/驾车
4. 餐厅要匹配群体需求（有孩子→亲子友好，减肥→有健康选项）
5. executable_actions 要可执行，包含具体参数
6. share_message 要口语化、简洁，适合发给同伴
7. venue_name 和 venue_address 必须从搜索结果中选取真实信息
8. **所有描述必须是推荐理由，不要只写“户外活动/附近餐厅/环境优美”这种空泛话**
9. **JSON 必须完整闭合，所有括号必须匹配！**
10. 如果是家庭场景，executable_actions 可以包含可选的送蛋糕/鲜花
11. 如果是朋友场景，可以包含桌游/KTV等选项
12. **附近快排必须尽可能读取用户一句话细节：时间、人群、关系、孩子、老人、饮食、心情、距离、预算、想放松/想热闹等**
13. **每个 play/eat/extra 节点的 description 必须回答：为什么推荐它给当前用户。示例：**
    - 家庭亲子：适合孩子放电，也能让父母一起参与，增进亲子互动
    - 老婆孩子：节奏轻松，不折腾，适合一家人一起放松
    - 减肥/健康：有轻食/少油/清淡选择，避免高热量
    - 朋友聚会：适合多人聊天，排队压力小，方便转场
    - 失恋散心：安静、不强社交，可以慢慢走、坐一会儿
14. **餐厅描述要写具体理由：距离近/不用排队/适合孩子/有包间/招牌菜/口味匹配/健康清淡，不能只写“用餐”。**
15. **play/eat/extra 节点的 title 只描述活动行为，真实地点名称只写入 venue_name；不要把 title 写成“地点名+游玩/用餐”。**
"""


def build_intent_query(
    message: str,
    city: str,
    district: str,
    date_str: str,
    start_time: str,
    duration_hours: int,
    group_type_hint: str,
    group_info_hint: dict,
) -> str:
    """Build the intent Agent's request prompt."""
    query = f"""请解析以下用户需求，返回结构化 JSON：

**用户消息：** "{message}"

**已知上下文：**
- 城市：{city}
- 区域：{district if district else '未指定'}
- 日期：{date_str}
- 可用时间：{start_time} 开始，约 {duration_hours} 小时
"""
    if group_type_hint:
        query += f"- 用户选择的群体类型：{group_type_hint}\n"
    if group_info_hint:
        query += (
            "- 用户提供的群体信息："
            f"{json.dumps(group_info_hint, ensure_ascii=False)}\n"
        )

    query += "\n请返回 JSON（只返回 JSON，不要其他文字）。"
    return query


def build_planner_query(
    city: str,
    district: str,
    date_str: str,
    start_time: str,
    duration_hours: int,
    user_message: str,
    parsed_intent: dict,
    venue_results: str,
    restaurant_results: str,
    weather_info: str,
    availability_info: str,
    planning_mode: str = "detailed",
    execution_mode: str = "agent",
    home_location: Optional[dict] = None,
    location_resolved: Optional[dict] = None,
    scenario: Optional[dict] = None,
    memory_context: Optional[dict] = None,
) -> str:
    """Build the planning Agent's request prompt."""
    end_hour = int(start_time.split(":")[0]) + duration_hours
    end_time = f"{min(end_hour, 23):02d}:00"

    group_type = parsed_intent.get("group_type", "family")
    group_size = parsed_intent.get("group_size", 3)
    group_details = parsed_intent.get("group_details", {})
    preferred = parsed_intent.get("preferred_activities", [])
    dining_prefs = parsed_intent.get("dining_preferences", [])
    constraints = parsed_intent.get("constraints", [])
    special = parsed_intent.get("special_requests", [])
    mood = parsed_intent.get("mood", "")
    hard_activity_keywords = [
        str(item)
        for item in parsed_intent.get("hard_activity_keywords", [])
        if item
    ]
    hard_food_keywords = [
        str(item)
        for item in parsed_intent.get("hard_food_keywords", [])
        if item
    ]
    hard_experience_requirements = [
        str(item)
        for item in parsed_intent.get(
            "hard_experience_requirements",
            [],
        )
        if item
    ]
    hard_trip_items = [
        item
        for item in parsed_intent.get("hard_trip_items", [])
        if (
            isinstance(item, dict)
            and item.get("kind") in ("venue", "restaurant")
        )
    ]
    avoid_places = [
        str(item)
        for item in (
            memory_context.get("avoid_places", [])
            if isinstance(memory_context, dict)
            else []
        )
        if item
    ]
    avoid_places.extend(
        str(item)
        for item in parsed_intent.get("avoid_places", [])
        if item
    )
    scenario = scenario or {}
    memory_context = memory_context or {}
    mode_name = (
        "附近快排"
        if planning_mode == "nearby_quick"
        else "精细规划"
    )
    execution_name = (
        "极速生成"
        if execution_mode == "fast"
        else "深度思考"
    )
    mode_guidance = (
        "这是附近快排模式：用户只给了一句话和少量位置上下文。请主动补全合理假设，"
        "优先选择同一区域或附近3-5公里内的场所，减少折返和长距离交通，输出一个能直接执行的下午/周末短时方案。"
        "如果用户在一句话里提到时间、人群关系、孩子、老人、饮食、心情、想放松等细节，必须体现在时间轴和推荐理由里。"
        if planning_mode == "nearby_quick"
        else "这是精细规划模式：请严格尊重用户填写的城市、区域、时间、预算和群体信息。"
    )
    execution_guidance = (
        "这是极速生成模式：玩乐和餐饮搜索结果是结构化高德 POI 候选池。timeline 中的 play/eat/extra 地点必须优先从候选池选择，"
        "poi_id、venue_name、venue_address、venue_location 必须从同一个候选原样复制，不要自由编造；"
        "如果候选不足，只能选择最接近用户需求的候选并说明取舍。"
        if execution_mode == "fast"
        else "这是深度思考模式：保留多智能体搜索结果，请综合搜索文本、天气、可用性和用户记忆生成更细致的方案。"
        "非交通节点必须选择搜索结果中的真实候选，并把该候选的 id 原样写入 poi_id；"
        "poi_id、venue_name、venue_address、venue_location 必须来自同一个候选。"
    )
    emotional_text = " ".join(
        [mood, *preferred, *constraints, *special]
    )
    emotional_guidance = ""
    if any(
        word in emotional_text
        for word in [
            "情绪疗愈",
            "散心",
            "失恋",
            "分手",
            "心情不好",
        ]
    ):
        emotional_guidance = """

**情绪疗愈策略（必须遵守）：**
- 用户处在低落/失恋/想散心状态，方案目标不是热闹玩乐，而是帮他安全、安静、轻负担地度过这几个小时。
- 优先安排：安静公园/水边步道/书店/咖啡馆/小型展览/夜景散步。
- 避免安排：情侣约会感强的场所、KTV/密室/剧本杀、强社交餐厅、过度消费、过度打卡。
- 时间轴要留白，不要排太满；每段 description 要体现“缓一缓、慢慢走、找个角落坐坐”这类情绪照顾。
- 餐饮优先选择一人友好、安静、不需要排队太久的店；executable_actions 可以包含预约座位/购票，但不要生成蛋糕鲜花等庆祝类动作。
- share_message 不要像群发邀约，要像发给自己或可信朋友的温和提醒。
"""
    scenario_guidance = ""
    if scenario:
        scenario_guidance = f"""

**当前场景识别：**
- 主场景：{scenario.get("primary", "unknown")}
- 辅助标签：{", ".join(scenario.get("secondary", [])) or "无"}
- 识别信号：{", ".join(scenario.get("signals", [])) or "无"}
- 场景偏好：{", ".join(scenario.get("prefer", [])) or "无"}
- 场景避雷：{", ".join(scenario.get("avoid", [])) or "无"}
- 推荐语气：{scenario.get("tone", "轻松实用")}
请让路线、推荐理由、餐厅选择和分享文案都贴合这个场景。
"""
    memory_prompt = memory_context.get(
        "prompt",
        "暂无可用历史记忆。",
    )
    request_avoid_places = (
        memory_context.get("request_avoid_places", [])
        if isinstance(memory_context, dict)
        else []
    )
    avoid_places = list(
        dict.fromkeys(
            [
                *avoid_places,
                *[
                    str(item)
                    for item in request_avoid_places
                    if item
                ],
            ]
        )
    )
    location_resolved = location_resolved or {}
    location_context = (
        (
            f"- 用户当前位置坐标：{json.dumps(home_location, ensure_ascii=False)}\n"
            f"- 定位反查结果：{json.dumps(location_resolved, ensure_ascii=False)}\n"
            "- 位置策略：附近快排必须以用户当前位置为中心，优先选择当前位置 3-5 公里内或同一区域内的场所；城市/区域只作为搜索和天气兜底。\n"
        )
        if home_location
        else "- 用户当前位置坐标：未提供，按城市和区域理解“附近”。\n"
    )

    query = f"""请根据以下信息生成一个完整的本地活动方案（返回 JSON）：

**基本信息：**
- 规划模式：{mode_name}
- 执行模式：{execution_name}
- 城市：{city}
- 区域：{district if district else '不限'}
- 日期：{date_str}
- 时间范围：{start_time} 至 {end_time}（约 {duration_hours} 小时）
- 用户原始一句话：{user_message}
{location_context}

**模式策略：**
{mode_guidance}

**执行策略：**
{execution_guidance}
{emotional_guidance}
{scenario_guidance}

**用户历史记忆（Graph Memory RAG）：**
{memory_prompt}
请只使用和当前场景相关的记忆，不要把亲子偏好误用于约会、兄弟喝酒或独处场景。
如果对象级记忆中有“避开”的地点或餐厅，请不要再次推荐。

**群体信息：**
- 类型：{group_type}
- 总人数：{group_size}
- 详细：{json.dumps(group_details, ensure_ascii=False)}
- 结构化意图：{json.dumps(parsed_intent, ensure_ascii=False)}

**偏好和约束：**
- 权威需求契约（按 requirement_id 安排节点；operator=any 任选一项；search_terms 仅用于检索，不是事实）：{json.dumps(parsed_intent.get("requirement_contract", {}), ensure_ascii=False)}
- 检索任务及关联需求：{json.dumps(parsed_intent.get("retrieval_tasks", []), ensure_ascii=False)}
- 用户本次显式活动硬需求：{', '.join(hard_activity_keywords) if hard_activity_keywords else '无'}
- 用户本次显式餐饮硬需求：{', '.join(hard_food_keywords) if hard_food_keywords else '无'}
- 用户本次显式体验硬需求：{', '.join(hard_experience_requirements) if hard_experience_requirements else '无'}
- 用户本次有序硬行程：{json.dumps(hard_trip_items, ensure_ascii=False) if hard_trip_items else '无'}
- 本次必须避开的地点/餐厅：{', '.join(avoid_places) if avoid_places else '无'}
- 活动偏好：{', '.join(preferred) if preferred else '无特别偏好'}
- 饮食偏好：{', '.join(dining_prefs) if dining_prefs else '无特别偏好'}
- 约束条件：{', '.join(constraints) if constraints else '无'}
- 特殊要求：{', '.join(special) if special else '无'}

**搜索到的玩乐场所：**
{venue_results}

**搜索到的餐厅：**
{restaurant_results}

**天气信息：**
{weather_info}

**餐厅可用性/排队情况：**
{availability_info}

**要求：**
有序硬行程只是顺序约束，不是完整需求清单；还须覆盖独立餐饮需求及 effective_requirements 中的已确认偏好。不能因为用餐不在有序清单中就将它省略；若偏好无法满足应说明原因并协商。餐厅预约/购票必须对应 timeline 中实际站点及其时段，不得仅有预约却没有该站行程。
1. 返回完整合法的 JSON
2. timeline 中的场所名称、地址、经纬度必须来自同一个真实搜索候选；缺少坐标须补查或报告缺失，禁止模型估算坐标
3. 时间必须连贯，考虑交通时间
4. 餐厅要匹配群体饮食需求
5. executable_actions 只为实际行程站点生成对应预约或购票，没有用餐节点时不得生成餐厅预约
6. share_message 要口语化
7. 所有描述精简(建议不超过60字)，但必须写清推荐理由，确保JSON完整
8. 如果是附近快排模式，不要要求用户继续补充信息，直接给出可落地方案
9. timeline 中每个 play/eat/extra 节点的 description 必须是“推荐理由”，要明确写出它为什么适合当前用户和群体
10. 对“老婆孩子/亲子/放松”等表达，要体现亲子友好、轻松不折腾、增进家人互动；餐厅要说明距离、亲子友好、招牌/口味或排队优势
11. 不要输出空泛描述，例如“环境优美”“附近餐厅用餐”“户外活动”；要写成“孩子能跑跳放电，父母也能一起参与，适合一家人放松”
12. 2026-06-07：用户本次显式硬需求优先级最高，必须在 timeline 中逐项落地；例如“上午棋牌室打麻将、中午火锅、下午KTV唱歌”必须分别有棋牌室/麻将馆节点、火锅餐饮节点、KTV节点，不能用第二个棋牌室替代 KTV
13. 2026-06-06：如果“本次必须避开的地点/餐厅”不为空，timeline 和 executable_actions 都不能再使用这些名称或高度相似名称；这是用户点击“换一个/换一套”后的硬约束
14. 有序硬行程中 keyword 为空表示只限定节点类别，例如 kind=restaurant、keyword="" 表示必须安排餐饮节点，但不得擅自当成用户指定了某种菜系
15. 每个体验硬需求必须由某个非交通 timeline 节点承载；在该节点的 experience_tags 中写入规范体验词（例如“散步”），地点名和 POI 搜索词中只保留真实地点名称
16. play/eat/extra 节点的 title 只描述活动行为（如“慢走散步”“用晚餐”），真实地点名称只写入 venue_name；不要把 title 写成“地点名+游玩/用餐”
"""
    return query
