@echo off
setlocal
title 智能座舱助手 - 一键启动（关闭本窗口即停止服务）
cd /d "%~dp0"

echo ==================================================
echo         智能座舱助手  Web 模拟版
echo ==================================================
echo.

REM ---------- 1/5 检测 Python ----------
set "PYCMD="
where python >nul 2>nul
if not errorlevel 1 set "PYCMD=python"
if not defined PYCMD (
    where py >nul 2>nul
    if not errorlevel 1 set "PYCMD=py -3"
)
if not defined PYCMD goto :nopython

for /f "delims=" %%v in ('%PYCMD% --version 2^>^&1') do set "PYVER=%%v"
echo [1/5] 检测到 %PYVER%
goto :mkvenv

:nopython
echo [错误] 没有检测到 Python。
echo.
echo   请先安装 Python 3.10 或更高版本：
echo     https://www.python.org/downloads/
echo.
echo   安装时请务必勾选 "Add Python to PATH"，然后重新双击本文件。
echo.
pause
exit /b 1

:mkvenv
REM ---------- 2/5 虚拟环境 ----------
if exist "venv\Scripts\python.exe" (
    echo [2/5] 虚拟环境已存在
    goto :deps
)
echo [2/5] 首次运行，正在创建虚拟环境...
%PYCMD% -m venv venv
if errorlevel 1 (
    echo [错误] 创建虚拟环境失败。
    pause
    exit /b 1
)

:deps
REM ---------- 3/5 依赖 ----------
"venv\Scripts\python.exe" -c "import fastapi,uvicorn,sqlalchemy,httpx,dotenv" >nul 2>nul
if not errorlevel 1 (
    echo [3/5] 依赖已就绪
    goto :config
)
echo [3/5] 正在安装依赖（首次约 1 分钟，请稍候）...
"venv\Scripts\python.exe" -m pip install --upgrade pip --quiet
"venv\Scripts\python.exe" -m pip install -r requirements.txt --quiet
if errorlevel 1 (
    echo [错误] 依赖安装失败，请检查网络后重试。
    pause
    exit /b 1
)

:config
REM ---------- 4/5 配置与数据库 ----------
if exist ".env" (
    echo [4/5] 配置已存在
) else (
    copy ".env.example" ".env" >nul 2>nul
    echo [4/5] 已生成 .env
    echo       ^(未填写 API Key，将以离线演示模式运行：规则引擎 + 模拟地图数据^)
)
if not exist "car_assistant.db" "venv\Scripts\python.exe" init_db.py >nul 2>nul

REM ---------- 5/5 启动 ----------
echo [5/5] 启动服务...
echo.
echo   访问地址:  http://localhost:8000
echo   接口文档:  http://localhost:8000/docs
echo.
echo   浏览器将在 4 秒后自动打开；关闭本窗口即停止服务。
echo ==================================================
echo.

start "" /min cmd /c "timeout /t 4 >nul & start http://localhost:8000"
"venv\Scripts\python.exe" -m uvicorn main:app --host 127.0.0.1 --port 8000

echo.
echo 服务已停止。
pause
