@echo off
rem Freefall sesli asistan (konsol surumu). Yeni arayuz: freefall-gui.cmd
chcp 65001 >nul
title Freefall Sesli Asistan
setlocal
set "FREEFALL_LOCAL_LIVE=1"
set "FREEFALL_CONFIRMATIONS=false"
set "FREEFALL_VOICE_WAKE=1"
set "FREEFALL_MIC_DEVICE=Realtek"
"C:\Users\ybmsp\ai-workspace\freefall\.venv\Scripts\python.exe" "C:\Users\ybmsp\ai-workspace\freefall\freefall_voice_daemon.py"
echo.
echo Freefall sesli asistan kapandi. Kapatmak icin bir tusa basin...
pause >nul
