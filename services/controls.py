"""车辆控制业务逻辑：参数校验 → 应用 → 落库。

被两处复用，保证行为一致：
- ``routers/controls.py``：REST 手动设置
- ``routers/chat.py``：大模型 Function Calling 触发的工具调用

所有状态均为模拟数据，不涉及任何真实硬件。
"""

from __future__ import annotations

import logging
import re
from typing import Any

from sqlalchemy.orm import Session

from models import VehicleControls

logger = logging.getLogger(__name__)

# ---------------- 取值域 ----------------
SEAT_HEATING_MIN, SEAT_HEATING_MAX = 0, 3

# 对外 position -> 数据库字段
WINDOW_POSITIONS: dict[str, str] = dict(VehicleControls.WINDOW_FIELDS)

# 别名归一化：close/closed 都视为 closed
WINDOW_STATE_ALIASES: dict[str, str] = {
    "open": "open",
    "opened": "open",
    "close": "closed",
    "closed": "closed",
    "partial": "partial",
}

HEADLIGHT_STATES: tuple[str, ...] = ("off", "low", "high", "auto")
INTERIOR_LIGHT_STATES: tuple[str, ...] = ("on", "off")

# ---------------- 氛围灯颜色 ----------------
# 默认暖黄，与引入颜色功能之前的观感完全一致
DEFAULT_AMBIENT_COLOR = "#fcd34d"
_HEX_RE = re.compile(r"^#(?:[0-9a-fA-F]{3}|[0-9a-fA-F]{6})$")

# 中文颜色名 -> 十六进制。匹配时按名称长度倒序，避免「冰蓝」被「蓝」抢先命中
AMBIENT_COLOR_NAMES: dict[str, str] = {
    "暖黄": "#fcd34d", "暖白": "#fde68a", "琥珀": "#fbbf24",
    "橙": "#fb923c", "黄": "#fcd34d", "金": "#fbbf24",
    "冰蓝": "#7dd3fc", "冷白": "#e0f2fe", "青": "#22d3ee", "蓝": "#3b82f6",
    "紫": "#a78bfa", "粉": "#f472b6", "红": "#f87171", "绿": "#34d399",
    "白": "#f8fafc", "暖": "#fcd34d", "冷": "#7dd3fc",
}
AMBIENT_COLOR_EN: dict[str, str] = {
    "warm": "#fcd34d", "cool": "#7dd3fc", "ice": "#7dd3fc", "amber": "#fbbf24",
    "orange": "#fb923c", "yellow": "#fcd34d", "white": "#f8fafc",
    "blue": "#3b82f6", "cyan": "#22d3ee", "purple": "#a78bfa", "violet": "#a78bfa",
    "pink": "#f472b6", "red": "#f87171", "green": "#34d399",
}


def normalize_ambient_color(value: Any) -> str | None:
    """把颜色归一化成 ``#rrggbb``；无法识别返回 None。

    接受：``#3b82f6`` / ``3b82f6`` / ``#abc`` / 中文颜色名 / 英文颜色名。
    """
    if value is None:
        return None
    text = str(value).strip().lower()
    if not text:
        return None

    if _HEX_RE.match(text):
        if len(text) == 4:  # #abc -> #aabbcc
            return "#" + "".join(char * 2 for char in text[1:])
        return text
    if re.fullmatch(r"[0-9a-f]{6}", text):
        return "#" + text

    for name in sorted(AMBIENT_COLOR_NAMES, key=len, reverse=True):
        if name in text:
            return AMBIENT_COLOR_NAMES[name]
    for name in sorted(AMBIENT_COLOR_EN, key=len, reverse=True):
        if name in text:
            return AMBIENT_COLOR_EN[name]
    return None

# ---------------- 空调 ----------------
AC_TEMPERATURE_MIN, AC_TEMPERATURE_MAX = 16.0, 30.0
AC_FAN_MIN, AC_FAN_MAX = 0, 7
AC_MODES: tuple[str, ...] = ("auto", "cool", "heat", "fan")
AC_MODE_LABELS = {"auto": "自动", "cool": "制冷", "heat": "制热", "fan": "送风"}
SEAT_VENTILATION_MIN, SEAT_VENTILATION_MAX = 0, 3
CIRCULATION_MODES: tuple[str, ...] = ("inner", "outer")
CIRCULATION_ALIASES = {
    "inner": "inner", "inside": "inner", "内循环": "inner", "内": "inner",
    "outer": "outer", "outside": "outer", "外循环": "outer", "外": "outer",
}

# ---------------- 车身 ----------------
BODY_LABELS = {
    "door_lock": "车门锁",
    "trunk": "后备箱",
    "charge_port": "充电口盖",
    "sunroof": "天窗",
}
BODY_STATES: dict[str, tuple[str, ...]] = {
    "door_lock": ("locked", "unlocked"),
    "trunk": ("open", "closed"),
    "charge_port": ("open", "closed"),
    "sunroof": ("open", "closed", "partial"),
}
BODY_MESSAGES: dict[str, dict[str, str]] = {
    "door_lock": {"locked": "车门已上锁", "unlocked": "车门已解锁"},
    "trunk": {"open": "后备箱已打开", "closed": "后备箱已关闭"},
    "charge_port": {"open": "充电口盖已打开", "closed": "充电口盖已关闭"},
    "sunroof": {"open": "天窗已打开", "closed": "天窗已关闭", "partial": "天窗已半开"},
}
BODY_STATE_ALIASES = {
    "open": "open", "opened": "open", "开": "open", "打开": "open",
    "close": "closed", "closed": "closed", "关": "closed", "关闭": "closed",
    "lock": "locked", "locked": "locked", "上锁": "locked",
    "unlock": "unlocked", "unlocked": "unlocked", "解锁": "unlocked",
    "partial": "partial", "半开": "partial",
}

# REST 允许直接设置的字段名
CONTROL_ITEMS: tuple[str, ...] = (
    "seat_heating_rear",
    *WINDOW_POSITIONS.values(),
    "headlight",
    "interior_light",
    "interior_light_color",
    "ac_power",
    "ac_temperature",
    "ac_fan_level",
    "ac_mode",
    "seat_ventilation",
    "air_circulation",
    "door_lock",
    "trunk",
    "charge_port",
    "sunroof",
)


# ---------------- 读取 ----------------
def get_or_create_controls(db: Session, vehicle_id: str) -> VehicleControls:
    """取该车的控制状态；不存在则按默认值创建一条。"""
    row = (
        db.query(VehicleControls)
        .filter(VehicleControls.vehicle_id == vehicle_id)
        .one_or_none()
    )
    if row is None:
        row = VehicleControls(vehicle_id=vehicle_id)
        db.add(row)
        db.commit()
        db.refresh(row)
        logger.info("为 %s 初始化默认车辆控制状态", vehicle_id)
    return row


def snapshot(db: Session, vehicle_id: str) -> dict[str, Any]:
    """工具返回用：当前全部控制状态。"""
    return get_or_create_controls(db, vehicle_id).to_dict()


# ---------------- 内部：统一返回 ----------------
def _ok(row: VehicleControls, message: str) -> dict[str, Any]:
    return {"ok": True, "message": message, "controls": row.to_dict()}


def _fail(error: str) -> dict[str, Any]:
    return {"ok": False, "error": error}


def _commit(db: Session, row: VehicleControls) -> None:
    db.commit()
    db.refresh(row)


# ---------------- 各项控制 ----------------
def set_seat_heating_rear(db: Session, vehicle_id: str, level: Any) -> dict[str, Any]:
    """设置后排座椅加热档位（0~3）。"""
    try:
        resolved = int(level)
    except (TypeError, ValueError):
        return _fail(f"后排加热档位必须是整数，收到：{level!r}")

    if not SEAT_HEATING_MIN <= resolved <= SEAT_HEATING_MAX:
        return _fail(f"后排加热档位必须在 {SEAT_HEATING_MIN}~{SEAT_HEATING_MAX} 之间，收到：{resolved}")

    row = get_or_create_controls(db, vehicle_id)
    row.seat_heating_rear = resolved
    _commit(db, row)

    message = "后排座椅加热已关闭" if resolved == 0 else f"后排座椅加热已设置为 {resolved} 档"
    return _ok(row, message)


def set_window(db: Session, vehicle_id: str, position: Any, state: Any) -> dict[str, Any]:
    """控制车窗。position: fl/fr/rl/rr/all；state: open/close（兼容 closed/partial）。"""
    key = str(position or "").strip().lower()
    if key not in (*WINDOW_POSITIONS.keys(), "all"):
        return _fail(f"车窗位置必须是 fl/fr/rl/rr/all 之一，收到：{position!r}")

    raw_state = str(state or "").strip().lower()
    resolved = WINDOW_STATE_ALIASES.get(raw_state)
    if resolved is None:
        return _fail(f"车窗状态必须是 open/close 之一，收到：{state!r}")

    row = get_or_create_controls(db, vehicle_id)
    targets = list(WINDOW_POSITIONS.items()) if key == "all" else [(key, WINDOW_POSITIONS[key])]
    for _, field in targets:
        setattr(row, field, resolved)
    _commit(db, row)

    labels = {"fl": "左前", "fr": "右前", "rl": "左后", "rr": "右后"}
    state_text = {"open": "打开", "closed": "关闭", "partial": "半开"}[resolved]
    if key == "all":
        message = f"全部车窗已{state_text}"
    else:
        message = f"{labels[key]}车窗已{state_text}"
    return _ok(row, message)


def set_headlight(db: Session, vehicle_id: str, state: Any) -> dict[str, Any]:
    """控制大灯：off/low/high/auto。"""
    resolved = str(state or "").strip().lower()
    if resolved not in HEADLIGHT_STATES:
        return _fail(f"大灯状态必须是 {'/'.join(HEADLIGHT_STATES)} 之一，收到：{state!r}")

    row = get_or_create_controls(db, vehicle_id)
    row.headlight = resolved
    _commit(db, row)

    labels = {"off": "已关闭", "low": "已切换为近光灯", "high": "已切换为远光灯", "auto": "已切换为自动"}
    return _ok(row, f"大灯{labels[resolved]}")


def set_interior_light(
    db: Session,
    vehicle_id: str,
    state: Any = None,
    color: Any = None,
) -> dict[str, Any]:
    """控制内饰灯 / 氛围灯：开关与颜色都可单独设置。

    - 只给 ``color``：自动开灯（符合"调氛围灯"的直觉）
    - 只给 ``state``：只切开关，保留原颜色
    """
    row = get_or_create_controls(db, vehicle_id)
    messages: list[str] = []

    if color is not None:
        resolved_color = normalize_ambient_color(color)
        if resolved_color is None:
            return _fail(
                f"无法识别氛围灯颜色：{color!r}。"
                f"请用十六进制（如 #3b82f6）或颜色名（如 蓝色、紫色、暖白）"
            )
        row.interior_light_color = resolved_color
        row.interior_light = "on"
        messages.append(f"氛围灯颜色已设为 {resolved_color}")

    if state is not None:
        resolved = str(state).strip().lower()
        if resolved not in INTERIOR_LIGHT_STATES:
            return _fail(f"内饰灯状态必须是 on/off 之一，收到：{state!r}")
        row.interior_light = resolved
        messages.append("内饰灯已打开" if resolved == "on" else "内饰灯已关闭")

    if not messages:
        return _fail("没有指定要改的内容（可传 state 开关，或 color 颜色）")

    _commit(db, row)
    return _ok(row, "，".join(messages))


# ---------------- 空调 ----------------
def set_ac(
    db: Session,
    vehicle_id: str,
    power: Any = None,
    temperature: Any = None,
    fan_level: Any = None,
    mode: Any = None,
) -> dict[str, Any]:
    """设置空调。**所有参数可选**，只改传进来的项。

    调温度 / 风量 / 模式时会自动把空调打开（符合真实用车直觉）。
    """
    row = get_or_create_controls(db, vehicle_id)
    changed: list[str] = []

    if power is not None:
        resolved = str(power).strip().lower()
        if resolved not in ("on", "off"):
            return _fail(f"空调开关必须是 on/off，收到：{power!r}")
        row.ac_power = resolved
        changed.append("已开启" if resolved == "on" else "已关闭")

    if temperature is not None:
        try:
            value = round(float(temperature), 1)
        except (TypeError, ValueError):
            return _fail(f"空调温度必须是数字，收到：{temperature!r}")
        if not AC_TEMPERATURE_MIN <= value <= AC_TEMPERATURE_MAX:
            return _fail(
                f"温度必须在 {AC_TEMPERATURE_MIN:.0f}~{AC_TEMPERATURE_MAX:.0f} ℃ 之间，收到：{value:g}"
            )
        row.ac_temperature = value
        row.ac_power = "on"
        changed.append(f"温度设为 {value:g} ℃")

    if fan_level is not None:
        try:
            level = int(fan_level)
        except (TypeError, ValueError):
            return _fail(f"风量必须是整数，收到：{fan_level!r}")
        if not AC_FAN_MIN <= level <= AC_FAN_MAX:
            return _fail(f"风量必须在 {AC_FAN_MIN}~{AC_FAN_MAX} 之间，收到：{level}")
        row.ac_fan_level = level
        if level > 0:
            row.ac_power = "on"
        changed.append("风量已关闭" if level == 0 else f"风量设为 {level} 档")

    if mode is not None:
        resolved = str(mode).strip().lower()
        if resolved not in AC_MODES:
            return _fail(f"空调模式必须是 {'/'.join(AC_MODES)} 之一，收到：{mode!r}")
        row.ac_mode = resolved
        row.ac_power = "on"
        changed.append(f"已切换为{AC_MODE_LABELS[resolved]}")

    if not changed:
        return _fail("没有指定任何要修改的空调设置（可传 power / temperature / fan_level / mode）")

    _commit(db, row)
    return _ok(row, "空调" + "，".join(changed))


def set_seat_ventilation(db: Session, vehicle_id: str, level: Any) -> dict[str, Any]:
    """前排座椅通风：0~3 档。"""
    try:
        resolved = int(level)
    except (TypeError, ValueError):
        return _fail(f"座椅通风档位必须是整数，收到：{level!r}")

    if not SEAT_VENTILATION_MIN <= resolved <= SEAT_VENTILATION_MAX:
        return _fail(f"座椅通风档位必须在 0~3 之间，收到：{resolved}")

    row = get_or_create_controls(db, vehicle_id)
    row.seat_ventilation = resolved
    _commit(db, row)

    message = "前排座椅通风已关闭" if resolved == 0 else f"前排座椅通风已设为 {resolved} 档"
    return _ok(row, message)


def set_air_circulation(db: Session, vehicle_id: str, mode: Any) -> dict[str, Any]:
    """空气循环：inner(内循环) / outer(外循环)。"""
    resolved = CIRCULATION_ALIASES.get(str(mode or "").strip().lower())
    if resolved is None:
        return _fail(f"循环模式必须是 inner/outer（内循环/外循环）之一，收到：{mode!r}")

    row = get_or_create_controls(db, vehicle_id)
    row.air_circulation = resolved
    _commit(db, row)

    return _ok(row, "已切换为内循环" if resolved == "inner" else "已切换为外循环")


# ---------------- 车身 ----------------
def set_body_control(db: Session, vehicle_id: str, item: Any, state: Any) -> dict[str, Any]:
    """车身控制：door_lock / trunk / charge_port / sunroof。"""
    name = str(item or "").strip().lower()
    if name not in BODY_STATES:
        return _fail(f"车身控制项必须是 {'/'.join(BODY_STATES)} 之一，收到：{item!r}")

    resolved = BODY_STATE_ALIASES.get(str(state or "").strip().lower())
    if resolved not in BODY_STATES[name]:
        return _fail(
            f"{BODY_LABELS[name]}的状态必须是 {'/'.join(BODY_STATES[name])} 之一，收到：{state!r}"
        )

    row = get_or_create_controls(db, vehicle_id)
    setattr(row, name, resolved)
    _commit(db, row)

    return _ok(row, BODY_MESSAGES[name][resolved])


# ---------------- REST 通用入口 ----------------
def apply_control(db: Session, vehicle_id: str, item: Any, value: Any) -> dict[str, Any]:
    """按字段名设置单个控制项，供 ``POST /vehicle/controls`` 使用。"""
    name = str(item or "").strip()

    if name == "seat_heating_rear":
        return set_seat_heating_rear(db, vehicle_id, value)
    if name == "headlight":
        return set_headlight(db, vehicle_id, value)
    if name == "interior_light":
        return set_interior_light(db, vehicle_id, value)
    if name == "interior_light_color":
        return set_interior_light(db, vehicle_id, color=value)
    if name in WINDOW_POSITIONS.values():
        # 允许按字段名直接设置单个车窗：window_fl = open
        position = next(p for p, f in WINDOW_POSITIONS.items() if f == name)
        return set_window(db, vehicle_id, position, value)

    # 空调：用关键字参数逐项映射
    if name in ("ac_power", "ac_temperature", "ac_fan_level", "ac_mode"):
        keyword = {
            "ac_power": "power",
            "ac_temperature": "temperature",
            "ac_fan_level": "fan_level",
            "ac_mode": "mode",
        }[name]
        return set_ac(db, vehicle_id, **{keyword: value})
    if name == "seat_ventilation":
        return set_seat_ventilation(db, vehicle_id, value)
    if name == "air_circulation":
        return set_air_circulation(db, vehicle_id, value)

    # 车身
    if name in BODY_STATES:
        return set_body_control(db, vehicle_id, name, value)

    return _fail(f"未知控制项：{item!r}，可选：{', '.join(CONTROL_ITEMS)}")
