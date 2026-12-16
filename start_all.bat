@echo off
setlocal EnableExtensions DisableDelayedExpansion
pushd "%~dp0" || exit /b 1
set "gateway_url=http://127.0.0.1:8766/health"
set "dashboard_url=http://127.0.0.1:8765/live"
set "launch_result=1"
call :launch 9>"%TEMP%\binance-api-dashboard-start.lock"
popd
if not "%launch_result%"=="0" exit /b 1
echo Dashboard: %dashboard_url%
start "" "%dashboard_url%"
if errorlevel 1 goto :failed
exit /b 0

:launch
call :ensure_service "Binance Gateway" 8766 "%gateway_url%" binance-um-gateway binance-gateway start_gateway.bat || goto :failed
call :ensure_service "Binance Dashboard" 8765 "%dashboard_url%" binance-um-icon.png binance-web start_dashboard.bat || goto :failed
set "launch_result=0"
exit /b 0

:ensure_service
call :responding "%~3" "%~4"
if not errorlevel 1 (
    echo %~1 is already running.
    exit /b 0
)
call :port_listening %~2
if not errorlevel 1 (
    echo Port %~2 is in use. The expected %~1 endpoint did not respond.
    exit /b 1
)
call :find_python || exit /b 1
echo Starting %~1 on port %~2...
python -c "import os, subprocess, sys; subprocess.Popen([os.environ['ComSpec'], '/d', '/c', 'title ' + sys.argv[1] + ' & call ' + sys.argv[2]], cwd=sys.argv[3], close_fds=True, creationflags=subprocess.CREATE_NEW_CONSOLE)" ^
    "%~1" "%~6" "%CD%\%~5"
if errorlevel 1 exit /b 1
for /l %%I in (1,1,10) do (
    call :responding "%~3" "%~4" && exit /b 0
    if not %%I==10 ping.exe -n 2 127.0.0.1 >nul
)
echo %~1 did not respond. Check its console window for details.
exit /b 1

:responding
curl.exe --disable --noproxy "*" --silent --fail --connect-timeout 1 --max-time 2 "%~1" | findstr.exe /L /C:"%~2" >nul
exit /b %errorlevel%

:port_listening
for /f "tokens=1-4" %%A in ('netstat.exe -ano -p tcp') do if "%%A"=="TCP" if /i "%%D"=="LISTENING" (
    if "%%B"=="127.0.0.1:%~1" exit /b 0
    if "%%B"=="0.0.0.0:%~1" exit /b 0
)
exit /b 1

:find_python
call :check_python && exit /b 0
if exist "D:\anaconda3\python.exe" (
    set "PATH=D:\anaconda3;%PATH%"
    call :check_python && exit /b 0
)
echo Python 3.10 or newer with the gateway dependencies is required.
echo Install dependencies with python -m pip install -r binance-gateway\requirements.txt
exit /b 1

:check_python
python -c "import sys, requests, websocket; sys.exit(sys.version_info < (3, 10))" >nul 2>&1 || exit /b 1
if defined BINANCE_API_KEY if defined BINANCE_API_SECRET exit /b 0
python -c "import win32cred" >nul 2>&1 && exit /b 0
python -c "import sys; sys.path.insert(0, 'binance-gateway'); from dashboard_config import file_api_pair; sys.exit(file_api_pair() is None)" >nul 2>&1
exit /b %errorlevel%

:failed
pause
exit /b 1
