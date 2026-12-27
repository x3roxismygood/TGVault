@echo off
setlocal
cd /d "%~dp0"
set "PYTHONUTF8=1"
set "PY=.venv\Scripts\python.exe"
set "CLOUDREVE_BIN=%CD%\.venv\cloudreve.exe"
set "TD_HOME=%CD%\state"
if not exist "%PY%" (
  python -m venv .venv
  if errorlevel 1 goto failed
)
if not exist ".venv\td-installed" (
  "%PY%" -m pip install -r requirements.txt
  if errorlevel 1 goto failed
  type nul > ".venv\td-installed"
)
if not exist "%CLOUDREVE_BIN%" (
  "%PY%" install_cloudreve.py .venv
  if errorlevel 1 goto failed
)
if not "%~1"=="" (
  "%PY%" -m drive %*
  if errorlevel 1 goto failed
  exit /b 0
)
if not exist "state\instance" (
  if exist "T-Drive_FileSystem.db" (
    "%PY%" -m drive init --import-db "T-Drive_FileSystem.db"
  ) else (
    "%PY%" -m drive init
  )
  if errorlevel 1 goto failed
)
"%PY%" -m drive login
if errorlevel 1 goto failed
"%PY%" -m drive serve
if errorlevel 1 goto failed
exit /b 0
:failed
echo No se pudo completar la operacion. Revisa el mensaje anterior.
pause
exit /b 1
