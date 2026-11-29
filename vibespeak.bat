@echo off
chcp 65001 >nul
rem Управление VibeSpeak: vibespeak status ^| logs ^| check ^| start ^| stop ^| restart ^| config ^| token ^| update
powershell -NoProfile -ExecutionPolicy Bypass -File "%~dp0windows\vibespeak.ps1" %*
