@echo off
setlocal
chcp 65001 >nul
set DEST=%LOCALAPPDATA%\ScriptTask
if not exist "%DEST%" mkdir "%DEST%"
tar -xf "%~dp0ScriptTask.zip" -C "%DEST%"
if errorlevel 1 (
  echo 解压失败，安装未完成。
  pause
  exit /b 1
)
powershell -NoProfile -ExecutionPolicy Bypass -Command "$w=New-Object -ComObject WScript.Shell; $s=$w.CreateShortcut([Environment]::GetFolderPath('Desktop')+'\ScriptTask.lnk'); $s.TargetPath=Join-Path $env:LOCALAPPDATA 'ScriptTask\ScriptTask.exe'; $s.WorkingDirectory=Join-Path $env:LOCALAPPDATA 'ScriptTask'; $s.IconLocation=(Join-Path $env:LOCALAPPDATA 'ScriptTask\ScriptTask.exe') + ',0'; $s.Description='ScriptTask desktop'; $s.Save()"
start "" "%LOCALAPPDATA%\ScriptTask\ScriptTask.exe"
exit /b 0
