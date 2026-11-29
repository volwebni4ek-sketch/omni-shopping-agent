@echo off
chcp 65001 >nul
setlocal
cd /d "%~dp0"

echo ========================================================
echo   THE PASHYNY Merch - Local Residential Harvester
echo ========================================================
echo.

where py >nul 2>nul
if %ERRORLEVEL%==0 (
    set "PY_CMD=py -3"
) else (
    where python >nul 2>nul
    if %ERRORLEVEL%==0 (
        set "PY_CMD=python"
    ) else (
        echo [ERROR] Python 3 ne znaydeno! Vstanovit: winget install -e --id Python.Python.3.12
        pause
        exit /b 1
    )
)

REM Auto-pull latest Pashyny tasks and harvester from GitHub main unless --no-update passed
if /I not "%~1"=="--no-update" (
    where curl >nul 2>nul
    if %ERRORLEVEL%==0 (
        echo [0/3] Avto-onovlennya pashyny_tshirts_tasks.json ta parsera z GitHub...
        curl -fsSL "https://raw.githubusercontent.com/volwebni4ek-sketch/omni-shopping-agent/main/local_relay/pashyny_tshirts_tasks.json" -o "pashyny_tshirts_tasks.json.tmp" 2>nul
        if exist "pashyny_tshirts_tasks.json.tmp" (
            for %%A in ("pashyny_tshirts_tasks.json.tmp") do if %%~zA GTR 100 move /y "pashyny_tshirts_tasks.json.tmp" "pashyny_tshirts_tasks.json" >nul
            if exist "pashyny_tshirts_tasks.json.tmp" del /q "pashyny_tshirts_tasks.json.tmp" >nul
        )
        curl -fsSL "https://raw.githubusercontent.com/volwebni4ek-sketch/omni-shopping-agent/main/local_relay/omni_residential_harvester.py" -o "omni_residential_harvester.py.tmp" 2>nul
        if exist "omni_residential_harvester.py.tmp" (
            for %%A in ("omni_residential_harvester.py.tmp") do if %%~zA GTR 5000 move /y "omni_residential_harvester.py.tmp" "omni_residential_harvester.py" >nul
            if exist "omni_residential_harvester.py.tmp" del /q "omni_residential_harvester.py.tmp" >nul
        )
    )
)

echo [1/3] Zapusk zboru The Pashyny (Sorona + Bavovna, AliExpress + Prom + Rozetka)...
%PY_CMD% omni_residential_harvester.py --tasks "pashyny_tshirts_tasks.json" --chrome

if %ERRORLEVEL% NEQ 0 (
    echo.
    echo [ERROR] Zbir zavershivsya z pomilkoyu. Perevirte pashyny_tshirts_tasks.json.
    pause
    exit /b 1
)

echo.
echo [2/3] Gotovo! Vidkrivayu output\CATALOG_REPORT.html u brauzeri ta papku output\ ...
if exist "output\CATALOG_REPORT.html" (
    start "" "output\CATALOG_REPORT.html"
) else if exist "output\COPY_TO_ANTIGRAVITY.md" (
    start "" notepad.exe "output\COPY_TO_ANTIGRAVITY.md"
)
if exist "output" (
    start "" explorer.exe "output"
)

echo [3/3] Peredayte output\latest_relay_result.json abo COPY_TO_ANTIGRAVITY.md v chat Antigravity dlya hlybokoho analizu!
pause
