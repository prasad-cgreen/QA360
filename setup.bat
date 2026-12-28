@echo off
rem QA360: one-time setup on a new machine (after copying/unzipping the project folder).
rem Needs Python 3.14 and Node.js 24 installed (both "Add to PATH"). Creates backend\.venv and frontend\node_modules.
rem Afterwards start the app with:  npm run dev   (from this folder)

setlocal
cd /d "%~dp0"

where python >nul 2>nul || (echo Python not found. Install Python 3.14 from python.org and tick "Add python.exe to PATH". & goto :fail)
where npm >nul 2>nul || (echo Node.js not found. Install Node.js 24 LTS from nodejs.org. & goto :fail)
python --version
node --version

echo.
echo [1/2] Backend: creating backend\.venv and installing packages...
if exist backend\.venv\Scripts\python.exe (
    echo backend\.venv already exists, reusing it.
) else (
    python -m venv backend\.venv || goto :fail
)
backend\.venv\Scripts\python.exe -m pip install --upgrade pip || goto :fail
backend\.venv\Scripts\python.exe -m pip install -r backend\requirements-dev.txt || goto :fail

echo.
echo [2/2] Frontend: installing packages...
call npm --prefix frontend ci || goto :fail

echo.
echo Setup complete. Start the app with:   npm run dev
echo Then open http://localhost:5173
pause
exit /b 0

:fail
echo.
echo Setup FAILED. See the message above.
pause
exit /b 1
