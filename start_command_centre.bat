@echo off
setlocal
cd /d "%~dp0"
py -3.12 run_command_centre.py %*
