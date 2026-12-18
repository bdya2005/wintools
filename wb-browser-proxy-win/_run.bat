@echo off
rem ===========================================================================
rem  _run.bat -- find Python, then hand the action over to wb-proxy-win.py
rem
rem  WHY THERE IS NO CHINESE IN THIS FILE:
rem    cmd.exe reads a .bat byte-by-byte using the *current code page*. Chinese
rem    text saved as UTF-8 turns into garbage under a GBK code page, and can even
rem    break parsing. So all .bat files here are pure ASCII; every user-facing
rem    Chinese message is printed by Python instead (see the chcp below).
rem
rem  Normally you do not run this directly -- use start.bat / stop.bat / etc.
rem    _run.bat status        show current state
rem    _run.bat on            enable proxy (per current settings)
rem    _run.bat off           switch browser to direct
rem    _run.bat list          list backups
rem    _run.bat restore <n>   restore one backup
rem    _run.bat selfcheck     environment self-check
rem    _run.bat install       install to this machine
rem    _run.bat uninstall     remove installed files
rem ===========================================================================
chcp 65001 >nul 2>nul
cd /d "%~dp0"
set "PYEXE="
set "PYARG="
call :findpy
if not defined PYEXE goto NOPY

"%PYEXE%" %PYARG% "%~dp0wb-proxy-win.py" %*
exit /b %errorlevel%

rem ------------------------------------------------------------- find Python
:findpy
rem 1) the "py" launcher (shipped with the python.org installer; most reliable)
for /f "delims=" %%P in ('where py.exe 2^>nul') do if not defined PYEXE (
  set "PYEXE=%%~fP"
  set "PYARG=-3"
)
rem 2) python on PATH
if not defined PYEXE for /f "delims=" %%P in ('where python.exe 2^>nul') do if not defined PYEXE set "PYEXE=%%~fP"
if not defined PYEXE for /f "delims=" %%P in ('where python3.exe 2^>nul') do if not defined PYEXE set "PYEXE=%%~fP"
rem 3) common install locations as a fallback
if not defined PYEXE for /d %%D in ("%LOCALAPPDATA%\Programs\Python\Python3*") do if exist "%%~fD\python.exe" set "PYEXE=%%~fD\python.exe"
if not defined PYEXE for /d %%D in ("C:\Python3*") do if exist "%%~fD\python.exe" set "PYEXE=%%~fD\python.exe"
if not defined PYEXE for /d %%D in ("%ProgramFiles%\Python3*") do if exist "%%~fD\python.exe" set "PYEXE=%%~fD\python.exe"
exit /b 0

rem ------------------------------------------------------------ no Python found
:NOPY
echo.
echo  [!] Python 3 not found on this machine.
echo.
echo      This tool needs Python 3. Install it first, then run this again:
echo        - python.org/downloads   ^(tick "Add python.exe to PATH"^)
echo        - or Microsoft Store: search "Python 3"
echo.
echo      Details are in README.html / README.md ^(in Chinese^).
echo.
if exist "%~dp0README.html" start "" "%~dp0README.html"
pause
exit /b 1
