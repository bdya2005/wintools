@echo off
rem Double-click this to install: copy to LOCALAPPDATA\Programs and create
rem shortcuts on the Desktop and in the Start Menu.
call "%~dp0_run.bat" install
if errorlevel 1 pause
exit /b 0
