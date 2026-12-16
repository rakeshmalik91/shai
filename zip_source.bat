@echo off
set "SOURCE_DIR=."
set "ZIP_NAME=shai.zip"
set "TEMP_DIR=%TEMP%\zip_stage_%RANDOM%%RANDOM%"

mkdir "%TEMP_DIR%"
robocopy "%SOURCE_DIR%" "%TEMP_DIR%" *.py *.md *.json /S /XD __pycache__ .pytest_cache /NFL /NDL /NJH /NJS /NC /NS /NP

powershell -NoProfile -ExecutionPolicy Bypass -Command "Compress-Archive -Path '%TEMP_DIR%\*' -DestinationPath '%ZIP_NAME%' -Force"

rmdir /s /q "%TEMP_DIR%"

echo Created %ZIP_NAME%
pause
