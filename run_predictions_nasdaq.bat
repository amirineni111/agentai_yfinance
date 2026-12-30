@echo off
REM ========================================================
REM Daily AI Direction + Rank Prediction Job - NASDAQ 100 ONLY
REM ========================================================
REM Run this batch file daily via Windows Task Scheduler
REM Scheduled: 7:30 PM ET, after the 5:30 PM price load and indicator refreshes
REM ========================================================

echo.
echo ============================================
echo   Daily AI Prediction Job - NASDAQ 100
echo   Started: %date% %time%
echo ============================================
echo.

REM Change to the script directory
cd /d "%~dp0"

REM Create logs directory if it doesn't exist
if not exist "logs" mkdir logs

REM Latest log, plus a dated copy kept for 30 days
set LOGFILE=logs\prediction_NASDAQ_latest.log

REM Run the prediction job for NASDAQ 100 only
echo Running NASDAQ 100 prediction job...
echo Output will be saved to: %LOGFILE%
"%~dp0venv\Scripts\python.exe" daily_prediction_job.py --market "NASDAQ 100" > "%LOGFILE%" 2>&1
set RC=%ERRORLEVEL%

REM Keep a dated copy so past runs can be investigated
for /f %%d in ('powershell -NoProfile -Command "Get-Date -Format yyyy-MM-dd"') do set RUNDATE=%%d
copy /y "%LOGFILE%" "logs\prediction_NASDAQ_%RUNDATE%.log" >nul
forfiles /p logs /m prediction_NASDAQ_2*.log /d -30 /c "cmd /c del @path" >nul 2>&1

REM Check if successful
if %RC% EQU 0 (
    echo.
    echo ============================================
    echo   NASDAQ 100 Prediction Job Completed!
    echo   Finished: %date% %time%
    echo ============================================
    echo.
    echo [%date% %time%] SUCCESS: NASDAQ 100 prediction job completed >> prediction_job.log
    echo Log file saved: %LOGFILE%
) else (
    echo.
    echo ============================================
    echo   ERROR: NASDAQ 100 Prediction Job Failed!
    echo   Error Code: %RC%
    echo   Finished: %date% %time%
    echo ============================================
    echo.
    echo [%date% %time%] ERROR: NASDAQ 100 prediction job failed with code %RC% >> prediction_job.log
    echo Error details in: %LOGFILE%
)

exit /b %RC%
