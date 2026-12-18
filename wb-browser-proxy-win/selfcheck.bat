@echo off
rem Double-click this for an environment self-check:
rem   Python, data folder writability, registry read/write, PAC service reachability.
call "%~dp0_run.bat" selfcheck
pause
exit /b 0
