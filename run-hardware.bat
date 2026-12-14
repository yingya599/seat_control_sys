@echo off
setlocal
cd /d "%~dp0"
if not exist hardware.json (
  copy hardware.example.json hardware.json >nul
  echo Created hardware.json. Edit the serial port and light source before running again.
  pause
  exit /b 1
)
if exist runtime-win-x64\python.exe (
  runtime-win-x64\python.exe app.py --config hardware.json --db hardware.sqlite3 --open
  goto finish
)
where py >nul 2>nul
if errorlevel 1 (
  python -m pip install --no-index --find-links wheels pyserial==3.5 paho-mqtt==2.1.0
  if errorlevel 1 goto finish
  python app.py --config hardware.json --db hardware.sqlite3 --open
) else (
  py -3 -m pip install --no-index --find-links wheels pyserial==3.5 paho-mqtt==2.1.0
  if errorlevel 1 goto finish
  py -3 app.py --config hardware.json --db hardware.sqlite3 --open
)
:finish
pause
