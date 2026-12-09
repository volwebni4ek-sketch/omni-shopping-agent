@echo off
chcp 65001 >nul
setlocal
cd /d "%~dp0"

echo ========================================================
echo   Omni Shopping Agent - Auto-Sync Residential Harvester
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

REM Auto-pull relay_tasks.json (validated as JSON). Python code updates require explicit --update-code + SHA-256 check.
set "DO_UPDATE_TASKS=1"
set "DO_UPDATE_CODE=0"
set "DO_PARSE_SAVED=0"
set "TASKS_FILE=relay_tasks.json"
for %%A in (%*) do (
    if /I "%%~A"=="--no-update" set "DO_UPDATE_TASKS=0"
    if /I "%%~A"=="--update-code" set "DO_UPDATE_CODE=1"
    if /I "%%~A"=="--parse-saved" set "DO_PARSE_SAVED=1"
)
if not "%~1"=="" if /I not "%~1"=="--no-update" if /I not "%~1"=="--update-code" if /I not "%~1"=="--parse-saved" set "TASKS_FILE=%~1"

if "%DO_UPDATE_TASKS%"=="1" (
    where curl >nul 2>nul
    if %ERRORLEVEL%==0 (
        echo [0/3] Avto-onovlennya relay_tasks.json z xmari ^(z validatsiyeyu JSON^)...
        curl -fsSL "https://drive.google.com/uc?export=download&id=1_KfUOCAsrZEF2MjJGicMZCKWbHAZd3-v" -o "relay_tasks.json.tmp" 2>nul
        if exist "relay_tasks.json.tmp" (
            %PY_CMD% -c "import json,sys; d=json.load(open('relay_tasks.json.tmp',encoding='utf-8')); assert isinstance(d.get('tasks'), list)" 2>nul
            if %ERRORLEVEL%==0 (
                move /y "relay_tasks.json.tmp" "relay_tasks.json" >nul
            ) else (
                echo [WARN] Zavantazheniy relay_tasks.json ne proishov validatsiyu JSON, zalishayu lokalniy.
                del /q "relay_tasks.json.tmp" >nul
            )
        )
    )
)

if "%DO_UPDATE_CODE%"=="1" (
    where curl >nul 2>nul
    if %ERRORLEVEL%==0 (
        echo [0/3] Perevirka onovlennya skriptu z GitHub ^(SHA-256^)...
        curl -fsSL "https://raw.githubusercontent.com/volwebni4ek-sketch/omni-shopping-agent/main/local_relay/omni_residential_harvester.py" -o "omni_residential_harvester.py.tmp" 2>nul
        curl -fsSL "https://raw.githubusercontent.com/volwebni4ek-sketch/omni-shopping-agent/main/local_relay/omni_residential_harvester.py.sha256" -o "omni_residential_harvester.py.sha256.tmp" 2>nul
        if exist "omni_residential_harvester.py.tmp" if exist "omni_residential_harvester.py.sha256.tmp" (
            %PY_CMD% -c "import hashlib; h=hashlib.sha256(open('omni_residential_harvester.py.tmp','rb').read()).hexdigest().lower(); exp=open('omni_residential_harvester.py.sha256.tmp').read().strip().split()[0].lower(); assert h==exp" 2>nul
            if %ERRORLEVEL%==0 (
                move /y "omni_residential_harvester.py.tmp" "omni_residential_harvester.py" >nul
                echo [OK] Skript onovleno ta pidtverdzheno SHA-256.
            ) else (
                echo [WARN] SHA-256 ne zbigsya! Skript NE onovleno z mirkuvan bezpeky.
                del /q "omni_residential_harvester.py.tmp" >nul
            )
            del /q "omni_residential_harvester.py.sha256.tmp" >nul
        ) else (
            echo [WARN] Vidsutniy .sha256 fayl; onovlennya kodu skasovano.
            if exist "omni_residential_harvester.py.tmp" del /q "omni_residential_harvester.py.tmp" >nul
            if exist "omni_residential_harvester.py.sha256.tmp" del /q "omni_residential_harvester.py.sha256.tmp" >nul
        )
    )
)

if "%DO_PARSE_SAVED%"=="1" (
    echo [1/3] Offline parse of saved browser HTML pages ^(saved_pages\^)...
    %PY_CMD% omni_residential_harvester.py --parse-saved
) else if exist "..\data\chrome_profile" (
    echo [1/3] Zapusk zboru z vashoho domashnyoho IP ^(%TASKS_FILE% + Chrome Hub^)...
    %PY_CMD% omni_residential_harvester.py --tasks "%TASKS_FILE%" --chrome --chrome-profile "..\data\chrome_profile"
) else (
    echo [1/3] Zapusk zboru z vashoho domashnyoho IP ^(%TASKS_FILE%^)...
    %PY_CMD% omni_residential_harvester.py --tasks "%TASKS_FILE%" --chrome
)

if %ERRORLEVEL% NEQ 0 (
    echo.
    echo [ERROR] Zbir zavershivsya z pomilkoyu. Perevirte %TASKS_FILE%.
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

echo [3/3] Yakshcho tse sinkhronizovana papka Google Drive, output\ vzhe letit u khmaru!
pause
