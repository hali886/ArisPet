@echo off
chcp 936 >nul 2>nul
cd /d "%~dp0"
title Aris 桌宠 · 安装运行环境
setlocal

set "LOG=%~dp0安装日志.log"
>>"%LOG%" echo ================ %date% %time% ================
>>"%LOG%" echo [安装] 目录: %CD%

echo.
echo   ==================================================
echo      Aris 桌宠 · 一键安装运行环境
echo   ==================================================
echo.

call :find_python
if defined PYCMD (
  echo   已检测到 Python: %PYCMD%
  >>"%LOG%" echo [安装] 已存在 Python: %PYCMD%
  goto :deps
)

echo   未检测到 Python，将自动下载并安装 Python 3.12
echo   （约 26MB，安装到当前用户目录，无需管理员权限）
echo   ！！！安装过程请勿关闭本窗口！！！
echo.

set "PYEXE=%TEMP%\aris_python_setup.exe"
if exist "%PYEXE%" del /q "%PYEXE%" >nul 2>nul

set "DOWNLOADED="
for %%U in (
  "https://mirrors.huaweicloud.com/python/3.12.10/python-3.12.10-amd64.exe"
  "https://mirrors.aliyun.com/python-release/windows/python-3.12.10-amd64.exe"
  "https://www.python.org/ftp/python/3.12.10/python-3.12.10-amd64.exe"
) do (
  if not defined DOWNLOADED (
    echo   正在下载: %%~U
    >>"%LOG%" echo [安装] 下载 %%~U
    powershell -NoProfile -Command "try { [Net.ServicePointManager]::SecurityProtocol = [Net.SecurityProtocolType]::Tls12; Invoke-WebRequest -Uri '%%~U' -OutFile '%PYEXE%' -TimeoutSec 600 } catch { exit 1 }"
    if exist "%PYEXE%" (
      for %%S in ("%PYEXE%") do if %%~zS GTR 20000000 set "DOWNLOADED=1"
    )
  )
)

if not defined DOWNLOADED (
  echo.
  echo   [失败] Python 安装包下载失败。
  echo   请检查网络，或手动到 https://www.python.org/downloads/ 下载安装
  echo   （安装时务必勾选 Add Python to PATH），装好后重新运行本脚本。
  >>"%LOG%" echo [安装] 下载失败
  echo.
  pause
  exit /b 1
)
echo   下载完成。
echo.

echo   正在安装 Python（约 1-2 分钟，请勿关闭窗口）…
>>"%LOG%" echo [安装] 开始静默安装
start /wait "" "%PYEXE%" /quiet InstallAllUsers=0 PrependPath=1 Include_launcher=1 Include_test=0 SimpleInstall=1
>>"%LOG%" echo [安装] 安装程序已返回

call :find_python
if not defined PYCMD (
  echo.
  echo   [失败] 安装完成后仍未找到 Python。
  echo   请手动安装 Python 3.8 以上版本（勾选 Add Python to PATH）后重新运行本脚本。
  >>"%LOG%" echo [安装] 安装后未找到 Python
  echo.
  pause
  exit /b 1
)
echo   Python 安装成功: %PYCMD%
>>"%LOG%" echo [安装] Python 安装成功: %PYCMD%

:deps
echo.
echo   正在安装依赖（PyQt5 / psutil / requests）
echo   首次需要 1-3 分钟，请勿关闭窗口…
echo   --------------------------------------------------
>>"%LOG%" echo [安装] pip install 依赖
%PYCMD% -m pip install --disable-pip-version-check -i https://pypi.tuna.tsinghua.edu.cn/simple PyQt5 psutil requests
if errorlevel 1 (
  echo   镜像源失败，改用默认源重试…
  >>"%LOG%" echo [安装] 镜像源失败，改用默认源
  %PYCMD% -m pip install --disable-pip-version-check PyQt5 psutil requests
)
echo   --------------------------------------------------

%PYCMD% -c "import PyQt5, psutil, requests" >nul 2>nul
if errorlevel 1 (
  echo.
  echo   [失败] 依赖没有装好。请手动执行下面这行后重新运行本脚本：
  echo       %PYCMD% -m pip install PyQt5 psutil requests
  >>"%LOG%" echo [安装] 依赖校验失败
  echo.
  pause
  exit /b 1
)
echo   依赖安装完成 √
>>"%LOG%" echo [安装] 依赖安装完成

echo.
echo   环境准备完成，正在启动桌宠…
>>"%LOG%" echo [安装] 启动 bootstrap.py
%PYCMD% bootstrap.py

echo.
echo   完成！以后日常启动只需双击 start_pet.bat
echo.
pause
exit /b 0

:find_python
set "PYCMD="
if exist "python_path.txt" set /p PYCMD=<python_path.txt
if defined PYCMD exit /b 0
where py >nul 2>nul
if not errorlevel 1 set "PYCMD=py -3"
if defined PYCMD exit /b 0
for /f "delims=" %%i in ('where python.exe 2^>nul') do (
  if not defined PYCMD (
    echo %%i | findstr /i "WindowsApps" >nul
    if errorlevel 1 set "PYCMD=%%i"
  )
)
if defined PYCMD exit /b 0
for /d %%d in ("%LocalAppData%\Programs\Python\Python3*") do (
  if exist "%%d\python.exe" set "PYCMD=%%d\python.exe"
)
if defined PYCMD exit /b 0
for /d %%d in ("C:\Program Files\Python3*") do (
  if exist "%%d\python.exe" set "PYCMD=%%d\python.exe"
)
if defined PYCMD exit /b 0
for /d %%d in ("C:\Program Files (x86)\Python3*") do (
  if exist "%%d\python.exe" set "PYCMD=%%d\python.exe"
)
if defined PYCMD exit /b 0
for /d %%d in ("C:\Python3*") do (
  if exist "%%d\python.exe" set "PYCMD=%%d\python.exe"
)
if defined PYCMD exit /b 0
for /d %%d in ("D:\Python3*") do (
  if exist "%%d\python.exe" set "PYCMD=%%d\python.exe"
)
exit /b 0
