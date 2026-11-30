@echo off
chcp 65001 >nul
setlocal
cd /d "%~dp0.."

:loop
echo ========================================================
echo   Omni Shopping Agent - Telegram Remote Harvest Daemon
echo ========================================================
echo.

if exist ".env" (
    for /f "usebackq eol=# tokens=1,* delims==" %%A in (".env") do (
        if not "%%A"=="" set "%%A=%%B"
    )
)

where uv >nul 2>nul
if %ERRORLEVEL%==0 (
    uv run python -m omni_agent.cli telegram-daemon --tasks local_relay/relay_tasks.json
) else (
    python -m omni_agent.cli telegram-daemon --tasks local_relay/relay_tasks.json
)

if %ERRORLEVEL%==42 (
    echo [omni-agent] Restarting after /update...
    timeout /t 2 /nobreak >nul
    goto loop
)

pause
