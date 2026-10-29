"""POST /chat —— 智能座舱对话主入口。

一次请求的完整链路：
1. 用户消息落库 ``chat_history``
2. 取最近 ``HISTORY_LIMIT`` 条历史，拼成 messages
3. 注入车辆档案 + 用户偏好到 system 提示词
4. 交给 DeepSeek（Function Calling 循环）或本地规则引擎
5. 助手回复落库并返回
"""

from __future__ import annotations

import logging
from typing import Any

from fastapi import APIRouter, Depends, HTTPException, Query
from pydantic import BaseModel, Field
from sqlalchemy.orm import Session

from config import DEFAULT_POI_RADIUS, HISTORY_LIMIT
from database import get_db
from models import ChatHistory, VehicleStatus
from services import amap, controls as controls_service
from services.deepseek import SYSTEM_PROMPT, run_conversation
from services.vehicles import get_preferences, get_vehicle

logger = logging.getLogger(__name__)

router = APIRouter(prefix="/chat", tags=["chat"])


# --------------------------------------------------------------------------
# 请求 / 响应模型
# --------------------------------------------------------------------------
class ChatRequest(BaseModel):
    session_id: str = Field(default="default", description="会话 ID，用于隔离多轮上下文")
    message: str = Field(..., min_length=1, description="用户消息内容")
    vehicle_id: str | None = Field(default=None, description="车辆编号，默认 CAR001")
    user_id: str | None = Field(default=None, description="用户 ID，用于读取个性化偏好")


class ToolTrace(BaseModel):
    tool: str
    arguments: dict[str, Any] = Field(default_factory=dict)
    result: dict[str, Any] = Field(default_factory=dict)


class ChatResponse(BaseModel):
    reply: str
    session_id: str
    engine: str = Field(description="deepseek：真实大模型；local：本地规则引擎")
    trace: list[ToolTrace] = Field(default_factory=list, description="本轮工具调用轨迹")


class HistoryMessage(BaseModel):
    id: int
    role: str
    content: str
    created_at: str


# --------------------------------------------------------------------------
# 内部工具
# --------------------------------------------------------------------------
def _build_system_prompt(vehicle: VehicleStatus, preferences: dict[str, str]) -> str:
    """把车辆身份与用户偏好注入系统提示词。

    注意：**电量、续航、胎压等实时数据故意不注入**。
    早期版本把它们写进提示词后，模型会直接照抄、跳过 get_vehicle_status 工具，
    导致 Function Calling 形同虚设；而且一旦状态变化就会出现陈旧的数字。
    """
    lines = [
        SYSTEM_PROMPT,
        "",
        "【当前车辆档案】",
        f"- 车辆编号：{vehicle.vehicle_id}",
        f"- 所在位置：上海市中心附近（纬度 {vehicle.location_lat}，经度 {vehicle.location_lng}）",
        "- 电量、续航里程、胎压等实时数据必须调用 get_vehicle_status 工具查询，禁止凭记忆回答。",
    ]
    if preferences:
        lines.append("")
        lines.append("【用户偏好】")
        lines.extend(f"- {key}：{value}" for key, value in preferences.items())
    return "\n".join(lines)


# --------------------------------------------------------------------------
# 接口
# --------------------------------------------------------------------------
@router.post("", response_model=ChatResponse, summary="与座舱助手对话")
async def chat(payload: ChatRequest, db: Session = Depends(get_db)) -> ChatResponse:
    vehicle = get_vehicle(db, payload.vehicle_id)
    if vehicle is None:
        raise HTTPException(status_code=404, detail="车辆数据为空，请先执行 python init_db.py")

    message = payload.message.strip()
    if not message:
        raise HTTPException(status_code=422, detail="消息不能为空")

    # 1) 用户消息落库
    db.add(ChatHistory(session_id=payload.session_id, role="user", content=message))
    db.commit()

    # 2) 取最近 N 条历史（倒序取再翻正，保证时间顺序）
    rows = (
        db.query(ChatHistory)
        .filter(ChatHistory.session_id == payload.session_id)
        .order_by(ChatHistory.id.desc())
        .limit(HISTORY_LIMIT)
        .all()
    )
    history = [row.to_message() for row in reversed(rows)]

    # 3) 拼 messages
    preferences = get_preferences(db, payload.user_id or "U001")
    messages: list[dict[str, Any]] = [
        {"role": "system", "content": _build_system_prompt(vehicle, preferences)},
        *history,
    ]

    # 4) 工具执行器：把「模型/规则引擎的工具调用」翻译成真实的数据库查询与高德请求
    origin = (vehicle.location_lng, vehicle.location_lat)

    async def execute_tool(name: str, arguments: dict[str, Any]) -> dict[str, Any]:
        if name == "get_vehicle_status":
            # 每次重新查库，保证拿到最新状态
            fresh = get_vehicle(db, vehicle.vehicle_id) or vehicle
            return fresh.to_dict()

        if name == "search_poi":
            keyword = str(arguments.get("keyword") or "充电桩")
            try:
                radius = int(arguments.get("radius") or DEFAULT_POI_RADIUS)
            except (TypeError, ValueError):
                radius = DEFAULT_POI_RADIUS
            return await amap.search_poi(keyword=keyword, radius=radius, location=origin)

        if name == "plan_route":
            destination = str(arguments.get("destination") or "").strip()
            if not destination:
                return {"error": "缺少目的地参数"}
            return await amap.plan_route(destination=destination, origin=origin)

        # ---------- 车辆控制类工具（全部为模拟数据） ----------
        if name == "get_vehicle_controls":
            return controls_service.snapshot(db, vehicle.vehicle_id)

        if name == "set_seat_heating_rear":
            return controls_service.set_seat_heating_rear(
                db, vehicle.vehicle_id, arguments.get("level")
            )

        if name == "set_window":
            return controls_service.set_window(
                db,
                vehicle.vehicle_id,
                arguments.get("position"),
                arguments.get("state"),
            )

        if name == "set_headlight":
            return controls_service.set_headlight(
                db, vehicle.vehicle_id, arguments.get("state")
            )

        if name == "set_interior_light":
            return controls_service.set_interior_light(
                db,
                vehicle.vehicle_id,
                state=arguments.get("state"),
                color=arguments.get("color"),
            )

        # ---------- 空调与车身 ----------
        if name == "set_ac":
            return controls_service.set_ac(
                db,
                vehicle.vehicle_id,
                power=arguments.get("power"),
                temperature=arguments.get("temperature"),
                fan_level=arguments.get("fan_level"),
                mode=arguments.get("mode"),
            )

        if name == "set_seat_ventilation":
            return controls_service.set_seat_ventilation(
                db, vehicle.vehicle_id, arguments.get("level")
            )

        if name == "set_air_circulation":
            return controls_service.set_air_circulation(
                db, vehicle.vehicle_id, arguments.get("mode")
            )

        if name == "set_body_control":
            return controls_service.set_body_control(
                db,
                vehicle.vehicle_id,
                arguments.get("item"),
                arguments.get("state"),
            )

        # ---------- 沿途搜索 ----------
        if name == "search_along_route":
            destination = str(arguments.get("destination") or "").strip()
            keyword = str(arguments.get("keyword") or "").strip()
            if not destination or not keyword:
                return {"error": "沿途搜索需要同时提供目的地和关键词"}
            return await amap.search_along_route(
                destination=destination, keyword=keyword, origin=origin
            )

        logger.warning("未知工具调用: %s", name)
        return {"error": f"未知工具: {name}"}

    # 5) 生成回复
    outcome = await run_conversation(messages, execute_tool)
    reply = outcome["reply"]

    # 6) 助手回复落库
    db.add(ChatHistory(session_id=payload.session_id, role="assistant", content=reply))
    db.commit()

    return ChatResponse(
        reply=reply,
        session_id=payload.session_id,
        engine=outcome.get("engine", "deepseek"),
        trace=outcome.get("trace", []),
    )


@router.get("/history", response_model=list[HistoryMessage], summary="读取会话历史")
def read_history(
    session_id: str = Query(default="default"),
    limit: int = Query(default=50, ge=1, le=200),
    db: Session = Depends(get_db),
) -> list[HistoryMessage]:
    rows = (
        db.query(ChatHistory)
        .filter(ChatHistory.session_id == session_id)
        .order_by(ChatHistory.id.desc())
        .limit(limit)
        .all()
    )
    return [
        HistoryMessage(
            id=row.id,
            role=row.role,
            content=row.content or "",
            created_at=row.created_at.isoformat() if row.created_at else "",
        )
        for row in reversed(rows)
    ]


@router.delete("/history", summary="清空会话历史")
def clear_history(
    session_id: str = Query(default="default"),
    db: Session = Depends(get_db),
) -> dict[str, Any]:
    deleted = (
        db.query(ChatHistory).filter(ChatHistory.session_id == session_id).delete()
    )
    db.commit()
    return {"session_id": session_id, "deleted": deleted}
