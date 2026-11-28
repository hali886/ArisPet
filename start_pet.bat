@echo off
setlocal
chcp 936 >nul 2>nul
cd /d "%~dp0"
title Aris 桌宠
set "LOG=%~dp0startup.log"
>>"%LOG%" echo.
>>"%LOG%" echo ================ %date% %time% ================
>>"%LOG%" echo [bat] cwd=%CD%
set "PYCMD="
if exist ".venv\Scripts\python.exe" set "PYCMD=%~dp0.venv\Scripts\python.exe"
if not defined PYCMD if exist "python_path.txt" set /p PYCMD=<python_path.txt
if not defined PYCMD (
  where py >nul 2>nul
  if not errorlevel 1 set "PYCMD=py -3"
)
if not defined PYCMD (
  for /f "delims=" %%i in ('where python.exe 2^>nul') do (
    if not defined PYCMD (
      echo %%i | findstr /i "WindowsApps" >nul
      if errorlevel 1 set "PYCMD=%%i"
    )
  )
)
if not defined PYCMD (
  for /d %%d in ("%LocalAppData%\Programs\Python\Python3*") do (
    if exist "%%d\python.exe" set "PYCMD=%%d\python.exe"
  )
)
if not defined PYCMD (
  for /d %%d in ("C:\Program Files\Python3*") do (
    if exist "%%d\python.exe" set "PYCMD=%%d\python.exe"
  )
)
if not defined PYCMD (
  for /d %%d in ("C:\Python3*") do (
    if exist "%%d\python.exe" set "PYCMD=%%d\python.exe"
  )
)
if not defined PYCMD (
  for /d %%d in ("D:\Python3*") do (
    if exist "%%d\python.exe" set "PYCMD=%%d\python.exe"
  )
)
if not defined PYCMD (
  where python3 >nul 2>nul
  if not errorlevel 1 set "PYCMD=python3"
)
if not defined PYCMD goto nopython
>>"%LOG%" echo [bat] python command: %PYCMD%
if exist "%PYCMD%" (
  "%PYCMD%" bootstrap.py %*
) else (
  %PYCMD% bootstrap.py %*
)
set "ARIS_EXIT=%errorlevel%"
>>"%LOG%" echo [bat] bootstrap exit code: %ARIS_EXIT%
exit /b %ARIS_EXIT%
:nopython
>>"%LOG%" echo [bat] no python found
echo.
echo    [ArisPet] 没有找到 Python 运行环境
echo.
echo  请按下面任一方式处理，然后重新双击 start_pet.bat：
echo.
echo   方式一（推荐）：安装 Python 3.8 或更高版本
echo      下载地址：https://www.python.org/downloads/
echo      安装时请务必勾选 Add Python to PATH
echo.
echo   方式二：已经装过 Python，只是没有加入 PATH
echo      在本程序目录新建文本文件 python_path.txt，
echo      把 python.exe 的完整路径写进去（只写一行），例如：
echo          C:\Python312\python.exe
echo.
echo   注意：Microsoft Store 应用商店版的 Python 不适用于本程序。
echo.
pause
exit /b 1
