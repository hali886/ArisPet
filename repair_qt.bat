@echo off
setlocal
cd /d "%~dp0"
title ArisPet - Repair Qt
set "PYTHONHOME="
set "PYTHONPATH="
set "QT_PLUGIN_PATH="
set "QT_QPA_PLATFORM_PLUGIN_PATH="
call start_pet.bat --repair-qt
echo.
echo If repair failed, send qt_startup.log and bootstrap.log to the developer.
pause
