@echo off
rem Double-click this to uninstall: removes shortcuts and program files listed in
rem the install manifest. It does NOT touch the registry policy, and keeps backups.
rem To also delete settings and backups, run:  _run.bat uninstall --purge
call "%~dp0_run.bat" uninstall
pause
exit /b 0
