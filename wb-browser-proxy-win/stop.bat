@echo off
rem Double-click this to stop the background UI service.
rem It does NOT change the browser proxy policy itself.
call "%~dp0_run.bat" stop
if errorlevel 1 pause
exit /b 0
