@echo off
setlocal
cd /d "%~dp0"
set /p DEVICE_IP=请输入 MaixCAM2 IP 地址:
powershell.exe -NoProfile -ExecutionPolicy Bypass -File "%~dp0deploy_from_windows.ps1" -DeviceIP "%DEVICE_IP%"
pause
