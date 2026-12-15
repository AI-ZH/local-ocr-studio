@echo off
REM Local OCR Studio 一键启动（Windows）
setlocal
chcp 65001 >nul
cd /d "%~dp0.."

if not exist ".venv" (
  echo 首次运行：创建虚拟环境并安装依赖，需要一次联网，请稍候...
  python -m venv .venv || goto :err
  .venv\Scripts\python.exe -m pip install --upgrade pip
  .venv\Scripts\pip.exe install -r requirements.txt || goto :err
)

start "" http://127.0.0.1:8765
.venv\Scripts\python.exe -m ocrstudio serve --port 8765
goto :eof

:err
echo.
echo 安装失败。请确认已安装 Python 3.9+ 并加入 PATH：https://www.python.org/downloads/
pause