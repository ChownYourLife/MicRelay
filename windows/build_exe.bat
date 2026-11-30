@echo off
rem Builds a standalone dist\MicRelay.exe (no Python needed on the PC that runs it).
cd /d "%~dp0"
set PY=python
where py >nul 2>nul && set PY=py -3

%PY% -m pip install -r requirements.txt pyinstaller || goto :fail
%PY% -m PyInstaller --noconfirm --onefile --windowed --name MicRelay --icon assets\micrelay.ico MicRelay.pyw || goto :fail
echo.
echo Done: %~dp0dist\MicRelay.exe
pause
exit /b 0

:fail
echo.
echo Build failed.
pause
exit /b 1
