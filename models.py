"""SQLAlchemy 数据模型：车辆状态、对话历史、用户偏好。"""

from __future__ import annotations

import json
from datetime import datetime
from typing import Any

from sqlalchemy import DateTime, Float, Integer, String, Text
from sqlalchemy.orm import Mapped, mapped_column

from database import Base


class VehicleStatus(Base):
    """车辆实时状态（模拟数据）。"""

    __tablename__ = "vehicle_status"

    id: Mapped[int] = mapped_column(Integer, primary_key=True, autoincrement=True)
    vehicle_id: Mapped[str] = mapped_column(String(32), unique=True, index=True)
    battery_percent: Mapped[int] = mapped_column(Integer, default=0)
    range_km: Mapped[int] = mapped_column(Integer, default=0)
    location_lat: Mapped[float] = mapped_column(Float, default=0.0)
    location_lng: Mapped[float] = mapped_column(Float, default=0.0)
    # 胎压以 JSON 字符串存储，例如 {"fl": 2.4, "fr": 2.4, "rl": 2.5, "rr": 2.5}
    tire_pressure: Mapped[str] = mapped_column(Text, default="{}")
    updated_at: Mapped[datetime] = mapped_column(
        DateTime, default=datetime.utcnow, onupdate=datetime.utcnow
    )

    @property
    def tire_pressure_dict(self) -> dict[str, Any]:
        try:
            data = json.loads(self.tire_pressure or "{}")
            return data if isinstance(data, dict) else {}
        except json.JSONDecodeError:
            return {}

    @property
    def location(self) -> dict[str, float]:
        return {"lat": self.location_lat, "lng": self.location_lng}

    def to_dict(self) -> dict[str, Any]:
        """转成对外 API 的响应结构。"""
        return {
            "vehicle_id": self.vehicle_id,
            "battery_percent": self.battery_percent,
            "range_km": self.range_km,
            "location": self.location,
            "tire_pressure": self.tire_pressure_dict,
            "updated_at": self.updated_at.isoformat() if self.updated_at else None,
        }


class ChatHistory(Base):
    """多轮对话历史。"""

    __tablename__ = "chat_history"

    id: Mapped[int] = mapped_column(Integer, primary_key=True, autoincrement=True)
    session_id: Mapped[str] = mapped_column(String(64), index=True)
    role: Mapped[str] = mapped_column(String(16))  # user / assistant
    content: Mapped[str] = mapped_column(Text, default="")
    created_at: Mapped[datetime] = mapped_column(DateTime, default=datetime.utcnow)

    def to_message(self) -> dict[str, str]:
        return {"role": self.role, "content": self.content or ""}


class UserPreference(Base):
    """用户偏好键值对。"""

    __tablename__ = "user_preferences"

    id: Mapped[int] = mapped_column(Integer, primary_key=True, autoincrement=True)
    user_id: Mapped[str] = mapped_column(String(64), index=True)
    key: Mapped[str] = mapped_column(String(64))
    value: Mapped[str] = mapped_column(Text, default="")


class VehicleControls(Base):
    """车辆控制状态（全部为模拟数据，不对应任何真实硬件）。"""

    __tablename__ = "vehicle_controls"

    # 车窗字段与对外 position 的映射
    WINDOW_FIELDS: dict[str, str] = {
        "fl": "window_fl",
        "fr": "window_fr",
        "rl": "window_rl",
        "rr": "window_rr",
    }

    id: Mapped[int] = mapped_column(Integer, primary_key=True, autoincrement=True)
    vehicle_id: Mapped[str] = mapped_column(String(32), unique=True, index=True)

    # 后排座椅加热档位：0=关闭，1~3 由低到高
    seat_heating_rear: Mapped[int] = mapped_column(Integer, default=0, nullable=False)

    # 四个车窗：open / closed / partial
    window_fl: Mapped[str] = mapped_column(String(16), default="closed", nullable=False)
    window_fr: Mapped[str] = mapped_column(String(16), default="closed", nullable=False)
    window_rl: Mapped[str] = mapped_column(String(16), default="closed", nullable=False)
    window_rr: Mapped[str] = mapped_column(String(16), default="closed", nullable=False)

    # 大灯：off / low / high / auto
    headlight: Mapped[str] = mapped_column(String(16), default="auto", nullable=False)
    # 内饰灯（氛围灯）：off / on
    interior_light: Mapped[str] = mapped_column(String(16), default="off", nullable=False)
    # 氛围灯颜色，十六进制 #rrggbb；默认暖黄，与改造前观感一致
    interior_light_color: Mapped[str] = mapped_column(
        String(9), default="#fcd34d", nullable=False
    )

    # ---------- 空调系统 ----------
    # 空调开关：on / off
    ac_power: Mapped[str] = mapped_column(String(8), default="off", nullable=False)
    # 设定温度：16.0 ~ 30.0 摄氏度
    ac_temperature: Mapped[float] = mapped_column(Float, default=24.0, nullable=False)
    # 风量：0(关) ~ 7
    ac_fan_level: Mapped[int] = mapped_column(Integer, default=3, nullable=False)
    # 模式：auto / cool / heat / fan
    ac_mode: Mapped[str] = mapped_column(String(8), default="auto", nullable=False)
    # 前排座椅通风：0 ~ 3
    seat_ventilation: Mapped[int] = mapped_column(Integer, default=0, nullable=False)
    # 空气循环：inner(内循环) / outer(外循环)
    air_circulation: Mapped[str] = mapped_column(String(8), default="outer", nullable=False)

    # ---------- 车身 ----------
    # 车门锁：locked / unlocked
    door_lock: Mapped[str] = mapped_column(String(12), default="locked", nullable=False)
    # 后备箱：open / closed
    trunk: Mapped[str] = mapped_column(String(8), default="closed", nullable=False)
    # 充电口盖：open / closed
    charge_port: Mapped[str] = mapped_column(String(8), default="closed", nullable=False)
    # 天窗：open / closed / partial
    sunroof: Mapped[str] = mapped_column(String(10), default="closed", nullable=False)

    updated_at: Mapped[datetime] = mapped_column(
        DateTime, default=datetime.utcnow, onupdate=datetime.utcnow
    )

    @property
    def windows(self) -> dict[str, str]:
        return {
            position: getattr(self, field)
            for position, field in self.WINDOW_FIELDS.items()
        }

    def to_dict(self) -> dict[str, Any]:
        """转成对外 API / 工具返回的结构。"""
        return {
            "vehicle_id": self.vehicle_id,
            "seat_heating_rear": self.seat_heating_rear,
            "windows": self.windows,
            "headlight": self.headlight,
            "interior_light": self.interior_light,
            "interior_light_color": self.interior_light_color,
            "climate": {
                "power": self.ac_power,
                "temperature": self.ac_temperature,
                "fan_level": self.ac_fan_level,
                "mode": self.ac_mode,
                "seat_ventilation": self.seat_ventilation,
                "circulation": self.air_circulation,
            },
            "body": {
                "door_lock": self.door_lock,
                "trunk": self.trunk,
                "charge_port": self.charge_port,
                "sunroof": self.sunroof,
            },
            "updated_at": self.updated_at.isoformat() if self.updated_at else None,
        }
