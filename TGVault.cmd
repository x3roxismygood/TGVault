@echo off
setlocal
cd /d "%~dp0"
set "PYTHONUTF8=1"
set "PY=.venv\Scripts\python.exe"
if not defined TD_HOME set "TD_HOME=%CD%\state"
if not exist "%PY%" (
  python drive\install.py
  if errorlevel 1 (
    echo Instala Python 3.11 o posterior de 64 bits y revisa PATH.
    goto failed
  )
  python -m venv .venv
  if errorlevel 1 goto failed
)
"%PY%" drive\install.py --install
if errorlevel 1 goto failed
if not "%~1"=="" (
  "%PY%" -m drive %*
  if errorlevel 1 goto failed
  exit /b 0
)
if not exist "%TD_HOME%\instance" (
  if exist "T-Drive_FileSystem.db" (
    "%PY%" -m drive init --import-db "T-Drive_FileSystem.db"
  ) else (
    "%PY%" -m drive init
  )
  if errorlevel 1 goto failed
)
title TGVault - Servidor
"%PY%" -m drive start
if errorlevel 1 goto failed
exit /b 0
:failed
echo No se pudo completar la operacion. Revisa el mensaje anterior.
pause
exit /b 1
