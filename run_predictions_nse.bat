@echo off
REM ========================================================
REM Daily AI Direction + Rank Prediction Job - NSE 500 ONLY
REM ========================================================
REM Run this batch file daily via Windows Task Scheduler
REM Scheduled: 5:00 PM ET, after the 3:00 PM price load and indicator refreshes
REM ========================================================

echo.
echo ============================================
echo   Daily AI Prediction Job - NSE 500
echo   Started: %date% %time%
echo ============================================
echo.

REM Change to the script directory
cd /d "%~dp0"

REM Create logs directory if it doesn't exist
if not exist "logs" mkdir logs

REM Latest log, plus a dated copy kept for 30 days
set LOGFILE=logs\prediction_NSE_latest.log

REM Run the prediction job for NSE 500 only
echo Running NSE 500 prediction job...
echo Output will be saved to: %LOGFILE%
"%~dp0venv\Scripts\python.exe" daily_prediction_job.py --market "NSE 500" > "%LOGFILE%" 2>&1
set RC=%ERRORLEVEL%

REM Keep a dated copy so past runs can be investigated
for /f %%d in ('powershell -NoProfile -Command "Get-Date -Format yyyy-MM-dd"') do set RUNDATE=%%d
copy /y "%LOGFILE%" "logs\prediction_NSE_%RUNDATE%.log" >nul
forfiles /p logs /m prediction_NSE_2*.log /d -30 /c "cmd /c del @path" >nul 2>&1

REM Check if successful
if %RC% EQU 0 (
    echo.
    echo ============================================
    echo   NSE 500 Prediction Job Completed!
    echo   Finished: %date% %time%
    echo ============================================
    echo.
    echo [%date% %time%] SUCCESS: NSE 500 prediction job completed >> prediction_job.log
    echo Log file saved: %LOGFILE%
) else (
    echo.
    echo ============================================
    echo   ERROR: NSE 500 Prediction Job Failed!
    echo   Error Code: %RC%
    echo   Finished: %date% %time%
    echo ============================================
    echo.
    echo [%date% %time%] ERROR: NSE 500 prediction job failed with code %RC% >> prediction_job.log
    echo Error details in: %LOGFILE%
)

exit /b %RC%
