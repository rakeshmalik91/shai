@echo off
rem Run all Shai tests and write reports under test\ (Windows cmd equivalent
rem of run_all_tests.sh). Prefers py -3, then python, then python3.
setlocal
cd /d "%~dp0"
where py >nul 2>&1 && py -3 test\run_tests.py %*
if %errorlevel%==0 goto :eof
where python >nul 2>&1 && python test\run_tests.py %*
if %errorlevel%==0 goto :eof
where python3 >nul 2>&1 && python3 test\run_tests.py %*
if %errorlevel%==0 goto :eof
echo error: no Python interpreter found (looked for py, python, python3) 1>&2
exit /b 127
