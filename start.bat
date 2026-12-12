@echo off
setlocal
pushd "%~dp0"
if errorlevel 1 exit /b 1
py -3 -c "import sys; sys.exit(sys.version_info < (3, 10))" >nul 2>&1
if not errorlevel 1 goto pylauncher
python -c "import sys; sys.exit(sys.version_info < (3, 10))" >nul 2>&1
if not errorlevel 1 goto pythonlauncher
echo Please install Python 3.10 or newer from https://www.python.org/downloads/
set "status=1"
goto done
:pylauncher
py -3 -X utf8 bootstrap.py %*
set "status=%errorlevel%"
goto done
:pythonlauncher
python -X utf8 bootstrap.py %*
set "status=%errorlevel%"
:done
popd
if not "%status%"=="0" if "%~1"=="" pause
exit /b %status%
