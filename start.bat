@echo off
chcp 65001 >nul
rem Запуск VibeSpeak в этом окне (лог шлюза на экране, Ctrl+C - остановка).
powershell -NoProfile -ExecutionPolicy Bypass -File "%~dp0windows\run.ps1" -Console
