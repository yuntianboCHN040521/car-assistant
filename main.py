"""智能座舱助手（Web 模拟版）—— FastAPI 应用入口。

启动步骤：
    cd car_assistant
    pip install -r requirements.txt
    python init_db.py                 # 建表 + 写入 3 辆上海模拟车辆
    uvicorn main:app --reload --port 8000
然后浏览器打开 http://127.0.0.1:8000
"""

from __future__ import annotations

import logging
from contextlib import asynccontextmanager

from fastapi import FastAPI
from fastapi.middleware.cors import CORSMiddleware
from fastapi.responses import FileResponse
from fastapi.staticfiles import StaticFiles

from config import AMAP_API_KEY, BASE_DIR, DEEPSEEK_MODEL, LLM_ENABLED
from database import init_db
from routers import chat, controls, preferences, route, vehicle

logging.basicConfig(
    level=logging.INFO,
    format="%(asctime)s | %(levelname)-7s | %(name)s | %(message)s",
)
logger = logging.getLogger("car_assistant")

STATIC_DIR = BASE_DIR / "static"


@asynccontextmanager
async def lifespan(app: FastAPI):
    """启动时确保表结构存在，并打印当前能力开关。"""
    init_db()
    logger.info("大模型：%s", f"DeepSeek（{DEEPSEEK_MODEL}）" if LLM_ENABLED else "未配置 Key，使用本地规则引擎")
    logger.info("地图：%s", "高德 Web API" if AMAP_API_KEY else "未配置 Key，使用内置模拟数据")
    logger.info("静态页面：%s", STATIC_DIR / "index.html")
    yield
    logger.info("智能座舱助手已停止")


app = FastAPI(
    title="智能座舱助手（Web 模拟版）",
    description=(
        "在浏览器里模拟车载语音助手：支持多轮对话、车辆状态查询与地图路线规划。\n\n"
        "- `POST /chat` 对话入口（DeepSeek Function Calling）\n"
        "- `GET /vehicle/status` 车辆实时状态\n"
        "- `POST /route` 路线规划\n"
    ),
    version="1.0.0",
    lifespan=lifespan,
)

app.add_middleware(
    CORSMiddleware,
    allow_origins=["*"],
    allow_credentials=True,
    allow_methods=["*"],
    allow_headers=["*"],
)

app.include_router(chat.router)
app.include_router(vehicle.router)
app.include_router(controls.router)
app.include_router(route.router)
app.include_router(preferences.router)

if STATIC_DIR.is_dir():
    app.mount("/static", StaticFiles(directory=STATIC_DIR), name="static")


@app.get("/", include_in_schema=False)
async def index() -> FileResponse:
    """返回前端单页应用。"""
    return FileResponse(STATIC_DIR / "index.html")


@app.get("/health", tags=["system"], summary="健康检查")
async def health() -> dict[str, str]:
    return {
        "status": "ok",
        "llm": "deepseek" if LLM_ENABLED else "local-rules",
        "map": "amap" if AMAP_API_KEY else "mock",
    }


if __name__ == "__main__":
    import uvicorn

    uvicorn.run("main:app", host="127.0.0.1", port=8000, reload=False)
