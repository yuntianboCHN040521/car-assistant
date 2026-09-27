"""初始化数据库：建表 + 写入模拟数据。

用法：
    python init_db.py          # 幂等，可重复执行
"""

from __future__ import annotations

import json
from datetime import datetime, timedelta

from database import SessionLocal, init_db
from models import UserPreference, VehicleControls, VehicleStatus

# 3 辆位于上海市中心（约 31.23, 121.47）附近的模拟车辆
VEHICLES: list[dict] = [
    {
        "vehicle_id": "CAR001",
        "battery_percent": 78,
        "range_km": 320,
        "location_lat": 31.2304,
        "location_lng": 121.4737,
        "tire_pressure": {"fl": 2.4, "fr": 2.4, "rl": 2.5, "rr": 2.5},
    },
    {
        "vehicle_id": "CAR002",
        "battery_percent": 42,
        "range_km": 168,
        "location_lat": 31.2380,
        "location_lng": 121.4805,
        "tire_pressure": {"fl": 2.2, "fr": 2.3, "rl": 2.4, "rr": 2.4},
    },
    {
        "vehicle_id": "CAR003",
        "battery_percent": 91,
        "range_km": 372,
        "location_lat": 31.2245,
        "location_lng": 121.4690,
        "tire_pressure": {"fl": 2.5, "fr": 2.5, "rl": 2.5, "rr": 2.5},
    },
]

# 车辆控制默认状态（vehicle_controls 表）
# 后排加热 0 档、车窗全关、大灯 auto、内饰灯 off
DEFAULT_CONTROLS: dict[str, object] = {
    "seat_heating_rear": 0,
    "window_fl": "closed",
    "window_fr": "closed",
    "window_rl": "closed",
    "window_rr": "closed",
    "headlight": "auto",
    "interior_light": "off",
}

# 用户偏好（user_preferences 表的示范数据）
PREFERENCES: list[tuple[str, str, str]] = [
    ("U001", "charging_brand", "国家电网"),
    ("U001", "home_address", "上海市黄浦区人民大道 200 号"),
    ("U001", "voice_style", "简洁"),
    ("U001", "avoid_congestion", "true"),
]


def seed() -> None:
    """写入 / 更新模拟数据。"""
    init_db()
    db = SessionLocal()
    try:
        now = datetime.utcnow()
        for item in VEHICLES:
            payload = dict(item)
            payload["tire_pressure"] = json.dumps(payload["tire_pressure"], ensure_ascii=False)
            vehicle = (
                db.query(VehicleStatus)
                .filter(VehicleStatus.vehicle_id == payload["vehicle_id"])
                .one_or_none()
            )
            if vehicle is None:
                vehicle = VehicleStatus(**payload, updated_at=now)
                db.add(vehicle)
            else:
                for field, value in payload.items():
                    setattr(vehicle, field, value)
                vehicle.updated_at = now - timedelta(minutes=3)

        # 车辆控制：每辆车一份默认状态（CAR001 为题目要求的默认值）
        for item in VEHICLES:
            vid = str(item["vehicle_id"])
            controls = (
                db.query(VehicleControls)
                .filter(VehicleControls.vehicle_id == vid)
                .one_or_none()
            )
            if controls is None:
                controls = VehicleControls(vehicle_id=vid, **DEFAULT_CONTROLS)
                db.add(controls)
            else:
                # 已存在则只在字段为空时补默认值，避免覆盖用户/演示已改动过的状态
                for field, value in DEFAULT_CONTROLS.items():
                    if getattr(controls, field) in (None, ""):
                        setattr(controls, field, value)

        for user_id, key, value in PREFERENCES:
            pref = (
                db.query(UserPreference)
                .filter(UserPreference.user_id == user_id, UserPreference.key == key)
                .one_or_none()
            )
            if pref is None:
                db.add(UserPreference(user_id=user_id, key=key, value=value))
            else:
                pref.value = value

        db.commit()

        total = db.query(VehicleStatus).count()
        print(f"[init_db] 初始化完成：{total} 条车辆数据，{len(PREFERENCES)} 条用户偏好。")
        for vehicle in db.query(VehicleStatus).all():
            print(
                f"  - {vehicle.vehicle_id}: 电量 {vehicle.battery_percent}% / "
                f"续航 {vehicle.range_km}km / ({vehicle.location_lat}, {vehicle.location_lng})"
            )

        print("[init_db] 车辆控制默认状态：")
        for controls in db.query(VehicleControls).order_by(VehicleControls.id).all():
            print(
                f"  - {controls.vehicle_id}: 后排加热 {controls.seat_heating_rear} 档 / "
                f"车窗 {controls.window_fl},{controls.window_fr},{controls.window_rl},{controls.window_rr} / "
                f"大灯 {controls.headlight} / 内饰灯 {controls.interior_light}"
            )
    finally:
        db.close()


if __name__ == "__main__":
    seed()
