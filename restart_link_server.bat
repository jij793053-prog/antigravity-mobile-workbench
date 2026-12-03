@echo off
setlocal
chcp 65001 >nul 2>&1
title Restart Antigravity Link Server

set "PROJ_DIR=%~dp0"
set "SERVER_PY=%PROJ_DIR%agy_mobile_server.py"
set "PORT_NUM=18795"
if defined AGY_MOBILE_PORT set "PORT_NUM=%AGY_MOBILE_PORT%"

if not exist "%SERVER_PY%" (
    echo [ERROR] 找不到 "%SERVER_PY%"
    pause
    exit /b 1
)

echo [1/3] 正在停止端口 %PORT_NUM% 上的旧 Link Server 进程...
powershell -NoProfile -Command "$pids = @(Get-NetTCPConnection -LocalPort %PORT_NUM% -State Listen -ErrorAction SilentlyContinue | Select-Object -ExpandProperty OwningProcess -Unique); if ($pids.Count -gt 0) { foreach ($p in $pids) { Write-Host ('  Stopping PID ' + $p); Stop-Process -Id $p -Force -ErrorAction SilentlyContinue } } else { Write-Host '  当前无监听进程，直接启动新服务。' }"
timeout /t 1 /nobreak >nul

set "PY_EXE="
if defined AGY_MOBILE_PYTHON call :check_py "%AGY_MOBILE_PYTHON%"
if defined PY_EXE goto :start_server

call :check_py "%PROJ_DIR%.venv\Scripts\python.exe"
if defined PY_EXE goto :start_server

call :check_py "%PROJ_DIR%venv\Scripts\python.exe"
if defined PY_EXE goto :start_server

if defined LOCALAPPDATA if exist "%LOCALAPPDATA%\hermes\installs" (
    for /d %%D in ("%LOCALAPPDATA%\hermes\installs\*") do call :scan_hermes "%%~D"
)
if defined PY_EXE goto :start_server

for /f "delims=" %%P in ('where python 2^>nul') do call :check_py "%%~P"
if defined PY_EXE goto :start_server

py -3 -c "import aiohttp" >nul 2>&1
if %errorlevel%==0 (
    for /f "delims=" %%P in ('py -3 -c "import sys; print(sys.executable)" 2^>nul') do if not defined PY_EXE set "PY_EXE=%%~P"
)
if defined PY_EXE goto :start_server

echo [ERROR] 未找到已安装 aiohttp 的 Python 环境。
pause
exit /b 1

:start_server
set "LAUNCH_EXE=%PY_EXE%"
for %%F in ("%PY_EXE%") do (
    if exist "%%~dpFpythonw.exe" set "LAUNCH_EXE=%%~dpFpythonw.exe"
)

echo [2/3] 正在后台拉起新版 Link Server (%LAUNCH_EXE%)...
set "AGY_LAUNCH_EXE=%LAUNCH_EXE%"
set "AGY_LAUNCH_SERVER=%SERVER_PY%"
set "AGY_LAUNCH_CWD=%PROJ_DIR%"
set "AGY_MOBILE_PORT=%PORT_NUM%"
powershell -NoProfile -Command "$q = [char]34; Start-Process -FilePath $env:AGY_LAUNCH_EXE -ArgumentList ($q + $env:AGY_LAUNCH_SERVER + $q) -WorkingDirectory $env:AGY_LAUNCH_CWD -WindowStyle Hidden"

echo [3/3] 等待服务就绪...
set "HEALTH_URL=http://127.0.0.1:%PORT_NUM%/health"
set /a WAIT_TRY=0
:wait_health
set /a WAIT_TRY+=1
powershell -NoProfile -Command "[System.Net.WebRequest]::DefaultWebProxy = $null; try { $r = Invoke-WebRequest -UseBasicParsing -Uri $env:HEALTH_URL -TimeoutSec 2; if ($r.StatusCode -eq 200) { $j = $r.Content | ConvertFrom-Json; Write-Host ('[OK] Link Server 已上线！版本: ' + $j.version + ' | 端口: ' + $j.port); exit 0 } else { exit 1 } } catch { exit 1 }"
if %errorlevel%==0 goto :done_ok
if %WAIT_TRY% GEQ 15 goto :wait_timeout
timeout /t 1 /nobreak >nul
goto :wait_health

:done_ok
echo.
echo 全部生效完成！刷新一下 Mobile Sync 面板即可体验新版。
timeout /t 3 /nobreak >nul
exit /b 0

:wait_timeout
echo [WARN] 15 秒内未检测到 /health 响应，请运行 start_link_server.bat 查看日志。
pause
exit /b 1

:scan_hermes
if defined PY_EXE exit /b 0
if not exist "%~1\environments" exit /b 0
for /d %%E in ("%~1\environments\*") do call :check_py "%%~E\venv\Scripts\python.exe"
exit /b 0

:check_py
if defined PY_EXE exit /b 0
set "CAND=%~1"
if "%CAND%"=="" exit /b 0
if not exist "%CAND%" exit /b 0
"%CAND%" -c "import aiohttp" >nul 2>&1
if %errorlevel%==0 set "PY_EXE=%CAND%"
exit /b 0
