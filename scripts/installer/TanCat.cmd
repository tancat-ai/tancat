@echo off
rem Start TanCat. Everything real happens in bootstrap.ps1: uv, the tool, Chromium, the app.
rem No prompts here, and no console window that closes on an error - the script prints the
rem three sentences a buyer needs and pauses only when it failed.
setlocal
powershell.exe -NoProfile -ExecutionPolicy Bypass -File "%~dp0bootstrap.ps1" %*
if errorlevel 1 (
  echo.
  echo Press any key to close this window.
  pause >nul
)
endlocal
