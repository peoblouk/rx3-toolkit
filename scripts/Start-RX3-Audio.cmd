@echo off
rem SPDX-License-Identifier: MPL-2.0
setlocal
pushd "%~dp0.." || exit /b 1
".venv\Scripts\python.exe" -u -m scripts.rx3_audio %*
set "result=%errorlevel%"
popd
if not "%result%"=="0" pause
exit /b %result%
