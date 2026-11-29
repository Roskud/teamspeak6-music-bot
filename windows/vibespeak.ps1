<#
.SYNOPSIS
    Управление VibeSpeak на Windows: vibespeak.bat <команда>.
#>
param([Parameter(Position = 0)][string]$Command = 'help')

$ErrorActionPreference = 'Continue'
. (Join-Path $PSScriptRoot 'common.ps1')

function Show-Help {
    Write-Host 'Команды управления VibeSpeak:'
    Write-Host '  vibespeak status     — статус бота'
    Write-Host '  vibespeak logs       — лог шлюза в реальном времени (Ctrl+C — выход)'
    Write-Host '  vibespeak check      — проверить пароль ServerQuery, TS3AudioBot и токен'
    Write-Host '  vibespeak start      — запустить бота'
    Write-Host '  vibespeak stop       — остановить бота'
    Write-Host '  vibespeak restart    — перезапустить бота'
    Write-Host '  vibespeak config     — изменить адрес сервера и пароль serveradmin'
    Write-Host '  vibespeak token      — изменить токен Яндекс.Музыки'
    Write-Host '  vibespeak admin-key  — создать ключ привилегий Server Admin'
    Write-Host '  vibespeak update     — обновить VibeSpeak (настройки сохраняются)'
    Write-Host '  vibespeak uninstall  — убрать автозапуск и остановить бота'
}

function Invoke-Bridge([string[]]$Arguments) {
    if (-not (Test-Path $Py)) { Write-Warn 'VibeSpeak не установлен: запустите install.bat'; exit 1 }
    return Invoke-Native $Py (@('ym_bridge.py') + $Arguments)
}

function Edit-AndRestart([string]$Path, [string]$CheckArgument) {
    if (-not (Test-Path $Path)) { Write-TextFile $Path '' }
    Start-Process -FilePath 'notepad.exe' -ArgumentList "`"$Path`"" -Wait
    [void](Invoke-Bridge @($CheckArgument))
    Stop-VibeSpeak
    Start-VibeSpeak
    Write-Ok 'VibeSpeak перезапущен с новыми настройками.'
}

switch ($Command.ToLower()) {
    'status' {
        $task = Get-ScheduledVibeSpeak
        if ($task) { Write-Host "Автозапуск: задача $TaskName ($($task.State))" } else { Write-Host 'Автозапуск: выключен' }
        $processes = Get-VibeSpeakProcesses
        if ($processes.Count) {
            Write-Ok "Работает: $(($processes | ForEach-Object { "$($_.ProcessName) (PID $($_.Id))" }) -join ', ')"
        } else {
            Write-Warn 'VibeSpeak не запущен (vibespeak start)'
        }
        [void](Invoke-Bridge @('--check'))
    }
    'logs' {
        if (-not (Test-Path $BridgeLog)) { Write-Warn "Лога ещё нет: $BridgeLog"; exit 1 }
        Get-Content -Path $BridgeLog -Tail 60 -Wait -Encoding UTF8
    }
    'check' { exit (Invoke-Bridge @('--check')) }
    'start' {
        if ((Get-VibeSpeakProcesses).Count) { Write-Host 'VibeSpeak уже запущен.' }
        else { Start-VibeSpeak; Write-Ok 'VibeSpeak запущен.' }
    }
    'stop' { Stop-VibeSpeak; Write-Ok 'VibeSpeak остановлен.' }
    'restart' { Stop-VibeSpeak; Start-VibeSpeak; Write-Ok 'VibeSpeak перезапущен.' }
    'config' { Edit-AndRestart $ConfigPath '--check-query' }
    'token' { Edit-AndRestart $TokenPath '--check-token' }
    'admin-key' { exit (Invoke-Bridge @('--create-admin-key')) }
    'version' { exit (Invoke-Bridge @('--version')) }
    'update' {
        Write-Step 'Загрузка последней версии VibeSpeak с GitHub...'
        $zip = Join-Path $env:TEMP 'vibespeak-update.zip'
        $unpacked = Join-Path $env:TEMP 'vibespeak-update'
        Invoke-WebRequest -Uri 'https://github.com/Roskud/teamspeak6-music-bot/archive/refs/heads/main.zip' -OutFile $zip -UseBasicParsing
        if (Test-Path $unpacked) { Remove-Item $unpacked -Recurse -Force }
        Expand-Archive -Path $zip -DestinationPath $unpacked -Force
        $source = Get-ChildItem -Path $unpacked -Directory | Select-Object -First 1
        Stop-VibeSpeak
        # в архиве нет настроек, токена и bot.toml: копирование их не трогает
        Copy-Item -Path (Join-Path $source.FullName '*') -Destination $Root -Recurse -Force
        Remove-Item $zip, $unpacked -Recurse -Force
        $powershell = Join-Path $env:SystemRoot 'System32\WindowsPowerShell\v1.0\powershell.exe'
        & $powershell -NoProfile -ExecutionPolicy Bypass -File (Join-Path $PSScriptRoot 'install.ps1') -NonInteractive -Autostart $(if (Get-ScheduledVibeSpeak) { 'yes' } else { 'no' })
    }
    'uninstall' {
        Stop-VibeSpeak
        if (Get-ScheduledVibeSpeak) { Unregister-ScheduledTask -TaskName $TaskName -Confirm:$false }
        Write-Ok "Автозапуск убран, бот остановлен. Чтобы удалить VibeSpeak полностью, удалите папку $Root"
    }
    default { Show-Help }
}
