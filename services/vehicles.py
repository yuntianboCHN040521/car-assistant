"""车辆相关的数据访问辅助（供各路由复用）。"""

from __future__ import annotations

from sqlalchemy.orm import Session

from config import DEFAULT_VEHICLE_ID
from models import UserPreference, VehicleStatus


def get_vehicle(db: Session, vehicle_id: str | None = None) -> VehicleStatus | None:
    """按编号取车辆；编号缺失或不存在时回退到任意一辆，避免演示时全盘失败。"""
    wanted = (vehicle_id or DEFAULT_VEHICLE_ID).strip() or DEFAULT_VEHICLE_ID
    vehicle = (
        db.query(VehicleStatus).filter(VehicleStatus.vehicle_id == wanted).one_or_none()
    )
    if vehicle is None:
        vehicle = db.query(VehicleStatus).order_by(VehicleStatus.id).first()
    return vehicle


def get_preferences(db: Session, user_id: str | None) -> dict[str, str]:
    """读取用户偏好，用于注入系统提示词做个性化。"""
    if not user_id:
        return {}
    rows = (
        db.query(UserPreference).filter(UserPreference.user_id == user_id).all()
    )
    return {row.key: row.value for row in rows}
