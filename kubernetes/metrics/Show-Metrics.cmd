@echo off
REM TaskFlow metrics: one-window CMD demonstration after minikube and port forwards are ready.
chcp 65001 >nul
cd /d "%~dp0..\.."
mode con cols=112 lines=36 >nul
title TaskFlow metrics - CMD demonstration
cls
echo TaskFlow metrics: Victoria Metrics, vmagent, PostgreSQL exporter, business metrics
echo.
echo Running all checks in this CMD window.
echo.
ping -n 8 127.0.0.1 >nul
pwsh -NoProfile -File ".\kubernetes\metrics\Show-Metrics.ps1" -PauseSeconds 7 %*
if errorlevel 1 (
    echo.
    echo Demonstration failed. Check the output above.
    exit /b 1
)
echo.
echo Demonstration finished successfully.
