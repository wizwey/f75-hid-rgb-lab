@echo off
cd /d "%~dp0"
title F75 HID RGB Lab
echo Starting F75 HID RGB Lab (unofficial learning tool) at http://127.0.0.1:8750 ...
echo Keep this window open while using the panel. Press Ctrl+C to stop.
echo.
where python >nul 2>&1
if not errorlevel 1 (
    python "%~dp0server.py"
    goto done
)
where py >nul 2>&1
if not errorlevel 1 (
    py -3 "%~dp0server.py"
    goto done
)
echo [ERROR] Python 3 not found in PATH. Please install Python 3.10+.
pause
exit /b 1

:done
if errorlevel 1 (
    echo.
    echo [ERROR] Failed to start server.py. Check Python and USB connection.
    pause
)
