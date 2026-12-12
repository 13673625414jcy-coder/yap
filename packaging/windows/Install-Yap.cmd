@echo off
setlocal EnableExtensions DisableDelayedExpansion
title Yap - Windows Preview
pushd "%~dp0" || exit /b 1
echo Installing Yap for the current Windows user.
echo Keep this folder in place. No administrator access is needed.
if not exist ".agents\plugins\marketplace.json" goto missing_files
if not exist "plugins\conversation-map\mcp.json" goto missing_files

python.exe -I -c "import sys; sys.exit(sys.version_info < (3, 9))"
if errorlevel 1 goto missing_python
set "CLI=codex.exe"
where.exe codex.exe >nul 2>&1
if errorlevel 1 set "CLI=codex.cmd"
where.exe %CLI% >nul 2>&1
if errorlevel 1 goto missing_codex

call %CLI% plugin marketplace add .
if errorlevel 1 goto failed
call %CLI% plugin add conversation-map@conversation-map-local
if errorlevel 1 goto failed
echo.
echo Codex accepted the install. Restart the desktop app, then open Yap in a local chat.
popd
pause
exit /b 0

:missing_files
echo Extract the entire ZIP first, including the .agents and plugins folders.
goto failed
:missing_python
echo Python 3.9 or later is required. Add python.exe to PATH and try again.
goto failed
:missing_codex
echo Install the Windows Codex CLI and add codex.exe or codex.cmd to PATH.
:failed
echo.
echo Installation did not finish. See README.md for troubleshooting.
popd
pause
exit /b 1
