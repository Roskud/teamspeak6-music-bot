@echo off
chcp 65001 >nul
title VibeSpeak - TeamSpeak 6 MusicBot (Yandex.Music ^& Radio)
cd /d "%~dp0bot"

echo ============================================================
echo   Запуск VibeSpeak (Яндекс.Музыка и Радио)
echo ============================================================

rem --- Python 3 ---
set "PY="
python -c "import sys; sys.exit(sys.version_info < (3, 7))" >nul 2>nul && set "PY=python"
if not defined PY (
    py -3 -c "import sys" >nul 2>nul && set "PY=py -3"
)
if not defined PY (
    echo [ОШИБКА] Python 3 не найден. Установите Python 3.8+ с https://www.python.org/downloads/
    echo          и при установке отметьте "Add python.exe to PATH".
    pause
    exit /b 1
)

rem --- Python-зависимости шлюза (yandex-music, paramiko) ---
%PY% -c "import yandex_music" >nul 2>nul
if errorlevel 1 (
    echo [1/3] Установка Python-зависимостей из requirements.txt...
    %PY% -m pip install --user -r "%~dp0requirements.txt"
)

rem --- ffmpeg ---
if not exist "ffmpeg.exe" (
    where ffmpeg >nul 2>nul || (
        echo [ВНИМАНИЕ] ffmpeg.exe не найден: без него бот не сможет играть музыку.
        echo            Скачайте сборку для Windows ^(ссылки на https://ffmpeg.org/download.html^)
        echo            и положите ffmpeg.exe в папку bot\
    )
)

rem --- Конфигурация бота: создаётся из шаблона, TS3AudioBot допишет в неё ключ идентичности ---
if not exist "bots\default\bot.toml" copy /y "bots\default\bot.example.toml" "bots\default\bot.toml" >nul

echo [2/3] Запуск шлюза Яндекс.Музыки (отдельное окно)...
start "YandexMusicBridge" cmd /k %PY% ym_bridge.py

echo [3/3] Запуск TS3AudioBot...
TS3AudioBot.exe --non-interactive
pause
