@echo off
rem Freefall Asistan (GUI) baslatici. Argumanlar python'a gecilir: --tray ise gizli baslar.
setlocal
start "" "C:\Users\ybmsp\ai-workspace\freefall\.venv\Scripts\pythonw.exe" "C:\Users\ybmsp\ai-workspace\freefall\freefall_gui.py" %*
