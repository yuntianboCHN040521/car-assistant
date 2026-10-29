#!/usr/bin/env bash
# 智能座舱助手 一键启动（macOS / Linux）
set -e
cd "$(dirname "$0")"

echo "=================================================="
echo "        智能座舱助手  Web 模拟版"
echo "=================================================="
echo

# ---------- 1/5 检测 Python ----------
PYCMD=""
for candidate in python3 python; do
    if command -v "$candidate" >/dev/null 2>&1; then
        PYCMD="$candidate"
        break
    fi
done
if [ -z "$PYCMD" ]; then
    echo "[错误] 没有检测到 Python。"
    echo
    echo "  请先安装 Python 3.10 或更高版本：https://www.python.org/downloads/"
    echo
    exit 1
fi
echo "[1/5] 检测到 $("$PYCMD" --version 2>&1)"

# ---------- 2/5 虚拟环境 ----------
if [ -x "venv/bin/python" ]; then
    echo "[2/5] 虚拟环境已存在"
else
    echo "[2/5] 首次运行，正在创建虚拟环境..."
    "$PYCMD" -m venv venv
fi

# ---------- 3/5 依赖 ----------
if venv/bin/python -c "import fastapi,uvicorn,sqlalchemy,httpx,dotenv" >/dev/null 2>&1; then
    echo "[3/5] 依赖已就绪"
else
    echo "[3/5] 正在安装依赖（首次约 1 分钟，请稍候）..."
    venv/bin/python -m pip install --upgrade pip --quiet
    venv/bin/python -m pip install -r requirements.txt --quiet
fi

# ---------- 4/5 配置与数据库 ----------
if [ -f ".env" ]; then
    echo "[4/5] 配置已存在"
else
    cp .env.example .env
    echo "[4/5] 已生成 .env"
    echo "      （未填写 API Key，将以离线演示模式运行：规则引擎 + 模拟地图数据）"
fi
[ -f car_assistant.db ] || venv/bin/python init_db.py >/dev/null 2>&1

# ---------- 5/5 启动 ----------
echo "[5/5] 启动服务..."
echo
echo "  访问地址:  http://localhost:8000"
echo "  接口文档:  http://localhost:8000/docs"
echo
echo "  浏览器将在 4 秒后自动打开；按 Ctrl+C 停止服务。"
echo "=================================================="
echo

(
    sleep 4
    if command -v open >/dev/null 2>&1; then open http://localhost:8000
    elif command -v xdg-open >/dev/null 2>&1; then xdg-open http://localhost:8000
    fi
) &

exec venv/bin/python -m uvicorn main:app --host 127.0.0.1 --port 8000
