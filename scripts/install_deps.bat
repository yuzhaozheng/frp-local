@echo off
chcp 65001 >nul
cd /d "%~dp0.."
echo 正在安装可选依赖 paramiko（用于 SSH 观测服务器）...
where python >nul 2>nul
if not errorlevel 1 goto use_python
where py >nul 2>nul
if not errorlevel 1 goto use_py
echo 未找到 Python，请先安装 Python 3.8 及以上版本并勾选 Add to PATH。
pause
exit /b 1

:use_python
python -m pip install -r requirements.txt
if errorlevel 1 goto failed
goto success

:use_py
py -3 -m pip install -r requirements.txt
if errorlevel 1 goto failed
goto success

:failed
echo.
echo 安装失败或未安装成功。可稍后手动执行：python -m pip install -r requirements.txt
pause
exit /b 1

:success
echo.
echo 依赖安装完成。如果面板正在运行，请重启面板后生效。
pause
exit /b 0
