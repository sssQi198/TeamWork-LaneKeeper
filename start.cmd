@echo off
setlocal
cd /d "%~dp0"

where node >nul 2>nul
if errorlevel 1 (
  echo.
  echo 没有找到 Node.js。请先安装 Node.js 18.17 或更高版本：
  echo   https://nodejs.org/
  echo 安装后重新双击 start.cmd。
  echo.
  pause
  exit /b 1
)

if not exist ".env" (
  if exist ".env.example" copy ".env.example" ".env" >nul
)

echo 正在启动 TeamWork LaneKeeper...
node server\index.js
if errorlevel 1 (
  echo.
  echo 启动失败。把上面的错误信息发给组长。
  pause
)
endlocal
