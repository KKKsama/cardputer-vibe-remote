@echo off
cd /d "%~dp0"
echo ==========================================
echo   Cardputer Vibe Remote - Windows
echo ==========================================

if not exist "vibe_remote_win.py" (
    echo [ERROR] vibe_remote_win.py not found in current folder.
    echo Please extract the entire ZIP archive first before running start_win.bat!
    pause
    exit /b 1
)

curl.exe -s -X POST http://127.0.0.1:18790/local/shutdown >nul 2>&1

netsh advfirewall firewall show rule name="VibeRemoteUDP" >nul 2>&1
if not errorlevel 1 goto CHECK_PY
echo [1/2] Allowing LAN ports 18790 and 18791 on Private network - please click Yes...
powershell -NoProfile -Command "Start-Process powershell -Verb RunAs -Wait -ArgumentList '-NoProfile -Command New-NetFirewallRule -DisplayName VibeRemoteUDP -Direction Inbound -Protocol UDP -LocalPort 18791 -Profile Private -RemoteAddress LocalSubnet,100.64.0.0/10 -Action Allow; New-NetFirewallRule -DisplayName VibeRemoteHTTP -Direction Inbound -Protocol TCP -LocalPort 18790 -Profile Private -RemoteAddress LocalSubnet,100.64.0.0/10 -Action Allow'"

:CHECK_PY
set "PYW="
if exist ".venv\Scripts\pythonw.exe" set "PYW=.venv\Scripts\pythonw.exe"
if defined PYW goto RUN_BG
if exist ".pyembed\pythonw.exe" set "PYW=.pyembed\pythonw.exe"
if defined PYW goto RUN_BG

echo [2/2] Downloading portable Python 3.11.9 (~10MB, one-time)...
curl.exe -fL --connect-timeout 15 -o pyembed.zip "https://registry.npmmirror.com/-/binary/python/3.11.9/python-3.11.9-embed-amd64.zip"
if errorlevel 1 curl.exe -fL --connect-timeout 20 -o pyembed.zip "https://www.python.org/ftp/python/3.11.9/python-3.11.9-embed-amd64.zip"
if not exist pyembed.zip goto PY_FAIL

powershell -NoProfile -Command "$h=(Get-FileHash -Algorithm SHA256 pyembed.zip).Hash.ToLower(); if($h -ne '009d6bf7e3b2ddca3d784fa09f90fe54336d5b60f0e0f305c37f400bf83cfd3b'){ Write-Host '[WARN] SHA256 mismatch:' $h; exit 1 }"
if errorlevel 1 (
    echo [WARN] Mirror checksum mismatch, retrying official python.org...
    del /f /q pyembed.zip >nul 2>&1
    curl.exe -fL --connect-timeout 20 -o pyembed.zip "https://www.python.org/ftp/python/3.11.9/python-3.11.9-embed-amd64.zip"
    if not exist pyembed.zip goto PY_FAIL
    powershell -NoProfile -Command "$h=(Get-FileHash -Algorithm SHA256 pyembed.zip).Hash.ToLower(); if($h -ne '009d6bf7e3b2ddca3d784fa09f90fe54336d5b60f0e0f305c37f400bf83cfd3b'){ Write-Host '[ERROR] Official SHA256 mismatch:' $h; exit 1 }"
    if errorlevel 1 goto PY_FAIL
)

echo Extracting portable Python...
powershell -NoProfile -Command "Expand-Archive -Path pyembed.zip -DestinationPath .pyembed -Force"
del /f /q pyembed.zip >nul 2>&1
if exist ".pyembed\pythonw.exe" set "PYW=.pyembed\pythonw.exe"
if defined PYW goto RUN_BG

:PY_FAIL
echo [ERROR] Failed to download portable Python. Please check network and retry.
pause
exit /b 1

:RUN_BG
echo Starting Vibe Remote silently in background...
start "" "%PYW%" vibe_remote_win.py

set /a WAIT_CNT=0
:WAIT_READY
curl.exe -s -o nul http://127.0.0.1:18790/ >nul 2>&1
if not errorlevel 1 goto OPEN_UI
set /a WAIT_CNT+=1
if %WAIT_CNT% GEQ 20 goto OPEN_UI
powershell -NoProfile -Command "Start-Sleep -Milliseconds 500" >nul 2>&1
goto WAIT_READY

:OPEN_UI
start "" "http://127.0.0.1:18790"
exit /b 0
