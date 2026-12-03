@echo off
rem Double-click to build the KADOMA PDF EXE.   BUILD-EXE.cmd fast = EXE only, no tests.
setlocal
cd /d "%~dp0"
title KADOMA PDF - build
set "PY="
set "WB=%USERPROFILE%\.workbuddy-ai\binaries\python\envs\default\Scripts\python.exe"
if exist "%WB%" set "PY=%WB%"
if not defined PY if exist ".venv\Scripts\python.exe" set "PY=%~dp0.venv\Scripts\python.exe"
if not defined PY (
  echo No build Python found - creating one in .venv ^(needs 64-bit Python 3.11-3.13 and internet^)
  py -3 -m venv .venv
  if errorlevel 1 goto nopython
  set "PY=%~dp0.venv\Scripts\python.exe"
)
"%PY%" scripts\build_exe.py %*
set "RESULT=%ERRORLEVEL%"
echo.
if "%RESULT%"=="0" (echo Build finished. The release folder has been opened.) else (echo Build did not finish. Read the STOPPED line above.)
pause
exit /b %RESULT%
:nopython
echo.
echo Python was not found. Install 64-bit Python 3.13 from python.org, then run this again.
pause
exit /b 1
