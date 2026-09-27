"""车辆状态相关接口。"""

from __future__ import annotations

from typing import Any

from fastapi import APIRouter, Depends, HTTPException, Query
from pydantic import BaseModel, Field
from sqlalchemy.orm import Session

from database import get_db
from models import VehicleStatus
from services.vehicles import get_vehicle

router = APIRouter(prefix="/vehicle", tags=["vehicle"])


class VehicleSummary(BaseModel):
    vehicle_id: str
    battery_percent: int
    range_km: int
    location: dict[str, float]


class SimulateRequest(BaseModel):
    vehicle_id: str | None = Field(default=None, description="车辆编号，默认 CAR001")
    battery_percent: int | None = Field(default=None, ge=0, le=100, description="直接设置电量")
    delta: int | None = Field(default=None, description="电量增量，例如 -15 表示消耗 15%")


@router.get("/status", summary="获取车辆实时状态")
def read_vehicle_status(
    vehicle_id: str | None = Query(default=None, description="车辆编号，默认 CAR001"),
    db: Session = Depends(get_db),
) -> dict[str, Any]:
    vehicle = get_vehicle(db, vehicle_id)
    if vehicle is None:
        raise HTTPException(status_code=404, detail="车辆数据为空，请先执行 python init_db.py")
    return vehicle.to_dict()


@router.get("/list", response_model=list[VehicleSummary], summary="列出全部模拟车辆")
def list_vehicles(db: Session = Depends(get_db)) -> list[VehicleSummary]:
    vehicles = db.query(VehicleStatus).order_by(VehicleStatus.id).all()
    return [
        VehicleSummary(
            vehicle_id=item.vehicle_id,
            battery_percent=item.battery_percent,
            range_km=item.range_km,
            location=item.location,
        )
        for item in vehicles
    ]


@router.post("/simulate", summary="模拟电量变化（便于演示）")
def simulate(
    payload: SimulateRequest,
    db: Session = Depends(get_db),
) -> dict[str, Any]:
    vehicle = get_vehicle(db, payload.vehicle_id)
    if vehicle is None:
        raise HTTPException(status_code=404, detail="车辆数据为空，请先执行 python init_db.py")

    if payload.battery_percent is not None:
        vehicle.battery_percent = payload.battery_percent
    elif payload.delta is not None:
        vehicle.battery_percent = max(0, min(100, vehicle.battery_percent + payload.delta))

    # 电量与续航按固定比例换算（模拟满电 410km）
    vehicle.range_km = round(vehicle.battery_percent * 4.1)
    db.commit()
    db.refresh(vehicle)
    return {"ok": True, "vehicle": vehicle.to_dict()}
