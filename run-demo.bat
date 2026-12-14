@echo off
setlocal
cd /d "%~dp0"
if exist runtime-win-x64\python.exe (
  runtime-win-x64\python.exe app.py --open
  goto finish
)
where py >nul 2>nul
if errorlevel 1 goto fallback
py -3 app.py --open
goto finish
:fallback
python app.py --open
:finish
pause
