"""DeepSeek API 封装：多轮对话 + Function Calling。

对外只暴露一个 ``run_conversation()``：

1. **配置了 ``DEEPSEEK_API_KEY``** → 走真实大模型，进入「模型请求 → 工具调用 → 结果回灌」
   的标准 Function Calling 循环，最多 ``MAX_TOOL_ROUNDS`` 轮，防止死循环。
2. **没有 Key / 调用失败** → 自动降级为**本地规则引擎**：用关键词识别意图，
   然后调用同一批工具函数，最后把结构化结果拼成自然语言回复。

降级路径的存在让这个「Web 模拟版」在没有 Key、没有外网的机器上也能完整跑通全流程。
"""

from __future__ import annotations

import json
import logging
import re
from typing import Any, Awaitable, Callable

import httpx

from config import (
    DEEPSEEK_API_KEY,
    DEEPSEEK_BASE_URL,
    DEEPSEEK_MODEL,
    HTTP_TIMEOUT,
    LLM_ENABLED,
    MAX_TOOL_ROUNDS,
)

logger = logging.getLogger(__name__)

# 工具执行器签名：接收工具名与参数，返回可 JSON 序列化的结果
ToolExecutor = Callable[[str, dict[str, Any]], Awaitable[dict[str, Any]]]

SYSTEM_PROMPT = """你是「小深」，一位车载智能座舱语音助手，服务于中国市场的智能电动车。

你的职责：
1. 用简洁、口语化、有温度的中文回答，适合驾驶场景收听（默认 1~3 句话，不要啰嗦）。
2. 涉及车辆状态、附近地点、导航路线的问题，必须调用对应工具获取真实数据，禁止编造数字。
3. 查电量时可顺带给出一条贴心建议（例如电量低于 30% 提醒就近充电）。
4. 涉及胎压时，正常范围是 2.3~2.6 bar；超出范围要主动提示检查。
5. 回答导航类问题时，复述目的地、距离和预计耗时。
6. **车辆控制**（均为模拟数据）：用户让你调整座椅加热、车窗、大灯、内饰灯、空调、
   座椅通风、内外循环、车门锁、后备箱、充电口盖、天窗时，必须调用对应的工具，
   并在回复中确认执行结果；用户询问当前控制状态时调用 get_vehicle_controls。
   不要凭空声称已经设置成功。
7. 如果工具返回里带 ``error`` 字段或 ``ok=false``，说明操作没成功，
   必须如实告诉用户失败原因，**绝对不要编造距离、地点或"已完成"**。
8. **区分"附近"和"沿途"**：用户要车辆当前位置周边的地点用 search_poi；
   用户要"从A到B的路上"的地点（沿途酒店、沿途充电站）用 search_along_route。

安全约束：不要引导用户在驾驶过程中进行任何需要手动操作的行为。"""

# --------------------------------------------------------------------------
# Function Calling 工具定义
# --------------------------------------------------------------------------
TOOLS: list[dict[str, Any]] = [
    {
        "type": "function",
        "function": {
            "name": "get_vehicle_status",
            "description": (
                "获取当前车辆的实时状态，包括电量百分比、剩余续航里程、"
                "当前位置经纬度和四个轮胎的胎压。"
                "当用户询问电量、续航、还能跑多远、胎压、车况时调用。"
            ),
            "parameters": {"type": "object", "properties": {}, "required": []},
        },
    },
    {
        "type": "function",
        "function": {
            "name": "search_poi",
            "description": (
                "以车辆当前位置为中心搜索附近的兴趣点（POI），"
                "例如充电桩、充电站、停车场、商场、加油站、餐厅、便利店。"
            ),
            "parameters": {
                "type": "object",
                "properties": {
                    "keyword": {
                        "type": "string",
                        "description": "搜索关键词，例如：充电桩、商场、加油站、咖啡",
                    },
                    "radius": {
                        "type": "integer",
                        "description": "搜索半径，单位米，默认 3000",
                    },
                },
                "required": ["keyword"],
            },
        },
    },
    {
        "type": "function",
        "function": {
            "name": "plan_route",
            "description": "规划从车辆当前位置到指定目的地的驾车路线，返回距离、耗时和行驶指引。",
            "parameters": {
                "type": "object",
                "properties": {
                    "destination": {
                        "type": "string",
                        "description": "目的地名称或地址，例如：上海虹桥火车站",
                    }
                },
                "required": ["destination"],
            },
        },
    },
    {
        "type": "function",
        "function": {
            "name": "get_vehicle_controls",
            "description": (
                "查询当前车辆的所有控制状态：后排座椅加热档位、四个车窗开闭状态、"
                "大灯状态、内饰灯状态。当用户询问「车窗关了吗」「大灯什么状态」"
                "「后排加热几档」时调用。"
            ),
            "parameters": {"type": "object", "properties": {}, "required": []},
        },
    },
    {
        "type": "function",
        "function": {
            "name": "set_seat_heating_rear",
            "description": "设置后排座椅加热档位。0 表示关闭，1~3 表示由低到高的加热档位。",
            "parameters": {
                "type": "object",
                "properties": {
                    "level": {
                        "type": "integer",
                        "enum": [0, 1, 2, 3],
                        "description": "加热档位，0=关闭，1~3=由低到高",
                    }
                },
                "required": ["level"],
            },
        },
    },
    {
        "type": "function",
        "function": {
            "name": "set_window",
            "description": (
                "控制车窗开闭。用户没有指定具体哪扇窗时，position 用 all。"
                "注意：state 只接受 open（打开）或 close（关闭）。"
            ),
            "parameters": {
                "type": "object",
                "properties": {
                    "position": {
                        "type": "string",
                        "enum": ["fl", "fr", "rl", "rr", "all"],
                        "description": "fl=左前，fr=右前，rl=左后，rr=右后，all=全部车窗",
                    },
                    "state": {
                        "type": "string",
                        "enum": ["open", "close"],
                        "description": "open=打开，close=关闭",
                    },
                },
                "required": ["position", "state"],
            },
        },
    },
    {
        "type": "function",
        "function": {
            "name": "set_headlight",
            "description": "控制车辆大灯。远光=high，近光=low，关闭=off，自动=auto。",
            "parameters": {
                "type": "object",
                "properties": {
                    "state": {
                        "type": "string",
                        "enum": ["off", "low", "high", "auto"],
                        "description": "off=关闭，low=近光灯，high=远光灯，auto=自动",
                    }
                },
                "required": ["state"],
            },
        },
    },
    {
        "type": "function",
        "function": {
            "name": "set_interior_light",
            "description": (
                "控制车内氛围灯 / 内饰灯。可以开关，也可以换颜色。"
                "用户说「氛围灯调成蓝色」「换个暖一点的颜色」时用 color 参数。"
            ),
            "parameters": {
                "type": "object",
                "properties": {
                    "state": {
                        "type": "string",
                        "enum": ["on", "off"],
                        "description": "on=打开，off=关闭",
                    },
                    "color": {
                        "type": "string",
                        "description": (
                            "氛围灯颜色。优先用十六进制，如 #3b82f6；"
                            "也可以直接用颜色名，如 蓝色、紫色、暖白、冰蓝、粉色"
                        ),
                    },
                },
                "required": [],
            },
        },
    },
    {
        "type": "function",
        "function": {
            "name": "set_ac",
            "description": (
                "控制车载空调。所有参数都是可选的，只传需要改的项即可。"
                "调温度 / 风量 / 模式时会自动开启空调。"
            ),
            "parameters": {
                "type": "object",
                "properties": {
                    "power": {"type": "string", "enum": ["on", "off"], "description": "空调开关"},
                    "temperature": {"type": "number", "description": "设定温度，16~30 摄氏度"},
                    "fan_level": {"type": "integer", "description": "风量 0~7，0 表示关风"},
                    "mode": {
                        "type": "string",
                        "enum": ["auto", "cool", "heat", "fan"],
                        "description": "auto=自动，cool=制冷，heat=制热，fan=送风",
                    },
                },
                "required": [],
            },
        },
    },
    {
        "type": "function",
        "function": {
            "name": "set_seat_ventilation",
            "description": "控制前排座椅通风。0 表示关闭，1~3 表示由低到高。（注意：后排加热用 set_seat_heating_rear）",
            "parameters": {
                "type": "object",
                "properties": {
                    "level": {"type": "integer", "enum": [0, 1, 2, 3], "description": "通风档位，0=关闭"},
                },
                "required": ["level"],
            },
        },
    },
    {
        "type": "function",
        "function": {
            "name": "set_air_circulation",
            "description": "切换空调空气循环模式。inner=内循环，outer=外循环。",
            "parameters": {
                "type": "object",
                "properties": {
                    "mode": {
                        "type": "string",
                        "enum": ["inner", "outer"],
                        "description": "inner=内循环，outer=外循环",
                    }
                },
                "required": ["mode"],
            },
        },
    },
    {
        "type": "function",
        "function": {
            "name": "set_body_control",
            "description": "控制车身部件：车门锁、后备箱、充电口盖、天窗。",
            "parameters": {
                "type": "object",
                "properties": {
                    "item": {
                        "type": "string",
                        "enum": ["door_lock", "trunk", "charge_port", "sunroof"],
                        "description": (
                            "door_lock=车门锁，trunk=后备箱，charge_port=充电口盖，sunroof=天窗"
                        ),
                    },
                    "state": {
                        "type": "string",
                        "description": (
                            "目标状态。door_lock 取 locked/unlocked；"
                            "trunk 与 charge_port 取 open/closed；"
                            "sunroof 取 open/closed/partial"
                        ),
                    },
                },
                "required": ["item", "state"],
            },
        },
    },
    {
        "type": "function",
        "function": {
            "name": "search_along_route",
            "description": (
                "沿途搜索：在【从当前位置到目的地的整条路线】上找某类地点，"
                "例如沿途充电站、沿途酒店、服务区、餐厅。"
                "当用户说「找沿途的XX」「路上有没有XX」「去XX的路上顺便找YY」时调用。"
                "如果用户只是要车辆【当前位置附近】的地点，请用 search_poi，不要用这个。"
            ),
            "parameters": {
                "type": "object",
                "properties": {
                    "destination": {
                        "type": "string",
                        "description": "这条路的终点，例如：深圳、杭州西湖、上海虹桥火车站",
                    },
                    "keyword": {
                        "type": "string",
                        "description": "沿途要找什么，例如：充电站、酒店、服务区、餐厅",
                    },
                },
                "required": ["destination", "keyword"],
            },
        },
    },
]


# --------------------------------------------------------------------------
# DeepSeek HTTP 调用
# --------------------------------------------------------------------------
async def _chat_completion(
    messages: list[dict[str, Any]],
    tools: list[dict[str, Any]] | None = None,
    tool_choice: Any = "auto",
) -> dict[str, Any]:
    """调用一次 Chat Completions，返回 message 对象。"""
    payload: dict[str, Any] = {
        "model": DEEPSEEK_MODEL,
        "messages": messages,
        "temperature": 0.3,
        "stream": False,
    }
    if tools:
        payload["tools"] = tools
        payload["tool_choice"] = tool_choice

    headers = {
        "Authorization": f"Bearer {DEEPSEEK_API_KEY}",
        "Content-Type": "application/json",
    }

    async with httpx.AsyncClient(timeout=HTTP_TIMEOUT) as client:
        response = await client.post(
            f"{DEEPSEEK_BASE_URL}/chat/completions", json=payload, headers=headers
        )
        if response.status_code >= 400:
            raise RuntimeError(f"DeepSeek API {response.status_code}: {response.text[:300]}")
        data = response.json()

    choices = data.get("choices") or []
    return (choices[0].get("message") if choices else None) or {}


def _safe_json(raw: Any) -> dict[str, Any]:
    """模型返回的 arguments 是 JSON 字符串，容错解析。"""
    if isinstance(raw, dict):
        return raw
    if not raw:
        return {}
    try:
        parsed = json.loads(raw)
        return parsed if isinstance(parsed, dict) else {}
    except (json.JSONDecodeError, TypeError):
        logger.warning("无法解析工具参数: %r", raw)
        return {}


# --------------------------------------------------------------------------
# 本地规则引擎（无 Key / 调用失败时的降级路径）
# --------------------------------------------------------------------------
_POI_KEYWORDS = [
    "充电桩", "充电站", "停车场", "商场", "加油站",
    "餐厅", "咖啡", "便利店", "超市", "洗手间",
]
_ROUTE_TRIGGERS = ["导航", "路线", "怎么走", "怎么去", "带我去", "我要去", "我想去", "前往", "多久到", "多久能到"]
_STATUS_KEYWORDS = ["电量", "续航", "胎压", "电池", "车况", "状态", "还能跑", "还能开", "多少电", "充电吗"]

# 目的地清理时按「长词优先」的顺序移除（只移除多字短语，
# 「去」「到」这类单字容易误伤地名，改为只在首尾裁剪）
_DESTINATION_NOISE = [
    "帮我规划一下到", "帮我规划到", "帮我导航到", "帮我导航去", "请导航到", "请导航去",
    "导航到", "导航去", "带我去", "我要去", "我想去", "去往", "前往", "怎么去", "怎么走",
    "规划路线到", "规划到", "路线规划", "导航", "路线",
]


# --------------------------------------------------------------------------
# 车辆控制（本地规则引擎解析用）
# --------------------------------------------------------------------------
_INTERIOR_WORDS = ("内饰灯", "阅读灯", "车内灯", "车厢灯", "氛围灯")
_HEADLIGHT_WORDS = ("大灯", "远光", "近光", "前照灯", "车灯")
_WINDOW_WORDS = ("车窗", "窗户", "玻璃")
_SEAT_HEATING_WORDS = ("座椅加热", "后排加热", "加热")

# 明确的动作词（均为两字以上，避免「关了吗」被误判成关闭）
# 注意：车窗「升起」= 关闭，「降下」= 打开
_OPEN_VERBS = ("打开", "开启", "开一下", "降下", "摇下", "放下")
_CLOSE_VERBS = ("关闭", "关上", "关掉", "合上", "摇上", "升起", "熄灭")

_CN_NUMBERS: dict[str, int] = {
    "零": 0, "一": 1, "二": 2, "两": 2, "三": 3,
    "0": 0, "1": 1, "2": 2, "3": 3,
}

_WINDOW_POSITION_WORDS: tuple[tuple[str, str], ...] = (
    ("左前", "fl"), ("右前", "fr"), ("左后", "rl"), ("右后", "rr"),
    ("前左", "fl"), ("前右", "fr"), ("后左", "rl"), ("后右", "rr"),
    ("主驾", "fl"), ("副驾", "fr"),
    ("全部", "all"), ("所有", "all"), ("四个", "all"), ("全车", "all"),
)


def _parse_seat_level(text: str) -> int | None:
    """解析加热档位；解析不到返回 None。

    优先匹配「N档」，避免把「调到 22 度」里的 2 误认成档位。
    """
    match = re.search(r"([0-3零一二两三])\s*档", text)
    if match:
        return _CN_NUMBERS.get(match.group(1))
    match = re.search(
        r"(?:加热|档位|调到|设为|设置|开到|打到)[^0-9零一二两三]{0,4}([0-3零一二两三])",
        text,
    )
    if match:
        return _CN_NUMBERS.get(match.group(1))
    return None


def _parse_window_action(text: str) -> str | None:
    """解析车窗动作；无明确动作（如「关了吗」）返回 None。"""
    if any(verb in text for verb in _OPEN_VERBS):
        return "open"
    if any(verb in text for verb in _CLOSE_VERBS):
        return "close"
    return None


def _parse_window_position(text: str) -> str:
    for word, position in _WINDOW_POSITION_WORDS:
        if word in text:
            return position
    return "all"


def _parse_headlight_state(text: str) -> str | None:
    if any(verb in text for verb in _CLOSE_VERBS) or "关灯" in text:
        return "off"
    if "远光" in text:
        return "high"
    if "近光" in text:
        return "low"
    if "自动" in text:
        return "auto"
    if any(verb in text for verb in _OPEN_VERBS):
        return "auto"
    return None


def _parse_interior_state(text: str) -> str | None:
    if any(verb in text for verb in _CLOSE_VERBS):
        return "off"
    if any(verb in text for verb in _OPEN_VERBS) or "亮" in text:
        return "on"
    return None


def _parse_ambient_color(text: str) -> str | None:
    """从文本里识别氛围灯颜色，返回 ``#rrggbb``；识别不到返回 None。

    复用服务层的归一化逻辑（支持十六进制 / 中文颜色名 / 英文颜色名）。
    """
    from services.controls import normalize_ambient_color

    return normalize_ambient_color(text)


# --------------------------------------------------------------------------
# 空调 / 座椅通风 / 内外循环 / 车身 / 沿途搜索（本地规则引擎用）
# --------------------------------------------------------------------------
_AC_WORDS = ("空调", "温度", "风速", "风量", "制冷", "制热", "暖风", "冷风", "冷气", "暖气", "送风")
_SEAT_VENT_WORDS = ("座椅通风", "通风")
_CIRCULATION_WORDS = ("内循环", "外循环")
_ALONG_WORDS = ("沿途", "路上", "沿线", "途中", "顺路")

# 车身部件 -> 触发词（按顺序匹配，长词优先）
_BODY_WORDS: tuple[tuple[str, tuple[str, ...]], ...] = (
    ("charge_port", ("充电口", "充电盖", "充电插口")),
    ("door_lock", ("车门锁", "车门", "锁车", "上锁", "解锁", "车锁")),
    ("trunk", ("后备箱", "后备厢", "尾箱")),
    ("sunroof", ("天窗",)),
)

_DIGITS: dict[str, int] = {
    "零": 0, "一": 1, "二": 2, "两": 2, "三": 3, "四": 4, "五": 5, "六": 6, "七": 7,
    "0": 0, "1": 1, "2": 2, "3": 3, "4": 4, "5": 5, "6": 6, "7": 7,
}

_ALONG_KEYWORDS = ("充电站", "充电桩", "酒店", "服务区", "餐厅", "加油站", "停车场", "便利店", "商场")


def _parse_temperature(text: str) -> float | None:
    """解析空调温度，例如「26度」「调到 24.5 度」。"""
    match = re.search(r"(\d{2}(?:\.\d)?)\s*(?:度|℃|摄氏)", text)
    if not match:
        match = re.search(r"(?:温度|调到|设为|设置|调成)\D{0,4}(\d{2}(?:\.\d)?)", text)
    if match:
        try:
            return float(match.group(1))
        except ValueError:
            return None
    return None


def _parse_fan_level(text: str) -> int | None:
    """解析风量档位（0~7）。"""
    match = re.search(r"风[量速]\D{0,4}([0-7零一二两三四五六七])", text)
    if match:
        return _DIGITS.get(match.group(1))
    if any(word in text for word in ("最大", "开到最大", "调到最大")):
        return 7
    if "最小" in text:
        return 1
    return None


def _parse_vent_level(text: str) -> int | None:
    """解析座椅通风档位（0~3）。未指定档位时，'打开'默认 2 档。"""
    match = re.search(r"([0-3零一二两三])\s*档", text)
    if match:
        return _DIGITS.get(match.group(1))
    if any(verb in text for verb in _CLOSE_VERBS):
        return 0
    if any(verb in text for verb in _OPEN_VERBS) or "开" in text:
        return 2
    return None


def _detect_ac(text: str) -> tuple[str, Any] | None:
    """识别空调指令，返回 (参数名, 值)。"""
    temperature = _parse_temperature(text)
    if not any(word in text for word in _AC_WORDS) and temperature is None:
        return None

    # 明确的开关说法优先
    if re.search(r"(打开|开启|开)空调", text):
        return ("power", "on")
    if re.search(r"(关闭|关掉|关上|关)空调", text):
        return ("power", "off")

    if temperature is not None:
        return ("temperature", temperature)

    if any(verb in text for verb in _CLOSE_VERBS) and "空调" in text:
        return ("power", "off")

    if "制冷" in text or "冷气" in text or "冷风" in text:
        return ("mode", "cool")
    if "制热" in text or "暖风" in text or "暖气" in text:
        return ("mode", "heat")
    if "送风" in text:
        return ("mode", "fan")

    fan = _parse_fan_level(text)
    if fan is not None:
        return ("fan_level", fan)

    if any(verb in text for verb in _OPEN_VERBS) or "开" in text:
        return ("power", "on")
    return None


def _detect_body(text: str) -> tuple[str, str] | None:
    """识别车身指令，返回 (部件, 状态)。"""
    item: str | None = None
    for name, words in _BODY_WORDS:
        if any(word in text for word in words):
            item = name
            break
    if item is None:
        return None

    if item == "door_lock":
        if any(word in text for word in ("解锁", "开锁", "打开")):
            return (item, "unlocked")
        if any(word in text for word in ("上锁", "锁车", "锁上", "关闭", "锁")):
            return (item, "locked")
        return None

    if item == "sunroof" and "半开" in text:
        return (item, "partial")
    if any(verb in text for verb in _CLOSE_VERBS):
        return (item, "closed")
    if any(verb in text for verb in _OPEN_VERBS) or "开" in text:
        return (item, "open")
    return None


def _extract_along_keyword(text: str) -> str:
    for keyword in _ALONG_KEYWORDS:
        if keyword in text:
            return keyword
    return "充电站"


def _find_last_destination(messages: list[dict[str, Any]]) -> str | None:
    """从对话历史里回溯最近一次导航目的地，供「沿途搜索」补全参数。"""
    for message in reversed(messages):
        if message.get("role") != "user":
            continue
        text = str(message.get("content") or "")
        if any(word in text for word in _ALONG_WORDS):
            continue
        if any(trigger in text for trigger in _ROUTE_TRIGGERS):
            candidate = _extract_destination(text)
            if candidate and candidate != "最近的充电站":
                return candidate
    return None


def _last_user_message(messages: list[dict[str, Any]]) -> str:
    for message in reversed(messages):
        if message.get("role") == "user":
            return str(message.get("content") or "")
    return ""


def detect_intent(text: str) -> str | None:
    """极简意图识别：返回工具名或 None（闲聊）。"""
    if not text:
        return None

    # ---- 沿途搜索必须排在 search_poi 之前（"沿途酒店"里含 POI 关键词"酒店"）----
    if any(word in text for word in _ALONG_WORDS):
        return "search_along_route"

    # ---- 空调 / 座椅通风 / 内外循环 ----
    if any(word in text for word in _CIRCULATION_WORDS):
        return "set_air_circulation"
    if any(word in text for word in _SEAT_VENT_WORDS):
        return "set_seat_ventilation" if _parse_vent_level(text) is not None else "get_vehicle_controls"
    if any(word in text for word in _AC_WORDS):
        return "set_ac" if _detect_ac(text) is not None else "get_vehicle_controls"

    # ---- 车身 ----
    if _detect_body(text) is not None:
        return "set_body_control"
    # _BODY_WORDS 是 ((部件名, 触发词元组), ...)，必须两层解包
    if any(word in text for _item, words in _BODY_WORDS for word in words):
        return "get_vehicle_controls"

    # ---- 车辆控制优先，避免「关闭内饰灯」被后面的规则截走 ----
    if any(word in text for word in _INTERIOR_WORDS):
        if _parse_interior_state(text) is not None or _parse_ambient_color(text) is not None:
            return "set_interior_light"
        return "get_vehicle_controls"
    if any(word in text for word in _HEADLIGHT_WORDS):
        return "set_headlight" if _parse_headlight_state(text) else "get_vehicle_controls"
    if any(word in text for word in _WINDOW_WORDS):
        return "set_window" if _parse_window_action(text) else "get_vehicle_controls"
    if any(word in text for word in _SEAT_HEATING_WORDS):
        return "set_seat_heating_rear" if _parse_seat_level(text) is not None else "get_vehicle_controls"
    if "控制" in text:
        return "get_vehicle_controls"

    # ---- 原有意图 ----
    if any(trigger in text for trigger in _ROUTE_TRIGGERS):
        return "plan_route"
    if any(keyword in text for keyword in _POI_KEYWORDS):
        return "search_poi"
    if "附近" in text or "周边" in text or "找" in text:
        return "search_poi"
    if any(keyword in text for keyword in _STATUS_KEYWORDS):
        return "get_vehicle_status"
    return None


def build_arguments(
    intent: str,
    text: str,
    messages: list[dict[str, Any]] | None = None,
) -> dict[str, Any]:
    """为识别出的意图构造工具参数。

    :param messages: 完整会话消息，供「沿途搜索」回溯上文的目的地。
    """
    if intent == "search_poi":
        return {"keyword": _extract_poi_keyword(text)}
    if intent == "plan_route":
        return {"destination": _extract_destination(text)}
    if intent == "search_along_route":
        return {
            "destination": _find_last_destination(messages or []) or "最近的充电站",
            "keyword": _extract_along_keyword(text),
        }
    if intent == "set_seat_heating_rear":
        level = _parse_seat_level(text)
        return {"level": level if level is not None else 0}
    if intent == "set_window":
        return {
            "position": _parse_window_position(text),
            "state": _parse_window_action(text) or "close",
        }
    if intent == "set_headlight":
        return {"state": _parse_headlight_state(text) or "auto"}
    if intent == "set_interior_light":
        arguments: dict[str, Any] = {}
        state = _parse_interior_state(text)
        if state is not None:
            arguments["state"] = state
        color = _parse_ambient_color(text)
        if color is not None:
            arguments["color"] = color
        return arguments
    if intent == "set_ac":
        detected = _detect_ac(text)
        return {detected[0]: detected[1]} if detected else {}
    if intent == "set_seat_ventilation":
        level = _parse_vent_level(text)
        return {"level": level if level is not None else 2}
    if intent == "set_air_circulation":
        return {"mode": "inner" if "内循环" in text else "outer"}
    if intent == "set_body_control":
        detected = _detect_body(text)
        return {"item": detected[0], "state": detected[1]} if detected else {}
    return {}


def _extract_poi_keyword(text: str) -> str:
    for keyword in _POI_KEYWORDS:
        if keyword in text:
            return keyword
    return "充电桩"


def _extract_destination(text: str) -> str:
    cleaned = text.strip()
    for noise in _DESTINATION_NOISE:
        cleaned = cleaned.replace(noise, " ")
    cleaned = re.sub(r"[，。！？、,.!?；;\s]+", " ", cleaned).strip()
    # 只裁掉首尾的单字动词/语气词，避免把「成都」这类地名里的字也删掉
    cleaned = re.sub(r"^[去到往]\s*", "", cleaned)
    cleaned = re.sub(r"\s*[去吧呢啊呀哦一下]+$", "", cleaned).strip()
    return cleaned or "最近的充电站"


_TP_LABELS = {"fl": "左前", "fr": "右前", "rl": "左后", "rr": "右后"}


def _compose_status_reply(result: dict[str, Any]) -> str:
    battery = result.get("battery_percent")
    distance = result.get("range_km")
    parts = [f"您的车当前电量为 {battery}%，剩余续航约 {distance} 公里。"]

    pressure: dict[str, Any] = result.get("tire_pressure") or {}
    abnormal = [
        f"{_TP_LABELS.get(position, position)} {value} bar"
        for position, value in pressure.items()
        if isinstance(value, (int, float)) and not (2.3 <= float(value) <= 2.6)
    ]
    if pressure and not abnormal:
        parts.append("四轮胎压都在正常范围内。")
    elif abnormal:
        parts.append(f"需要注意的是，{'、'.join(abnormal)} 偏离正常范围（2.3~2.6 bar），建议尽快检查。")

    if isinstance(battery, (int, float)):
        if battery < 30:
            parts.append("电量偏低，建议就近找个充电桩补电。")
        elif battery < 60:
            parts.append("电量还可以，但建议提前规划充电。")
    return "".join(parts)


def _compose_poi_reply(result: dict[str, Any]) -> str:
    keyword = result.get("keyword") or "地点"
    pois = result.get("pois") or []
    if not pois:
        return f"抱歉，{result.get('error') or f'附近没有找到{keyword}，换个关键词试试？'}"

    nearest = pois[0]
    reply = (
        f"为您找到附近 {len(pois)} 个{keyword}，最近的是「{nearest['name']}」，"
        f"距离约 {nearest['distance_text']}"
    )
    if nearest.get("address"):
        reply += f"，位于{nearest['address']}"
    reply += "。"

    others = [poi["name"] for poi in pois[1:3]]
    if others:
        reply += f"另外还有{'、'.join(f'「{name}」' for name in others)}可供选择。"
    if result.get("source") == "mock":
        reply += "（离线模拟数据，仅供参考）"
    return reply


def _compose_route_reply(result: dict[str, Any]) -> str:
    # 解析失败时如实说明，绝不编造距离
    if not result.get("ok", True):
        return f"抱歉，{result.get('error') or '没能规划出这条路线'}"

    reply = (
        f"已为您规划前往「{result.get('destination')}」的路线，"
        f"全程约 {result.get('distance_km')} 公里，预计 {result.get('duration_min')} 分钟。"
        f"{result.get('route') or ''}"
    )
    if result.get("source") == "mock":
        reply += "（离线模拟数据，仅供参考）"
    return reply


_WINDOW_LABELS = {"fl": "左前", "fr": "右前", "rl": "左后", "rr": "右后"}
_WINDOW_STATE_TEXT = {"open": "已打开", "closed": "已关闭", "partial": "半开"}
_HEADLIGHT_TEXT = {"off": "关闭", "low": "近光", "high": "远光", "auto": "自动"}


def _compose_control_action_reply(result: dict[str, Any]) -> str:
    """set_* 类工具的统一回复。"""
    if not result.get("ok"):
        return f"抱歉，没能完成设置：{result.get('error') or '参数不合法'}"
    return str(result.get("message") or "已完成设置")


def _compose_controls_reply(result: dict[str, Any]) -> str:
    """get_vehicle_controls 的回复。"""
    windows: dict[str, Any] = result.get("windows") or {}
    window_text = "、".join(
        f"{_WINDOW_LABELS.get(position, position)}{_WINDOW_STATE_TEXT.get(state, state)}"
        for position, state in windows.items()
    )
    interior = "已打开" if result.get("interior_light") == "on" else "已关闭"
    if result.get("interior_light") == "on" and result.get("interior_light_color"):
        interior += f"（{result.get('interior_light_color')}）"

    climate: dict[str, Any] = result.get("climate") or {}
    body: dict[str, Any] = result.get("body") or {}

    if climate.get("power") == "on":
        climate_text = (
            f"空调{AC_MODE_TEXT.get(climate.get('mode'), climate.get('mode'))}"
            f"{climate.get('temperature')}℃、{climate.get('fan_level')} 档风"
            f"、{'内循环' if climate.get('circulation') == 'inner' else '外循环'}"
        )
    else:
        climate_text = "空调已关闭"
    if climate.get("seat_ventilation"):
        climate_text += f"，前排座椅通风 {climate.get('seat_ventilation')} 档"

    body_text = "、".join(
        f"{BODY_TEXT[key].get(body.get(key), body.get(key))}"
        for key in ("door_lock", "trunk", "charge_port", "sunroof")
        if key in body
    )

    return (
        f"当前车辆状态：后排加热 {result.get('seat_heating_rear')} 档，"
        f"车窗{window_text or '未知'}，"
        f"大灯{_HEADLIGHT_TEXT.get(result.get('headlight'), result.get('headlight'))}，"
        f"内饰灯{interior}；"
        f"{climate_text}；"
        f"{body_text or '车身状态未知'}。"
    )


AC_MODE_TEXT = {"auto": "自动", "cool": "制冷", "heat": "制热", "fan": "送风"}
BODY_TEXT: dict[str, dict[str, str]] = {
    "door_lock": {"locked": "车门已上锁", "unlocked": "车门已解锁"},
    "trunk": {"open": "后备箱开启", "closed": "后备箱关闭"},
    "charge_port": {"open": "充电口盖开启", "closed": "充电口盖关闭"},
    "sunroof": {"open": "天窗开启", "closed": "天窗关闭", "partial": "天窗半开"},
}


def _compose_along_route_reply(result: dict[str, Any]) -> str:
    """search_along_route 的回复。"""
    if not result.get("ok", True):
        return f"抱歉，{result.get('error') or '沿途搜索没能完成'}"

    keyword = result.get("keyword") or "地点"
    pois = result.get("pois") or []
    if not pois:
        return f"沿这条路线没有搜到{keyword}。"

    items = [
        f"{index}. {poi.get('name')}（{poi.get('address') or '地址未知'}）"
        for index, poi in enumerate(pois[:5], 1)
    ]
    text = (
        f"从当前位置到「{result.get('destination')}」全程约 {result.get('distance_km')} 公里，"
        f"沿途为你找到 {len(pois)} 个{keyword}："
        + "；".join(items)
        + "。"
    )
    if result.get("source") == "mock":
        text += "（离线模拟数据，仅供参考）"
    return text


_COMPOSERS: dict[str, Callable[[dict[str, Any]], str]] = {
    "get_vehicle_status": _compose_status_reply,
    "search_poi": _compose_poi_reply,
    "plan_route": _compose_route_reply,
    "search_along_route": _compose_along_route_reply,
    "get_vehicle_controls": _compose_controls_reply,
    "set_seat_heating_rear": _compose_control_action_reply,
    "set_window": _compose_control_action_reply,
    "set_headlight": _compose_control_action_reply,
    "set_interior_light": _compose_control_action_reply,
    "set_ac": _compose_control_action_reply,
    "set_seat_ventilation": _compose_control_action_reply,
    "set_air_circulation": _compose_control_action_reply,
    "set_body_control": _compose_control_action_reply,
}

_CHITCHAT_REPLY = (
    "我是您的座舱助手小深，可以帮您查电量续航、找附近的充电桩或商场，也能规划导航路线。请问需要什么？"
)


async def _run_local(
    messages: list[dict[str, Any]],
    tool_executor: ToolExecutor,
    reason: str | None = None,
) -> dict[str, Any]:
    """本地规则引擎：不依赖大模型，直接意图识别 + 调工具 + 拼回复。"""
    user_text = _last_user_message(messages)
    intent = detect_intent(user_text)
    trace: list[dict[str, Any]] = []

    if intent is None:
        reply = _CHITCHAT_REPLY
    else:
        arguments = build_arguments(intent, user_text, messages)
        result = await tool_executor(intent, arguments)
        trace.append({"tool": intent, "arguments": arguments, "result": result})
        composer = _COMPOSERS.get(intent)
        reply = composer(result) if composer else "已完成。"

    if reason:
        reply += f"\n\n（当前未连接 DeepSeek，已切换本地规则引擎：{reason}）"
    return {"reply": reply, "trace": trace, "engine": "local"}


# --------------------------------------------------------------------------
# 安全网：防止模型「口头执行」控制指令
# --------------------------------------------------------------------------
async def _first_round_message(
    working: list[dict[str, Any]],
    forced_name: str | None,
) -> dict[str, Any]:
    """首轮请求：对已确定的工具意图强制指定函数，逼模型真正发起 Function Calling。

    部分模型在 ``tool_choice="auto"`` 下会跳过工具、直接回一句「已为您执行」
    或报一个凭空的数字。这里既然本地解析已确定用户的意图，就直接指定函数名；
    若服务端不接受对象形式的 ``tool_choice``，则回退为 ``auto``，由后续安全网兜底。
    """
    if forced_name:
        try:
            return await _chat_completion(
                working,
                tools=TOOLS,
                tool_choice={"type": "function", "function": {"name": forced_name}},
            )
        except Exception as exc:  # noqa: BLE001 —— 兼容不支持该写法的服务端
            logger.warning("强制 tool_choice 不被接受（%s），回退为 auto", exc)
    return await _chat_completion(working, tools=TOOLS)


# 安全网覆盖的工具：写操作必须真正执行，读操作必须真正查库（防止编造数字）
_GUARDED_TOOLS: tuple[str, ...] = (
    "get_vehicle_status",
    "get_vehicle_controls",
    "set_seat_heating_rear",
    "set_window",
    "set_headlight",
    "set_interior_light",
    "set_ac",
    "set_seat_ventilation",
    "set_air_circulation",
    "set_body_control",
)


async def _run_guarded_fallback(
    messages: list[dict[str, Any]],
    tool_executor: ToolExecutor,
    trace: list[dict[str, Any]],
    reply: str,
) -> dict[str, Any] | None:
    """模型声称完成了操作 / 报出了数据、却没有真正调用工具时的兜底。

    实测中 DeepSeek 偶发地会：
    - 对「大灯调到远光」直接回一句"已为您执行"，而状态没变；
    - 对「我的车还有多少电」直接报一个数字，而没查数据库。

    两者都是**静默错误**。这里用本地意图解析做哨兵：只要识别出明确的工具意图、
    且本轮 trace 中没有对应的工具调用，就代为真正执行一次，
    再基于真实结果重写回复。

    :return: 兜底后的结果；无需兜底时返回 ``None``。
    """
    user_text = _last_user_message(messages)
    intent = detect_intent(user_text)

    if not intent or intent not in _GUARDED_TOOLS:
        return None
    if any(item.get("tool") == intent for item in trace):
        return None  # 模型已经正确调用了工具

    logger.warning(
        "模型未调用 %s，触发安全网兜底（用户输入：%s）", intent, user_text
    )

    arguments = build_arguments(intent, user_text, messages)
    try:
        result = await tool_executor(intent, arguments)
    except Exception:  # noqa: BLE001 —— 兜底失败时保留模型原始回复
        logger.exception("安全网执行 %s 失败", intent)
        return None

    trace.append({"tool": intent, "arguments": arguments, "result": result})

    # 用真实结果重新生成一句自然的回复
    followup: list[dict[str, Any]] = [
        {
            "role": "system",
            "content": (
                "你是车载语音助手。系统已经代为执行了用户的请求，"
                "请只根据下面给出的真实结果，用一句自然、口语化的中文回复用户。"
                "不要编造其它数字或动作，也不要声称未执行。"
            ),
        },
        {
            "role": "user",
            "content": (
                f"用户原始请求：{user_text}\n"
                f"系统执行结果：{json.dumps(result, ensure_ascii=False)}"
            ),
        },
    ]
    try:
        message = await _chat_completion(followup)
        text = (message.get("content") or "").strip()
        if text:
            return {"reply": text, "trace": trace, "engine": "deepseek+guard"}
    except Exception as exc:  # noqa: BLE001
        logger.warning("安全网重写回复失败，改用本地模板: %s", exc)

    composer = _COMPOSERS.get(intent)
    fallback_text = composer(result) if composer else "已完成。"
    return {"reply": fallback_text, "trace": trace, "engine": "deepseek+guard"}


# --------------------------------------------------------------------------
# 对外主入口
# --------------------------------------------------------------------------
async def run_conversation(
    messages: list[dict[str, Any]],
    tool_executor: ToolExecutor,
) -> dict[str, Any]:
    """执行一轮完整的助手应答。

    :param messages: 已拼好的消息数组（含 system / 历史 / 本轮 user）
    :param tool_executor: 工具执行器，由路由层注入（可访问数据库与高德服务）
    :return: ``{"reply": str, "trace": [...], "engine": "deepseek" | "local"}``
    """
    if not LLM_ENABLED:
        return await _run_local(messages, tool_executor, reason="未配置 DEEPSEEK_API_KEY")

    working = list(messages)
    trace: list[dict[str, Any]] = []

    # 已明确的工具意图 -> 首轮强制指定函数，避免模型跳过工具直接「口头执行」或编数字
    detected = detect_intent(_last_user_message(messages))
    forced_name = detected if detected in _GUARDED_TOOLS else None

    for round_index in range(MAX_TOOL_ROUNDS):
        try:
            if round_index == 0:
                message = await _first_round_message(working, forced_name)
            else:
                message = await _chat_completion(working, tools=TOOLS)
        except Exception as exc:  # noqa: BLE001 —— 外部依赖，失败即降级
            logger.error("DeepSeek 调用失败，降级本地规则引擎: %s", exc)
            return await _run_local(messages, tool_executor, reason=str(exc)[:120])

        tool_calls = message.get("tool_calls") or []
        if not tool_calls:
            reply = (message.get("content") or "").strip() or "抱歉，我没太听懂，能再说一遍吗？"
            guarded = await _run_guarded_fallback(messages, tool_executor, trace, reply)
            if guarded is not None:
                return guarded
            return {"reply": reply, "trace": trace, "engine": "deepseek"}

        # 把模型发起的工具调用原样回灌，保持上下文完整
        working.append(
            {
                "role": "assistant",
                "content": message.get("content") or "",
                "tool_calls": tool_calls,
            }
        )

        for call in tool_calls:
            function = call.get("function") or {}
            name = function.get("name") or ""
            arguments = _safe_json(function.get("arguments"))
            try:
                result = await tool_executor(name, arguments)
            except Exception as exc:  # noqa: BLE001 —— 工具异常不应中断整轮对话
                logger.exception("工具 %s 执行失败", name)
                result = {"error": f"{name} 执行失败: {exc}"}

            trace.append({"tool": name, "arguments": arguments, "result": result})
            working.append(
                {
                    "role": "tool",
                    "tool_call_id": call.get("id"),
                    "content": json.dumps(result, ensure_ascii=False),
                }
            )

    logger.warning("工具调用达到上限 %s", MAX_TOOL_ROUNDS)
    return {
        "reply": "抱歉，这次查询的步骤有点多，暂时没能完成，请换个说法再试一次。",
        "trace": trace,
        "engine": "deepseek",
    }
