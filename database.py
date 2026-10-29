"""SQLite 连接与会话管理。"""

from __future__ import annotations

import logging
from collections.abc import Iterator

from sqlalchemy import create_engine
from sqlalchemy.orm import DeclarativeBase, Session, sessionmaker

from config import DATABASE_URL

logger = logging.getLogger(__name__)

# SQLite 在多线程（FastAPI 线程池）下需要放开 check_same_thread
_connect_args = {"check_same_thread": False} if DATABASE_URL.startswith("sqlite") else {}

engine = create_engine(DATABASE_URL, connect_args=_connect_args, future=True)

SessionLocal = sessionmaker(
    bind=engine,
    autoflush=False,
    autocommit=False,
    expire_on_commit=False,
)


class Base(DeclarativeBase):
    """所有 ORM 模型的基类。"""


def get_db() -> Iterator[Session]:
    """FastAPI 依赖：每个请求一个会话，请求结束自动关闭。"""
    db = SessionLocal()
    try:
        yield db
    finally:
        db.close()


def init_db() -> list[str]:
    """按模型定义建表（已存在则跳过），并补齐新增列。

    :return: 本次迁移新增的列名列表（无变化时为空列表）。
    """
    import models  # noqa: F401  —— 触发模型注册

    Base.metadata.create_all(bind=engine)
    return migrate_schema()


# 新增列的集中登记处：{表名: {列名: 建列 DDL}}
# 每次给模型加字段时，在这里补一行，旧库就能平滑升级
_PLANNED_COLUMNS: dict[str, dict[str, str]] = {
    "vehicle_controls": {
        "ac_power": "VARCHAR(8) NOT NULL DEFAULT 'off'",
        "ac_temperature": "FLOAT NOT NULL DEFAULT 24.0",
        "ac_fan_level": "INTEGER NOT NULL DEFAULT 3",
        "ac_mode": "VARCHAR(8) NOT NULL DEFAULT 'auto'",
        "seat_ventilation": "INTEGER NOT NULL DEFAULT 0",
        "air_circulation": "VARCHAR(8) NOT NULL DEFAULT 'outer'",
        "door_lock": "VARCHAR(12) NOT NULL DEFAULT 'locked'",
        "trunk": "VARCHAR(8) NOT NULL DEFAULT 'closed'",
        "charge_port": "VARCHAR(8) NOT NULL DEFAULT 'closed'",
        "sunroof": "VARCHAR(10) NOT NULL DEFAULT 'closed'",
        "interior_light_color": "VARCHAR(9) NOT NULL DEFAULT '#fcd34d'",
    },
}


def migrate_schema() -> list[str]:
    """轻量迁移：给已存在的表补上缺失的列（幂等，不丢数据）。

    ``Base.metadata.create_all`` 只建表、不改表，所以旧数据库升级后会缺列。
    这里用 PRAGMA 读出实际列，缺什么就 ``ALTER TABLE ADD COLUMN`` 补什么。

    :return: 本次实际新增的列名列表。
    """
    from sqlalchemy import inspect, text

    inspector = inspect(engine)
    tables = set(inspector.get_table_names())
    added: list[str] = []

    with engine.begin() as conn:
        for table, columns in _PLANNED_COLUMNS.items():
            if table not in tables:
                continue
            existing = {column["name"] for column in inspector.get_columns(table)}
            for name, ddl in columns.items():
                if name not in existing:
                    conn.execute(text(f"ALTER TABLE {table} ADD COLUMN {name} {ddl}"))
                    added.append(f"{table}.{name}")

    if added:
        logger.info("数据库迁移：新增 %d 列 -> %s", len(added), ", ".join(added))
    return added
