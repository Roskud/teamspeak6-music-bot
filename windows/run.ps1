<#
.SYNOPSIS
    Запускает VibeSpeak (TS3AudioBot + шлюз, при необходимости локальный сервер TeamSpeak) и следит за ними.
.DESCRIPTION
    Если какой-то процесс завершился, перезапускает все через 5 секунд. Используется задачей
    Планировщика «VibeSpeak» и start.bat (с ключом -Console — показывает лог шлюза в окне).
#>
param([switch]$Console)

$ErrorActionPreference = 'Continue'
. (Join-Path $PSScriptRoot 'common.ps1')

New-Item -ItemType Directory -Force -Path $LogDir | Out-Null
$SupervisorLog = Join-Path $LogDir 'supervisor.log'
$script:LogReader = $null

function Write-Supervisor([string]$Text) {
    $line = "$(Get-Date -Format 'yyyy-MM-dd HH:mm:ss') $Text"
    Add-Content -Path $SupervisorLog -Value $line -Encoding UTF8
    if ($Console) { Write-Host $line -ForegroundColor DarkGray }
}

function Show-BridgeLog {
    if (-not $Console) { return }
    if (-not $script:LogReader -and (Test-Path $BridgeLog)) {
        $stream = New-Object IO.FileStream($BridgeLog, [IO.FileMode]::Open, [IO.FileAccess]::Read, [IO.FileShare]'ReadWrite, Delete')
        [void]$stream.Seek(0, [IO.SeekOrigin]::End)
        $script:LogReader = New-Object IO.StreamReader($stream, [Text.Encoding]::UTF8)
    }
    if ($script:LogReader) {
        while ($null -ne ($line = $script:LogReader.ReadLine())) { Write-Host $line }
    }
}

function Start-Child([string]$File, [string]$Arguments, [string]$WorkDir) {
    $parameters = @{ FilePath = $File; WorkingDirectory = $WorkDir; WindowStyle = 'Hidden'; PassThru = $true }
    if ($Arguments) { $parameters['ArgumentList'] = $Arguments }
    return Start-Process @parameters
}

function Stop-Children([object[]]$Processes) {
    Disconnect-Bots
    foreach ($process in $Processes) {
        if ($process -and -not $process.HasExited) { Stop-Process -Id $process.Id -Force -ErrorAction SilentlyContinue }
    }
}

$others = @(Get-CimInstance Win32_Process -Filter "Name = 'powershell.exe' OR Name = 'pwsh.exe'" -ErrorAction SilentlyContinue |
        Where-Object { $_.ProcessId -ne $PID -and $_.CommandLine -and $_.CommandLine -like "*$RunScript*" })
if ($others.Count -or (Test-PortOpen 58913)) {  # 58913: Web API of an already running TS3AudioBot
    Write-Host 'VibeSpeak уже запущен (vibespeak status). Остановить: vibespeak stop' -ForegroundColor Yellow
    if ($Console) { Start-Sleep -Seconds 5 }
    exit 0
}
# процессы, оставшиеся после закрытия окна прошлого запуска
Get-VibeSpeakProcesses | Stop-Process -Force -ErrorAction SilentlyContinue

if ($Console) {
    $Host.UI.RawUI.WindowTitle = 'VibeSpeak — TeamSpeak MusicBot (Ctrl+C — остановить)'
    Write-Host 'VibeSpeak работает. Это окно показывает лог шлюза; Ctrl+C или закрытие окна — остановка.' -ForegroundColor Green
}

$children = @()
try {
    while ($true) {
        $config = Read-BridgeConfig
        $server = $null
        if ($config['local_server'] -and -not (Test-PortOpen 10011)) {
            $password = Get-LocalServerPassword
            $server = Start-Child (Join-Path $ServerDir 'ts3server.exe') "license_accepted=1 serveradmin_password=$password" $ServerDir
            Write-Supervisor "Запущен локальный сервер TeamSpeak (PID $($server.Id))"
            if (-not (Wait-Port 10011 40)) { Write-Supervisor 'Сервер TeamSpeak не открыл порт 10011 за 40 секунд' }
        }
        $audiobot = Start-Child (Join-Path $BotDir 'TS3AudioBot.exe') '--non-interactive' $BotDir
        $bridge = Start-Child $Py "-u ym_bridge.py --log-file `"$BridgeLog`"" $BotDir
        $children = @($bridge, $audiobot, $server)
        Write-Supervisor "Запущены TS3AudioBot (PID $($audiobot.Id)) и шлюз (PID $($bridge.Id))"

        while (-not $audiobot.HasExited -and -not $bridge.HasExited -and (-not $server -or -not $server.HasExited)) {
            Show-BridgeLog
            Start-Sleep -Seconds 1
        }
        Show-BridgeLog
        Write-Supervisor 'Один из процессов завершился: перезапуск через 5 секунд (подробности — bot\logs)'
        Stop-Children $children
        Start-Sleep -Seconds 5
    }
} finally {
    Stop-Children $children
    if ($script:LogReader) { $script:LogReader.Dispose() }
}
