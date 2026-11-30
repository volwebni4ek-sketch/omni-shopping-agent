@echo off
chcp 65001 >nul
setlocal
cd /d "%~dp0.."

echo ========================================================
echo   Omni Shopping Agent - Telegram Remote Harvest Daemon
echo ========================================================
echo.

if exist ".env" (
    for /f "usebackq tokens=1,* delims==" %%A in (".env") do (
        if not "%%A"=="" if not "%%A:~0,1%"=="#" set "%%A=%%B"
    )
)

where uv >nul 2>nul
if %ERRORLEVEL%==0 (
    uv run omni-agent telegram-daemon --tasks local_relay/relay_tasks.json
) else (
    python -m omni_agent.cli telegram-daemon --tasks local_relay/relay_tasks.json
)
pause
