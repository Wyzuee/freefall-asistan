@echo off
rem Freefall MCP sunucusu (OpenCode, stdio). OpenCode'da AKTIF olan modeli kullanir;
rem model ekran goruntusu desteklemiyorsa gorsel destekli evren modeline duser.
setlocal
"C:\Users\ybmsp\ai-workspace\freefall\.venv\Scripts\python.exe" "C:\Users\ybmsp\ai-workspace\freefall\freefall_mcp_launch.py" %*
