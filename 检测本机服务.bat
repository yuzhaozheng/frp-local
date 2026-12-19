@echo off
chcp 65001 >nul
echo 正在检测本机端口 8788 / 7863 / 9000 的监听进程...
echo.
powershell -NoProfile -ExecutionPolicy Bypass -Command "$ports = 8788,7863,9000; foreach ($p in $ports) { $owned = Get-NetTCPConnection -LocalPort $p -State Listen -ErrorAction SilentlyContinue | Select-Object -ExpandProperty OwningProcess -Unique; if (-not $owned) { Write-Host ('Port ' + $p + ': no listener'); Write-Host ''; continue }; foreach ($procId in $owned) { $proc = Get-CimInstance Win32_Process -Filter ('ProcessId=' + $procId); Write-Host ('Port ' + $p + '  PID ' + $procId); Write-Host ('  Name: ' + $proc.Name); Write-Host ('  Exe : ' + $proc.ExecutablePath); Write-Host ('  Cmd : ' + $proc.CommandLine); Write-Host '' } }"
echo ---- Docker ----
where docker >nul 2>nul
if errorlevel 1 (
  echo docker command not found
) else (
  docker ps -a --format "table {{.Names}}	{{.Image}}	{{.Status}}	{{.Ports}}"
)
echo.
echo 请把以上输出截图或复制发给 Claude。
pause
