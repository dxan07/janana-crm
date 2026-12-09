@echo off
rem Creates a "JanAna CRM" shortcut on the Desktop for JanAnaCRM.exe in this folder.
set "EXE=%~dp0JanAnaCRM.exe"
powershell -NoProfile -ExecutionPolicy Bypass -Command ^
  "$d=[Environment]::GetFolderPath('Desktop'); $s=(New-Object -ComObject WScript.Shell).CreateShortcut((Join-Path $d 'JanAna CRM.lnk')); $s.TargetPath='%EXE%'; $s.WorkingDirectory='%~dp0'; $s.IconLocation='%EXE%,0'; $s.Save()"
echo.
echo Shortcut "JanAna CRM" created on the Desktop.
pause
