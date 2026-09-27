"""集中式配置：从环境变量 / .env 读取。

所有可调参数都通过环境变量覆盖，方便在不同环境部署。
"""

from __future__ import annotations

import os
from pathlib import Path

from dotenv import load_dotenv

BASE_DIR = Path(__file__).resolve().parent

# 优先加载项目根目录下的 .env（存在才加载，缺失不报错）
load_dotenv(BASE_DIR / ".env")


def _env(name: str, default: str = "") -> str:
    return (os.getenv(name) or default).strip()


# ---------- DeepSeek ----------
DEEPSEEK_API_KEY: str = _env("DEEPSEEK_API_KEY")
DEEPSEEK_BASE_URL: str = _env("DEEPSEEK_BASE_URL", "https://api.deepseek.com").rstrip("/")
DEEPSEEK_MODEL: str = _env("DEEPSEEK_MODEL", "deepseek-chat")

# ---------- 高德地图 ----------
AMAP_API_KEY: str = _env("AMAP_API_KEY")

# ---------- 数据库 ----------
DATABASE_URL: str = _env("DATABASE_URL", f"sqlite:///{BASE_DIR / 'car_assistant.db'}")

# ---------- 业务参数 ----------
DEFAULT_VEHICLE_ID: str = _env("DEFAULT_VEHICLE_ID", "CAR001")
# 送入 DeepSeek 的历史消息条数（不含本轮）
HISTORY_LIMIT: int = int(_env("HISTORY_LIMIT", "10"))
# 单次请求内最多允许的工具调用轮次，防止死循环
MAX_TOOL_ROUNDS: int = int(_env("MAX_TOOL_ROUNDS", "4"))
# POI 默认搜索半径（米）
DEFAULT_POI_RADIUS: int = int(_env("DEFAULT_POI_RADIUS", "3000"))
# 外部 HTTP 超时（秒）
HTTP_TIMEOUT: float = float(_env("HTTP_TIMEOUT", "30"))

# 是否具备真实的大模型能力
LLM_ENABLED: bool = bool(DEEPSEEK_API_KEY)
