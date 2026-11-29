@echo off
chcp 65001 >nul
title Start TeamSpeak Server and VibeSpeak
echo ============================================================
echo   Запуск локального TeamSpeak сервера и VibeSpeak
echo ============================================================

cd /d "%~dp0"
echo 1. Запуск сервера TeamSpeak...
start "" call start_server.bat

echo Ожидание инициализации сервера (4 сек)...
timeout /t 4 /nobreak >nul

echo 2. Запуск VibeSpeak...
start "VibeSpeak Console" call start_bot.bat

echo.
echo ============================================================
echo  Сервер запущен: localhost:9987
echo  Веб-интерфейс бота: http://localhost:58913
echo  Первый запуск: окно сервера покажет пароль serveradmin и ключ
echo  привилегий. Пароль впишите в server\credentials.txt
echo  ^(шаблон: server\credentials.example.txt^) и перезапустите бота.
echo ============================================================
pause
