@echo off
chcp 936 >nul 2>nul
cd /d "%~dp0"
title Aris 桌宠 · 诊断信息
echo.
echo ================= Aris 桌宠 诊断信息 =================
echo [1] 程序目录: %CD%
echo.
echo [2] 目录中的文件:
dir /b 2>nul
echo.
echo [3] 系统里能找到的 Python:
echo ---- where py ----
where py 2>nul
echo ---- where python ----
where python 2>nul
echo ---- 常见安装目录 ----
if exist "%LocalAppData%\Programs\Python" dir /b "%LocalAppData%\Programs\Python" 2>nul
if exist "C:\Program Files\Python312" echo 存在 C:\Program Files\Python312
echo.
echo [4] startup.log 内容（启动脚本执行记录）:
type startup.log 2>nul
echo.
echo [5] bootstrap.log 末尾:
powershell -NoProfile -Command "if (Test-Path bootstrap.log) { Get-Content bootstrap.log -Tail 25 } else { Write-Host '(不存在 - 引导程序没有运行)' }"
echo.
echo [6] watchdog.log 末尾:
powershell -NoProfile -Command "if (Test-Path watchdog.log) { Get-Content watchdog.log -Tail 25 } else { Write-Host '(不存在)' }"
echo.
echo [7] pet_run.log 末尾（桌宠本体输出）:
powershell -NoProfile -Command "if (Test-Path pet_run.log) { Get-Content pet_run.log -Tail 25 } else { Write-Host '(不存在)' }"
echo.
echo =======================================================
echo.
echo 正在打包存在的日志文件…
powershell -NoProfile -Command "$f = @('startup.log','bootstrap.log','watchdog.log','pet_run.log','pet_error.log','qt_startup.log') ^| Where-Object { Test-Path $_ }; if ($f.Count -gt 0) { Compress-Archive -Path $f -DestinationPath '诊断日志.zip' -Force; Write-Host ('已打包 ' + $f.Count + ' 个日志 ->' ' 诊断日志.zip') } else { Write-Host '没有任何日志文件' }"
echo.
echo 请把上面的窗口内容截图发给开发者（若已生成 诊断日志.zip 也可以发它）。
echo.
pause
