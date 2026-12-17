' Start FRP Tunnel Manager in background (no console window)
Set fso = CreateObject("Scripting.FileSystemObject")
baseDir = fso.GetParentFolderName(WScript.ScriptFullName)
Set shell = CreateObject("WScript.Shell")
shell.CurrentDirectory = baseDir
script = baseDir & "\frp_manager.py"

rc = shell.Run("cmd /c where pythonw.exe >nul 2>nul", 0, True)
If rc = 0 Then
    shell.Run "pythonw.exe """ & script & """", 0, False
Else
    rc = shell.Run("cmd /c where pyw.exe >nul 2>nul", 0, True)
    If rc = 0 Then
        shell.Run "pyw.exe -3 """ & script & """", 0, False
    Else
        MsgBox "未找到 pythonw.exe 或 pyw.exe，请先双击 启动面板.bat 查看提示，或安装 Python 并勾选 Add to PATH。", 16, "FRP 隧道台"
    End If
End If
