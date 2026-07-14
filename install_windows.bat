@echo off
setlocal EnableDelayedExpansion
echo.
echo  ============================================================
echo   CRISIS INTELLIGENCE v4  --  Windows Setup
echo  ============================================================
echo.

SET PYTHON=

FOR %%D IN (D C E F) DO (
    IF EXIST "%%D:\anaconda\python.exe"  SET PYTHON=%%D:\anaconda\python.exe
    IF EXIST "%%D:\Anaconda3\python.exe" SET PYTHON=%%D:\Anaconda3\python.exe
    IF EXIST "%%D:\anaconda3\python.exe" SET PYTHON=%%D:\anaconda3\python.exe
)

IF EXIST "%USERPROFILE%\anaconda3\python.exe" SET PYTHON=%USERPROFILE%\anaconda3\python.exe
IF EXIST "%USERPROFILE%\Anaconda3\python.exe" SET PYTHON=%USERPROFILE%\Anaconda3\python.exe

IF "!PYTHON!"=="" (
    echo [ERROR] Anaconda not found. Please use Anaconda Prompt manually:
    echo   pip install -r requirements.txt
    echo   python main.py
    pause
    EXIT /B 1
)

echo [OK] Found: !PYTHON!
echo.
echo Installing packages...
"!PYTHON!" -m pip install fastapi uvicorn httpx pandas numpy scikit-learn shapely scipy alphashape apscheduler python-dotenv jinja2 aiofiles

echo.
echo  Done! Now run:
echo    "!PYTHON!" main.py
echo.
pause
