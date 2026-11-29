@echo off
chcp 65001 >nul
rem Установка VibeSpeak: скачивает компоненты, настраивает подключение и автозапуск.
powershell -NoProfile -ExecutionPolicy Bypass -File "%~dp0windows\install.ps1" %*
echo.
pause
