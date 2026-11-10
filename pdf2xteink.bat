@echo off
setlocal
rem Drag one or more PDFs onto this file. Each EPUB is written next to its PDF.
rem
rem To collect the EPUBs in one folder instead (e.g. calibre's auto-add folder),
rem put the folder here, e.g.  set "OUT_DIR=C:\Users\me\calibre-auto-add"
set "OUT_DIR="
rem Python to run. Use the full path to python.exe if "python" is not found when
rem this file is started from Explorer.
set "PYTHON=python"

if "%~1"=="" goto :usage
set "PYTHONIOENCODING=utf-8"
set "EXTRA="
if defined OUT_DIR set EXTRA=--out-dir "%OUT_DIR%"
"%PYTHON%" "%~dp0pdf2xteink.py" %EXTRA% %*
if errorlevel 1 echo. & echo Some files failed - see the messages above.
goto :end

:usage
echo Drag one or more PDF files onto pdf2xteink.bat to convert them.

:end
echo.
pause
