@echo off
echo ========================================
echo   Video HLS Transcoder - 启动服务
echo ========================================
echo.

if not exist "uploads" mkdir uploads
if not exist "output" mkdir output

echo 启动服务中...
echo 访问地址: http://localhost:8000
echo.
python main.py
pause
