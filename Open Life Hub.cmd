@echo off
setlocal
cd /d "%~dp0"
title Life Hub
python -m lifeai desktop
if errorlevel 1 (
  echo.
  echo Life Hub could not start. Check the message above for the reason.
  pause
)
