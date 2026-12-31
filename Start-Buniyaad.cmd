@echo off
setlocal
cd /d "%~dp0"
if not exist backend\.venv\Scripts\python.exe (
  py -3 -m venv backend\.venv || goto failed
)
if not exist backend\.venv\.forge-voice-ready (
  backend\.venv\Scripts\python.exe -m pip install -e ".\backend[docs,browser,voice]" || goto failed
  echo ready>backend\.venv\.forge-voice-ready
)
if not exist desktop\node_modules\electron\dist\electron.exe (
  call npm ci --prefix desktop --include=dev || goto failed
)
if not exist frontend\node_modules\.bin\vite.cmd (
  call npm ci --prefix frontend --include=dev || goto failed
)
call npm run build --prefix frontend || goto failed
call npm start --prefix desktop || goto failed
exit /b 0
:failed
echo Startup failed. Check Python 3.12 or 3.13, Node 24, npm and internet access. See START-HERE.md.
pause
exit /b 1
