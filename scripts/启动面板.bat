@echo off
chcp 65001 >nul
cd /d "%~dp0.."
echo 正在启动 FRP 隧道台...（保持这个窗口打开；关闭窗口或按 Ctrl+C 退出面板，已启动的 frpc 不会被强制关闭）
set "PY_CMD="
where python >nul 2>nul
if not errorlevel 1 set "PY_CMD=python"
if not defined PY_CMD (
  where py >nul 2>nul
  if not errorlevel 1 set "PY_CMD=py -3"
)
if not defined PY_CMD (
  for /d %%D in ("%LOCALAPPDATA%\Programs\Python\Python3*") do if exist "%%~fD\python.exe" set "PY_CMD="%%~fD\python.exe""
)
if not defined PY_CMD (
  for /d %%D in ("%ProgramFiles%\Python3*") do if exist "%%~fD\python.exe" set "PY_CMD="%%~fD\python.exe""
)
if not defined PY_CMD (
  for /d %%D in ("C:\Python3*") do if exist "%%~fD\python.exe" set "PY_CMD="%%~fD\python.exe""
)
if not defined PY_CMD goto nopython
%PY_CMD% "%~dp0..\frp_manager.py"
if errorlevel 1 pause
exit /b 0

:nopython
echo.
echo 未找到 Python，请先安装 Python 3.8 及以上版本并勾选 Add to PATH。
echo 如果已经安装，可以在命令行执行 where python 查看路径。
pause
exit /b 1
