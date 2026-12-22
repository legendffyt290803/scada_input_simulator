@echo off
cd /d "%~dp0"
echo SCADA Control Desk: install dependencies if required, then open the browser.
if not defined SCADA_UI_PORT set "SCADA_UI_PORT=18765"
if exist "..\.venv\Scripts\python.exe" (
  set "PY=..\.venv\Scripts\python.exe"
) else if exist ".venv\Scripts\python.exe" (
  set "PY=.venv\Scripts\python.exe"
) else (
  set "PY=python"
)
%PY% -c "import pymodbus, dotenv, requests, psutil" >nul 2>nul
if errorlevel 1 (
  echo Missing Python dependencies. Installing requirements.txt...
  %PY% -m pip install -r requirements.txt
  if errorlevel 1 (
    echo Failed to install Python dependencies.
    pause
    exit /b 1
  )
)
%PY% ui_backend.py
if errorlevel 1 echo The interface stopped with an error. See the message above.
pause
