@echo off
chcp 65001 >nul
setlocal

for %%I in ("%~dp0..") do set "REPO_ROOT=%%~fI"
set "PROFILE_DIR=%REPO_ROOT%\data\chrome_profile"
if not exist "%PROFILE_DIR%" mkdir "%PROFILE_DIR%"

set "CHROME_EXE="
if exist "%ProgramFiles%\Google\Chrome\Application\chrome.exe" (
    set "CHROME_EXE=%ProgramFiles%\Google\Chrome\Application\chrome.exe"
) else if exist "%ProgramFiles(x86)%\Google\Chrome\Application\chrome.exe" (
    set "CHROME_EXE=%ProgramFiles(x86)%\Google\Chrome\Application\chrome.exe"
) else if exist "%LocalAppData%\Google\Chrome\Application\chrome.exe" (
    set "CHROME_EXE=%LocalAppData%\Google\Chrome\Application\chrome.exe"
)

if not defined CHROME_EXE (
    echo [ERROR] Google Chrome не знайдено у Program Files, Program Files ^(x86^) або LocalAppData.
    echo Встановіть Google Chrome і запустіть цей скрипт знову.
    pause
    exit /b 1
)

echo ============================================================================
echo   Omni Shopping Agent - Interactive Chrome Hub (CDP :9222, Sprint 23)
echo ============================================================================
echo.
echo   Профіль: "%PROFILE_DIR%"
echo   CDP порт: http://127.0.0.1:9222 (Playwright підключається без блокування профілю!)
echo.
echo   Залогінься на потрібних площадках, вистав Україну/валюту, а потім ОБОВ'ЯЗКОВО ЗАКРИЙ це вікно Chrome перед запуском бота (якщо OMNI_INTERACTIVE_BROWSER=0).
echo   Якщо в .env увімкнено OMNI_INTERACTIVE_BROWSER=1 — залишай це вікно ВІДКРИТИМ: при капчі бот напише в Telegram!
echo ============================================================================
echo.

start "" "%CHROME_EXE%" --remote-debugging-port=9222 --user-data-dir="%PROFILE_DIR%" --no-first-run "https://www.aliexpress.com/" "https://rozetka.com.ua/" "https://prom.ua/" "https://www.amazon.de/" "https://www.olx.ua/" "https://hotline.ua/" "https://www.temu.com/" "https://www.zalando.de/" "https://www.zalando-lounge.de/" "https://modivo.pl/" "https://eobuwie.com.pl/" "https://www.bergfreunde.de/" "https://www.bestsecret.com/" "https://www.vinted.pl/"
