@echo off
rem SPDX-License-Identifier: MPL-2.0
setlocal
pushd "%~dp0.." || exit /b 1
if exist ".venv\Scripts\python.exe" (
    ".venv\Scripts\python.exe" -m scripts.overcue_link probe
) else (
    python -m scripts.overcue_link probe
)
set "result=%errorlevel%"
popd
pause
exit /b %result%
