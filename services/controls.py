"""车辆控制业务逻辑：参数校验 → 应用 → 落库。

被两处复用，保证行为一致：
- ``routers/controls.py``：REST 手动设置
- ``routers/chat.py``：大模型 Function Calling 触发的工具调用

所有状态均为模拟数据，不涉及任何真实硬件。
"""

from __future__ import annotations

import logging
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

# REST 允许直接设置的字段名
CONTROL_ITEMS: tuple[str, ...] = (
    "seat_heating_rear",
    *WINDOW_POSITIONS.values(),
    "headlight",
    "interior_light",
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


def set_interior_light(db: Session, vehicle_id: str, state: Any) -> dict[str, Any]:
    """控制内饰灯：on/off。"""
    resolved = str(state or "").strip().lower()
    if resolved not in INTERIOR_LIGHT_STATES:
        return _fail(f"内饰灯状态必须是 on/off 之一，收到：{state!r}")

    row = get_or_create_controls(db, vehicle_id)
    row.interior_light = resolved
    _commit(db, row)

    return _ok(row, "内饰灯已打开" if resolved == "on" else "内饰灯已关闭")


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
    if name in WINDOW_POSITIONS.values():
        # 允许按字段名直接设置单个车窗：window_fl = open
        position = next(p for p, f in WINDOW_POSITIONS.items() if f == name)
        return set_window(db, vehicle_id, position, value)

    return _fail(f"未知控制项：{item!r}，可选：{', '.join(CONTROL_ITEMS)}")
