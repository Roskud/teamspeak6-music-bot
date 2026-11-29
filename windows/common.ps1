# VibeSpeak for Windows: paths and helpers shared by install.ps1, run.ps1 and vibespeak.ps1.
# Saved as UTF-8 with BOM: Windows PowerShell 5.1 reads scripts without BOM in the ANSI code page.

try { [Console]::OutputEncoding = [Text.Encoding]::UTF8 } catch { }
$ProgressPreference = 'SilentlyContinue'  # the progress bar makes Invoke-WebRequest very slow in PowerShell 5.1
[Net.ServicePointManager]::SecurityProtocol = [Net.ServicePointManager]::SecurityProtocol -bor [Net.SecurityProtocolType]::Tls12

$Root = Split-Path -Parent $PSScriptRoot
$BotDir = Join-Path $Root 'bot'
$ServerDir = Join-Path $Root 'server'
$LogDir = Join-Path $BotDir 'logs'
$PythonDir = Join-Path $BotDir 'python'
$Py = Join-Path $PythonDir 'python.exe'
$ConfigPath = Join-Path $BotDir 'bridge_config.json'
$TokenPath = Join-Path $BotDir 'yandex_token.txt'
$BotToml = Join-Path $BotDir 'bots\default\bot.toml'
$AudioBotMarker = Join-Path $BotDir '.audiobot_build'
$CredentialsPath = Join-Path $ServerDir 'credentials.txt'
$BridgeLog = Join-Path $LogDir 'bridge.log'
$RunScript = Join-Path $PSScriptRoot 'run.ps1'
$TaskName = 'VibeSpeak'
$ApiUrl = 'http://127.0.0.1:58913/api'
$Utf8NoBom = New-Object System.Text.UTF8Encoding($false)

function Write-Step([string]$Text) { Write-Host $Text -ForegroundColor Yellow }
function Write-Ok([string]$Text) { Write-Host $Text -ForegroundColor Green }
function Write-Warn([string]$Text) { Write-Host "[Внимание] $Text" -ForegroundColor Yellow }

function Write-TextFile([string]$Path, [string]$Text) {
    # без BOM: TS3AudioBot не читает TOML с BOM
    [IO.File]::WriteAllText($Path, $Text, $Utf8NoBom)
}

function Test-Admin {
    $principal = New-Object Security.Principal.WindowsPrincipal([Security.Principal.WindowsIdentity]::GetCurrent())
    return $principal.IsInRole([Security.Principal.WindowsBuiltInRole]::Administrator)
}

function Read-BridgeConfig {
    $settings = @{}
    if (Test-Path $ConfigPath) {
        try {
            $json = Get-Content -Path $ConfigPath -Raw -Encoding UTF8 | ConvertFrom-Json
            foreach ($property in $json.PSObject.Properties) { $settings[$property.Name] = $property.Value }
        } catch {
            Write-Warn "bridge_config.json не читается: $($_.Exception.Message)"
        }
    }
    return $settings
}

function Get-LocalServerPassword {
    if (Test-Path $CredentialsPath) {
        $match = Select-String -Path $CredentialsPath -Pattern '^\s*password\s*=\s*(\S+)' -Encoding UTF8 | Select-Object -First 1
        if ($match) { return $match.Matches[0].Groups[1].Value }
    }
    return $null
}

function Test-PortOpen([int]$Port) {
    $client = New-Object Net.Sockets.TcpClient
    try {
        $client.Connect('127.0.0.1', $Port)
        return $true
    } catch {
        return $false
    } finally {
        $client.Close()
    }
}

function Wait-Port([int]$Port, [int]$Seconds) {
    $deadline = (Get-Date).AddSeconds($Seconds)
    while ((Get-Date) -lt $deadline) {
        if (Test-PortOpen $Port) { return $true }
        Start-Sleep -Milliseconds 500
    }
    return $false
}

function Invoke-Native([string]$Exe, [string[]]$Arguments, [hashtable]$Environment = @{}, [switch]$Capture) {
    # Runs a console program in bot\ and returns its exit code; its output goes straight to the screen.
    # -Capture: returns the lines it printed instead (stderr is dropped).
    $saved = @{}
    foreach ($key in @($Environment.Keys) + 'PYTHONIOENCODING') {
        $saved[$key] = [Environment]::GetEnvironmentVariable($key, 'Process')
    }
    foreach ($key in $Environment.Keys) {
        [Environment]::SetEnvironmentVariable($key, [string]$Environment[$key], 'Process')
    }
    [Environment]::SetEnvironmentVariable('PYTHONIOENCODING', 'utf-8', 'Process')
    $oldPreference = $ErrorActionPreference
    $ErrorActionPreference = 'Continue'  # stderr of native programs must not stop the script
    Push-Location $BotDir
    try {
        if ($Capture) { return @(& $Exe @Arguments 2>$null) }
        & $Exe @Arguments | Out-Host
        return $LASTEXITCODE
    } finally {
        Pop-Location
        $ErrorActionPreference = $oldPreference
        foreach ($key in $saved.Keys) { [Environment]::SetEnvironmentVariable($key, $saved[$key], 'Process') }
    }
}

function Get-ScheduledVibeSpeak {
    return Get-ScheduledTask -TaskName $TaskName -ErrorAction SilentlyContinue
}

function Disconnect-Bots {
    # Clean TeamSpeak disconnect through the Web API (otherwise the bot hangs on the server until a timeout)
    try {
        $bots = Invoke-RestMethod -Uri "$ApiUrl/bot/list" -TimeoutSec 3
        foreach ($bot in @($bots)) {
            if ($null -ne $bot.Id) {
                try { Invoke-RestMethod -Uri "$ApiUrl/bot/use/$($bot.Id)/(/bot/disconnect)" -TimeoutSec 3 | Out-Null } catch { }
            }
        }
    } catch { }
}

function Get-VibeSpeakProcesses {
    # TS3AudioBot, the portable Python of the bridge and the local TeamSpeak server from this folder
    return @(Get-Process -ErrorAction SilentlyContinue | Where-Object {
            $_.Path -and $_.Path.StartsWith($Root, [StringComparison]::OrdinalIgnoreCase)
        })
}

function Stop-VibeSpeak {
    if (Get-ScheduledVibeSpeak) { Stop-ScheduledTask -TaskName $TaskName -ErrorAction SilentlyContinue }
    # the supervisor first, so that it does not restart the processes
    Get-CimInstance Win32_Process -Filter "Name = 'powershell.exe' OR Name = 'pwsh.exe'" -ErrorAction SilentlyContinue |
        Where-Object { $_.ProcessId -ne $PID -and $_.CommandLine -and $_.CommandLine -like "*$RunScript*" } |
        ForEach-Object { Stop-Process -Id $_.ProcessId -Force -ErrorAction SilentlyContinue }
    Disconnect-Bots
    Start-Sleep -Milliseconds 500
    Get-VibeSpeakProcesses | Stop-Process -Force -ErrorAction SilentlyContinue
}

function Start-VibeSpeak([switch]$Window) {
    if ((Get-ScheduledVibeSpeak) -and -not $Window) {
        Start-ScheduledTask -TaskName $TaskName
        return
    }
    $powershell = Join-Path $env:SystemRoot 'System32\WindowsPowerShell\v1.0\powershell.exe'
    Start-Process -FilePath $powershell -ArgumentList "-NoProfile -ExecutionPolicy Bypass -File `"$RunScript`" -Console" -WorkingDirectory $Root
}

function Wait-BridgeReady([long]$FromOffset, [int]$Seconds = 90) {
    # Reads bridge.log written after $FromOffset; -> @{ Bridge = connected to ServerQuery; Bot = main bot online }
    $result = @{ Bridge = $false; Bot = $false }
    $deadline = (Get-Date).AddSeconds($Seconds)
    while ((Get-Date) -lt $deadline -and -not ($result.Bridge -and $result.Bot)) {
        Start-Sleep -Seconds 1
        if (-not (Test-Path $BridgeLog)) { continue }
        try {
            $stream = New-Object IO.FileStream($BridgeLog, [IO.FileMode]::Open, [IO.FileAccess]::Read, [IO.FileShare]'ReadWrite, Delete')
            try {
                if ($stream.Length -lt $FromOffset) { $FromOffset = 0 }  # the log was rotated
                [void]$stream.Seek($FromOffset, [IO.SeekOrigin]::Begin)
                $text = (New-Object IO.StreamReader($stream, [Text.Encoding]::UTF8)).ReadToEnd()
            } finally {
                $stream.Dispose()
            }
        } catch {
            continue
        }
        if ($text -match 'Connected and listening') { $result.Bridge = $true }
        if ($text -match 'Main bot .* is online') { $result.Bot = $true }
    }
    return $result
}

function Get-LogLength {
    if (Test-Path $BridgeLog) { return (Get-Item $BridgeLog).Length }
    return 0
}
