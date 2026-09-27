"""车辆控制接口（全部为模拟数据）。

- ``GET  /vehicle/controls``  读取当前控制状态
- ``POST /vehicle/controls``  手动设置某个控制项
"""

from __future__ import annotations

from typing import Any

from fastapi import APIRouter, Depends, HTTPException, Query
from pydantic import BaseModel, Field
from sqlalchemy.orm import Session

from database import get_db
from services import controls as controls_service
from services.vehicles import get_vehicle

router = APIRouter(prefix="/vehicle", tags=["controls"])


class ControlUpdateRequest(BaseModel):
    """手动设置单个控制项。"""

    item: str = Field(
        ...,
        description=(
            "控制项名称：seat_heating_rear / window_fl / window_fr / window_rl / window_rr "
            "/ headlight / interior_light"
        ),
        examples=["seat_heating_rear"],
    )
    value: int | str = Field(
        ...,
        description=(
            "控制值：seat_heating_rear 取 0~3；车窗取 open/close/partial；"
            "headlight 取 off/low/high/auto；interior_light 取 on/off"
        ),
        examples=[2],
    )
    vehicle_id: str | None = Field(default=None, description="车辆编号，默认 CAR001")


class ControlUpdateResponse(BaseModel):
    ok: bool
    message: str | None = None
    error: str | None = None
    controls: dict[str, Any] | None = None


@router.get("/controls", summary="读取车辆控制状态")
def read_controls(
    vehicle_id: str | None = Query(default=None, description="车辆编号，默认 CAR001"),
    db: Session = Depends(get_db),
) -> dict[str, Any]:
    vehicle = get_vehicle(db, vehicle_id)
    if vehicle is None:
        raise HTTPException(status_code=404, detail="车辆数据为空，请先执行 python init_db.py")
    return controls_service.snapshot(db, vehicle.vehicle_id)


@router.post("/controls", response_model=ControlUpdateResponse, summary="手动设置某个控制项")
def update_controls(
    payload: ControlUpdateRequest,
    db: Session = Depends(get_db),
) -> ControlUpdateResponse:
    vehicle = get_vehicle(db, payload.vehicle_id)
    if vehicle is None:
        raise HTTPException(status_code=404, detail="车辆数据为空，请先执行 python init_db.py")

    result = controls_service.apply_control(
        db, vehicle.vehicle_id, payload.item, payload.value
    )

    # 参数非法属于客户端错误，返回 400 而不是静默成功
    if not result.get("ok"):
        raise HTTPException(status_code=400, detail=result.get("error") or "设置失败")

    return ControlUpdateResponse(**result)
