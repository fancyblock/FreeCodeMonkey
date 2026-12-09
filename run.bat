@echo off
title FreeCodeMonkey
rem Debug launcher: keeps the console open so errors remain visible.
rem For everyday use double-click run_silent.vbs instead -- no console window at all.
setlocal EnableExtensions

cd /d "%~dp0"

set "PYEXE=.venv\Scripts\python.exe"

if not exist "%PYEXE%" goto NO_VENV
if not exist "main.py" goto NO_MAIN

rem A venv can exist but still be broken: its base interpreter may have been
rem moved or removed (for example a tool's bundled Python). The file check
rem above passes in that case, so verify the interpreter really runs.
"%PYEXE%" -c "import sys" >nul 2>&1
if errorlevel 1 goto BROKEN_VENV

echo Starting FreeCodeMonkey ...
"%PYEXE%" main.py
set "RC=%ERRORLEVEL%"

echo.
echo Application exited with code %RC%.
echo Press any key to close this window.
pause
endlocal
exit /b %RC%

:NO_VENV
echo [ERROR] Virtual environment not found: %PYEXE%
echo.
echo Create it first:
echo   python -m venv .venv
echo Then install dependencies:
echo   .venv\Scripts\python.exe -m pip install -r requirements.txt
echo.
echo Press any key to close this window.
pause
exit /b 1

:BROKEN_VENV
echo [ERROR] The virtual environment is broken: %PYEXE% cannot run.
echo.
echo Its base Python was probably moved or removed. Repair it in place with
echo a local Python 3.13 (installed packages are kept):
echo   py -3.13 -m venv --upgrade .venv
echo.
echo If that still fails, recreate the environment and reinstall deps:
echo   python -m venv --clear .venv
echo   .venv\Scripts\python.exe -m pip install -r requirements.txt
echo.
echo Press any key to close this window.
pause
exit /b 1

:NO_MAIN
echo [ERROR] main.py not found in %CD%
echo.
echo Press any key to close this window.
pause
exit /b 1
