"""POST /route —— 独立的路线规划接口。

与 ``/chat`` 的区别：这里**不经过大模型**，直接按目的地调用高德（或模拟数据），
适合前端「一键导航」这类确定性场景，延迟更低、结果更稳定。
"""

from __future__ import annotations

from fastapi import APIRouter, Depends, HTTPException
from pydantic import BaseModel, Field
from sqlalchemy.orm import Session

from database import get_db
from services import amap
from services.vehicles import get_vehicle

router = APIRouter(tags=["route"])


class RouteRequest(BaseModel):
    destination: str = Field(..., min_length=1, description="目的地名称或地址")
    vehicle_id: str | None = Field(default=None, description="出发车辆编号，默认 CAR001")


class RouteResponse(BaseModel):
    destination: str
    distance_km: float
    duration_min: int
    route: str
    source: str | None = Field(default=None, description="amap：真实高德数据；mock：内置模拟数据")
    resolved_via: str | None = Field(
        default=None, description="geocode：按地址解析；poi：先搜 POI 再规划"
    )
    origin: dict[str, float] | None = Field(default=None, description="起点经纬度 {lng, lat}")
    target: dict[str, float] | None = Field(default=None, description="终点经纬度 {lng, lat}")
    polyline: list[list[float]] = Field(
        default_factory=list, description="路线折线，[[lat, lng], ...]，供地图绘制"
    )


@router.post("/route", response_model=RouteResponse, summary="规划驾车路线")
async def create_route(
    payload: RouteRequest,
    db: Session = Depends(get_db),
) -> RouteResponse:
    vehicle = get_vehicle(db, payload.vehicle_id)
    if vehicle is None:
        raise HTTPException(status_code=404, detail="车辆数据为空，请先执行 python init_db.py")

    destination = payload.destination.strip()
    if not destination:
        raise HTTPException(status_code=422, detail="目的地不能为空")

    result = await amap.plan_route(
        destination=destination,
        origin=(vehicle.location_lng, vehicle.location_lat),
    )

    # 目的地解析不出来时如实报错，不要返回编造的距离
    if not result.get("ok", True):
        raise HTTPException(
            status_code=422,
            detail=result.get("error") or "无法规划这条路线",
        )

    return RouteResponse(
        destination=result["destination"],
        distance_km=result["distance_km"],
        duration_min=result["duration_min"],
        route=result["route"],
        source=result.get("source"),
        resolved_via=result.get("resolved_via"),
        origin=result.get("origin"),
        target=result.get("target"),
        polyline=result.get("polyline") or [],
    )
