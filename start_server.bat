@echo off
chcp 65001 >nul
cd /d "%~dp0"
echo ========================================
echo   LitDB 文献检索服务
echo ========================================
echo.
echo 正在启动服务器...
echo 地址: http://127.0.0.1:8080
echo 按 Ctrl+C 停止服务
echo.
python -m uvicorn litdb.web:app --host 127.0.0.1 --port 8080
pause