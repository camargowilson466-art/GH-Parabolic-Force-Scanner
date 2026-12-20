@echo off
cd /d "%~dp0"
py -3 GH_Parabolico_V10_FER.pyw
if errorlevel 1 python GH_Parabolico_V10_FER.pyw
pause
