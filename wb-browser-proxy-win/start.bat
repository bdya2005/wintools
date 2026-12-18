@echo off
rem Double-click this to start the UI service and open the page in your browser.
rem The service keeps running in the background; this window closes by itself.
call "%~dp0_run.bat" start
if errorlevel 1 pause
exit /b 0
