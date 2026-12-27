@echo off
setlocal
cd /d "%~dp0"
py -3 -c "import sys" >nul 2>nul
if %ERRORLEVEL%==0 (set "PYEXE=py -3") else (set "PYEXE=python")
%PYEXE% "%~dp0start.py" %*
set "RC=%ERRORLEVEL%"
if "%1"=="" pause
endlocal
exit /b %RC%
