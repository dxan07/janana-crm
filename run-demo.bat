@echo off
rem Demo run from source: separate data folder demo-data, fake doctors and patients.
chcp 65001 >nul
cd /d "%~dp0"
set "JANANA_DATA_DIR=%~dp0demo-data"
if not exist .venv (
  py -3 -m venv .venv 2>nul || python -m venv .venv
)
if not exist .venv\Scripts\python.exe (
  echo Python not found. Install Python 3.11+ from python.org
  pause
  exit /b 1
)
.venv\Scripts\python.exe -m pip install -q --disable-pip-version-check -r requirements.txt
if errorlevel 1 ( echo pip install failed & pause & exit /b 1 )
.venv\Scripts\python.exe manage.py migrate -v 0
if not exist "%JANANA_DATA_DIR%\demo-seeded.flag" (
  .venv\Scripts\python.exe manage.py seed_demo && echo ok> "%JANANA_DATA_DIR%\demo-seeded.flag"
)
echo Starting JanAna CRM (demo)...
.venv\Scripts\python.exe app.py
if errorlevel 1 pause
