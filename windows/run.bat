@echo off
rem Runs MicRelay from source. Needs Python 3.9 or newer from python.org.
cd /d "%~dp0"
set PY=python
set PYW=pythonw
where py >nul 2>nul && (set PY=py -3& set PYW=pyw -3)

%PY% -c "import numpy, sounddevice" >nul 2>nul
if errorlevel 1 (
    echo Installing MicRelay's requirements...
    %PY% -m pip install -r requirements.txt
    if errorlevel 1 (
        echo.
        echo Could not install the requirements. Is Python installed and on PATH?
        pause
        exit /b 1
    )
)
start "" %PYW% MicRelay.pyw
