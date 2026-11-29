<#
.SYNOPSIS
    Установка VibeSpeak (музыкальный бот TeamSpeak) на Windows.
.DESCRIPTION
    Скачивает с официальных сайтов TS3AudioBot, портативный Python (не меняет систему) и ffmpeg,
    настраивает подключение к серверу TeamSpeak с проверкой пароля serveradmin и токена
    Яндекс.Музыки, включает автозапуск через Планировщик заданий и запускает бота.
    Повторный запуск обновляет компоненты и сохраняет настройки.
    Обычно запускается двойным щелчком по install.bat.
.EXAMPLE
    powershell -ExecutionPolicy Bypass -File windows\install.ps1 -NonInteractive -QueryPassword "пароль" -Autostart yes
.EXAMPLE
    powershell -ExecutionPolicy Bypass -File windows\install.ps1 -NonInteractive -LocalServer yes -AcceptTeamSpeakLicense
#>
[CmdletBinding()]
param(
    [switch]$NonInteractive,
    [string]$ServerHost = $env:VIBESPEAK_HOST,
    [string]$VoicePort = $env:VIBESPEAK_VOICE_PORT,
    [string]$QueryPort = $env:VIBESPEAK_QUERY_PORT,
    [string]$QueryPassword = $env:VIBESPEAK_QUERY_PASSWORD,
    [string]$Token = $env:VIBESPEAK_TOKEN,
    [string]$YandexProxy = $env:VIBESPEAK_YANDEX_PROXY,
    [string]$AudioBot = $env:VIBESPEAK_AUDIOBOT,
    [ValidateSet('ask', 'yes', 'no')][string]$Autostart = 'ask',
    [ValidateSet('ask', 'yes', 'no')][string]$LocalServer = 'ask',
    [switch]$AcceptTeamSpeakLicense,
    [switch]$NoStart,
    [switch]$Elevated
)

$ErrorActionPreference = 'Stop'
. (Join-Path $PSScriptRoot 'common.ps1')

$Interactive = -not ($NonInteractive -or $env:VIBESPEAK_NONINTERACTIVE)
$Downloads = @{
    Python    = 'https://www.python.org/ftp/python/3.12.10/python-3.12.10-embed-amd64.zip'
    GetPip    = 'https://bootstrap.pypa.io/get-pip.py'
    AudioBot  = 'https://github.com/Splamy/TS3AudioBot/releases/download/0.12.0/TS3AudioBot_win_x64.zip'
    Nightly   = 'https://splamy.de/api/nightly/projects/ts3ab/develop_win_x64/download'
    # libopus.dll из репозитория TS3AudioBot (выпуск 0.12.0): в архиве nightly для Windows её нет
    Libopus   = 'https://raw.githubusercontent.com/Splamy/TS3AudioBot/0.12.0/TS3AudioBot/lib/x64/libopus.dll'
    Ffmpeg    = 'https://github.com/GyanD/codexffmpeg/releases/download/7.1.1/ffmpeg-7.1.1-essentials_build.zip'
    Ts3Server = 'https://files.teamspeak-services.com/releases/server/3.13.7/teamspeak3-server_win64-3.13.7.zip'
}
$LibopusSha256 = '2B0BE61FA2E7011CE452FD75544492ECDF573D52E6984932CBDA6189507B2E66'

function Stop-Install([string]$Text) {
    Write-Host "[Ошибка] $Text" -ForegroundColor Red
    if ($Interactive) { [void](Read-Host 'Нажмите Enter для выхода') }
    exit 1
}

# ----- вопросы ----------------------------------------------------------------
function Read-Value([string]$Prompt, [string]$Default) {
    if (-not $Interactive) { return $Default }
    $answer = Read-Host "$Prompt [$Default]"
    if ([string]::IsNullOrWhiteSpace($answer)) { return $Default }
    return $answer.Trim()
}

function Read-Secret([string]$Prompt, [string]$Default, [string]$Hint) {
    if (-not $Interactive) { return $Default }
    $secure = Read-Host "$Prompt [$Hint]" -AsSecureString
    $bstr = [Runtime.InteropServices.Marshal]::SecureStringToBSTR($secure)
    try { $plain = [Runtime.InteropServices.Marshal]::PtrToStringBSTR($bstr) }
    finally { [Runtime.InteropServices.Marshal]::ZeroFreeBSTR($bstr) }
    if ([string]::IsNullOrEmpty($plain)) { return $Default }
    return $plain
}

function Read-YesNo([string]$Prompt, [bool]$Default) {
    if (-not $Interactive) { return $Default }
    $hint = 'д/Н'
    if ($Default) { $hint = 'Д/н' }
    $answer = Read-Host "$Prompt [$hint]"
    if ([string]::IsNullOrWhiteSpace($answer)) { return $Default }
    return @('y', 'yes', 'д', 'да') -contains $answer.Trim().ToLower()
}

function Read-Port([string]$Prompt, [string]$Default) {
    $value = Read-Value $Prompt $Default
    if ($value -match '^\d{1,5}$') { return $value }
    Write-Warn "«$value» — не номер порта, используется $Default"
    return $Default
}

function Get-Setting([hashtable]$Settings, [string]$Name, [string]$Default) {
    if ($Settings.ContainsKey($Name) -and "$($Settings[$Name])" -ne '') { return "$($Settings[$Name])" }
    return $Default
}

function Find-ListeningPort([int[]]$Ports) {
    foreach ($port in $Ports) { if (Test-PortOpen $port) { return $port } }
    return $null
}

# ----- загрузки ---------------------------------------------------------------
function Get-File([string]$Url, [string]$Destination) {
    for ($attempt = 1; $attempt -le 3; $attempt++) {
        try {
            Invoke-WebRequest -Uri $Url -OutFile $Destination -UseBasicParsing
            return
        } catch {
            if ($attempt -eq 3) { Stop-Install "Не удалось скачать $Url ($($_.Exception.Message))" }
            Start-Sleep -Seconds (3 * $attempt)
        }
    }
}

function Install-Python {
    if (-not (Test-Path $Py)) {
        Write-Step 'Python 3.12 (портативный: только для VibeSpeak, систему не меняет)...'
        $zip = Join-Path $env:TEMP 'vibespeak-python.zip'
        Get-File $Downloads.Python $zip
        if (Test-Path $PythonDir) { Remove-Item $PythonDir -Recurse -Force }
        Expand-Archive -Path $zip -DestinationPath $PythonDir -Force
        Remove-Item $zip -Force
        # встраиваемый Python не видит site-packages, пока в pythonXY._pth не включён "import site"
        $pth = Get-ChildItem -Path $PythonDir -Filter 'python*._pth' | Select-Object -First 1
        $lines = Get-Content $pth.FullName | ForEach-Object { if ($_ -match '^\s*#\s*import site') { 'import site' } else { $_ } }
        Set-Content -Path $pth.FullName -Value $lines -Encoding ASCII
        $getPip = Join-Path $env:TEMP 'vibespeak-get-pip.py'
        Get-File $Downloads.GetPip $getPip
        $code = Invoke-Native $Py @($getPip, '--no-warn-script-location', '--disable-pip-version-check')
        Remove-Item $getPip -Force
        if ($code -ne 0) { Stop-Install 'Не удалось установить pip.' }
    }
    Write-Step 'Python-зависимости (requirements.txt)...'
    $code = Invoke-Native $Py @('-m', 'pip', 'install', '--upgrade', '--quiet', '--no-warn-script-location',
        '--disable-pip-version-check', '-r', (Join-Path $Root 'requirements.txt'))
    if ($code -ne 0) { Stop-Install 'Не удалось установить Python-зависимости.' }
}

function Install-AudioBot {
    # stable — выпуск 0.12.0, работает с серверами TeamSpeak 3; nightly — сборка ветки develop:
    # понимает лицензию серверов TeamSpeak 6 (0.12.0 к ним не подключается: «Invalid license block type 8»)
    $installed = 'stable'
    if (Test-Path $AudioBotMarker) { $installed = (Get-Content $AudioBotMarker -Raw).Trim() }
    $build = $AudioBot
    if (-not $build) { $build = $installed }
    if (@('stable', 'nightly') -notcontains $build) { Stop-Install "-AudioBot: ожидается stable или nightly, получено «$build»." }
    if ((Test-Path (Join-Path $BotDir 'TS3AudioBot.exe')) -and $installed -eq $build) {
        Write-Host "TS3AudioBot ($build) уже установлен."
        if ($build -eq 'nightly') { Install-Libopus }
        return
    }
    Write-Step "TS3AudioBot ($build)..."
    $zip = Join-Path $env:TEMP 'vibespeak-ts3audiobot.zip'
    if ($build -eq 'nightly') { Get-File $Downloads.Nightly $zip } else { Get-File $Downloads.AudioBot $zip }
    # библиотеки другой сборки не должны смешиваться с новой
    Get-ChildItem -Path $BotDir -File | Where-Object {
        $_.Name -like 'TS3AudioBot*' -or $_.Extension -eq '.dll' -or ($_.Extension -eq '.json' -and $_.Name -ne 'bridge_config.json')
    } | Remove-Item -Force
    foreach ($folder in 'WebInterface', 'lib') {
        $path = Join-Path $BotDir $folder
        if (Test-Path $path) { Remove-Item $path -Recurse -Force }
    }
    Expand-Archive -Path $zip -DestinationPath $BotDir -Force
    Remove-Item $zip -Force
    if ($build -eq 'nightly') { Install-Libopus }
    Write-TextFile $AudioBotMarker $build
}

function Install-Libopus {
    # Сборка stable содержит libopus внутри TS3AudioBot.exe, nightly ищет bot\lib\x64\libopus.dll:
    # без неё TS3AudioBot завершается сразу после запуска («Couldn't find libopus»)
    $dll = Join-Path $BotDir 'lib\x64\libopus.dll'
    if (Test-Path $dll) { return }
    Write-Step 'libopus (кодек Opus для TS3AudioBot nightly)...'
    New-Item -ItemType Directory -Force -Path (Split-Path $dll) | Out-Null
    $download = "$dll.download"
    Get-File $Downloads.Libopus $download
    $hash = (Get-FileHash -Path $download -Algorithm SHA256).Hash
    if ($hash -ne $LibopusSha256) {
        Remove-Item $download -Force
        Stop-Install "libopus.dll: неверная контрольная сумма ($hash)."
    }
    Move-Item -Path $download -Destination $dll -Force
}

function Install-Ffmpeg {
    if (Test-Path (Join-Path $BotDir 'ffmpeg.exe')) { Write-Host 'ffmpeg уже установлен.'; return }
    if (Get-Command 'ffmpeg.exe' -ErrorAction SilentlyContinue) { Write-Host 'ffmpeg найден в PATH.'; return }
    Write-Step 'ffmpeg 7.1 (около 90 МБ)...'
    $zip = Join-Path $env:TEMP 'vibespeak-ffmpeg.zip'
    Get-File $Downloads.Ffmpeg $zip
    Add-Type -AssemblyName System.IO.Compression.FileSystem
    $archive = [IO.Compression.ZipFile]::OpenRead($zip)
    try {
        $entry = $archive.Entries | Where-Object { $_.FullName -like '*/bin/ffmpeg.exe' } | Select-Object -First 1
        if (-not $entry) { Stop-Install 'В архиве ffmpeg нет bin/ffmpeg.exe.' }
        [IO.Compression.ZipFileExtensions]::ExtractToFile($entry, (Join-Path $BotDir 'ffmpeg.exe'), $true)
    } finally {
        $archive.Dispose()
    }
    Remove-Item $zip -Force
}

function New-Password {
    $alphabet = 'abcdefghijkmnopqrstuvwxyzABCDEFGHJKLMNPQRSTUVWXYZ23456789'
    $bytes = New-Object byte[] 16
    [Security.Cryptography.RandomNumberGenerator]::Create().GetBytes($bytes)
    return -join ($bytes | ForEach-Object { $alphabet[$_ % $alphabet.Length] })
}

function Install-LocalServer {
    # -> $true, если локальный сервер TeamSpeak 3 установлен и для него есть пароль
    $exe = Join-Path $ServerDir 'ts3server.exe'
    if (-not (Test-Path $exe)) {
        Write-Host 'Сервер TeamSpeak 3 бесплатен (до 32 слотов) и распространяется по лицензии TeamSpeak'
        Write-Host '(после загрузки её текст — в server\license.txt).'
        $accepted = $AcceptTeamSpeakLicense -or (Read-YesNo 'Скачать сервер TeamSpeak 3 и принять его лицензию?' $false)
        if (-not $accepted) { return $false }
        Write-Step 'Сервер TeamSpeak 3.13.7 (Windows x64)...'
        $zip = Join-Path $env:TEMP 'vibespeak-ts3server.zip'
        $unpacked = Join-Path $env:TEMP 'vibespeak-ts3server'
        Get-File $Downloads.Ts3Server $zip
        if (Test-Path $unpacked) { Remove-Item $unpacked -Recurse -Force }
        Expand-Archive -Path $zip -DestinationPath $unpacked -Force
        $inner = Get-ChildItem -Path $unpacked -Directory | Select-Object -First 1
        New-Item -ItemType Directory -Force -Path $ServerDir | Out-Null
        Copy-Item -Path (Join-Path $inner.FullName '*') -Destination $ServerDir -Recurse -Force
        Remove-Item $zip, $unpacked -Recurse -Force
    }
    New-Item -ItemType File -Force -Path (Join-Path $ServerDir '.ts3server_license_accepted') | Out-Null
    if ((Test-Admin) -and -not (Get-NetFirewallRule -DisplayName 'TeamSpeak 3 Server (VibeSpeak)' -ErrorAction SilentlyContinue)) {
        # сервер работает в фоне: без правила брандмауэр молча закроет подключения с других компьютеров
        New-NetFirewallRule -DisplayName 'TeamSpeak 3 Server (VibeSpeak)' -Direction Inbound -Action Allow `
            -Program $exe -Profile Any | Out-Null
        Write-Host 'Брандмауэр Windows: разрешены входящие подключения к серверу TeamSpeak.'
    }
    if (-not (Get-LocalServerPassword)) {
        $text = "# Пароль ServerQuery локального сервера TeamSpeak (создан установщиком VibeSpeak)`r`npassword=$(New-Password)`r`n"
        Write-TextFile $CredentialsPath $text
    }
    return $true
}

function Start-LocalServer {
    # Временный запуск локального сервера на время настройки (дальше им управляет run.ps1)
    if (Test-PortOpen 10011) { return $null }
    $exe = Join-Path $ServerDir 'ts3server.exe'
    $process = Start-Process -FilePath $exe -ArgumentList "license_accepted=1 serveradmin_password=$(Get-LocalServerPassword)" `
        -WorkingDirectory $ServerDir -WindowStyle Hidden -PassThru
    if (-not (Wait-Port 10011 40)) { Write-Warn 'Локальный сервер TeamSpeak не запустился за 40 секунд.' }
    return $process
}

function Register-Autostart([bool]$AsSystem) {
    $powershell = Join-Path $env:SystemRoot 'System32\WindowsPowerShell\v1.0\powershell.exe'
    $action = New-ScheduledTaskAction -Execute $powershell -WorkingDirectory $Root `
        -Argument "-NoProfile -ExecutionPolicy Bypass -WindowStyle Hidden -File `"$RunScript`""
    $settings = New-ScheduledTaskSettingsSet -AllowStartIfOnBatteries -DontStopIfGoingOnBatteries -StartWhenAvailable `
        -ExecutionTimeLimit ([TimeSpan]::Zero) -RestartCount 999 -RestartInterval (New-TimeSpan -Minutes 1) -MultipleInstances IgnoreNew
    if ($AsSystem) {
        $trigger = New-ScheduledTaskTrigger -AtStartup
        $principal = New-ScheduledTaskPrincipal -UserId 'SYSTEM' -LogonType ServiceAccount -RunLevel Highest
    } else {
        $user = [Security.Principal.WindowsIdentity]::GetCurrent().Name
        $trigger = New-ScheduledTaskTrigger -AtLogOn -User $user
        $principal = New-ScheduledTaskPrincipal -UserId $user -LogonType Interactive -RunLevel Limited
    }
    Register-ScheduledTask -TaskName $TaskName -Action $action -Trigger $trigger -Principal $principal -Settings $settings `
        -Description 'VibeSpeak: музыкальный бот TeamSpeak (TS3AudioBot и шлюз Яндекс.Музыки)' -Force | Out-Null
}

# ==============================================================================
Write-Host '================================================================' -ForegroundColor Blue
Write-Host '  🎵 Установка Музыкального Бота VibeSpeak для TeamSpeak 6 / 3' -ForegroundColor Green
Write-Host '  Яндекс.Музыка • Мульти-боты • Очередь • Радио Lo-Fi 24/7' -ForegroundColor Blue
Write-Host '================================================================' -ForegroundColor Blue

if (-not [Environment]::Is64BitOperatingSystem) { Stop-Install 'Нужна 64-битная Windows 10/11 или Windows Server 2016+.' }

if ($Interactive -and -not $Elevated -and -not (Test-Admin) -and $Autostart -ne 'no') {
    Write-Host 'Чтобы бот запускался вместе с Windows (даже без входа в систему), нужны права администратора.'
    if (Read-YesNo 'Перезапустить установку от имени администратора?' $true) {
        try {
            Start-Process -FilePath 'powershell.exe' -Verb RunAs `
                -ArgumentList "-NoProfile -ExecutionPolicy Bypass -File `"$PSCommandPath`" -Elevated"
            exit 0
        } catch {
            Write-Warn 'Права администратора не получены: бот будет запускаться при входе в систему.'
        }
    }
}

# файлы из скачанного архива помечены «из интернета»: снимаем пометку, чтобы .bat запускались без предупреждений
Get-ChildItem -Path $Root -Recurse -File -Include '*.bat', '*.ps1', '*.py' -ErrorAction SilentlyContinue |
    Unblock-File -ErrorAction SilentlyContinue

$wasRunning = (Get-VibeSpeakProcesses).Count -gt 0
if ($wasRunning) {
    Write-Step 'Остановка запущенного VibeSpeak...'
    Stop-VibeSpeak
}

Write-Step '[1/5] Компоненты'
New-Item -ItemType Directory -Force -Path $LogDir | Out-Null
Install-Python
Install-AudioBot
Install-Ffmpeg

Write-Step '[2/5] Сервер TeamSpeak'
$saved = Read-BridgeConfig
$useLocal = (Get-Setting $saved 'local_server' 'False') -eq 'True'
$defaultHost = $ServerHost
if (-not $defaultHost) { $defaultHost = Get-Setting $saved 'host' '127.0.0.1' }
$isLocalHost = @('127.0.0.1', 'localhost', '::1') -contains $defaultHost
if (-not $useLocal -and $isLocalHost -and -not (Find-ListeningPort @(10011, 10022)) -and $LocalServer -ne 'no') {
    if ($Interactive) { Write-Host 'На этом компьютере не найден запущенный сервер TeamSpeak.' }
    $want = ($LocalServer -eq 'yes') -or (Read-YesNo 'Установить сюда бесплатный сервер TeamSpeak 3?' $false)
    if ($want) { $useLocal = Install-LocalServer }
}
$localProcess = $null
if ($useLocal) {
    $localProcess = Start-LocalServer
}

Write-Step '[3/5] Подключение к серверу TeamSpeak'
$hostValue = $defaultHost
$voice = $VoicePort
if (-not $voice) { $voice = Get-Setting $saved 'voice_port' '9987' }
$query = $QueryPort
if (-not $query) { $query = Get-Setting $saved 'query_port' '' }
$password = $QueryPassword
if (-not $password) { $password = Get-Setting $saved 'query_password' '' }
if ($useLocal) {
    $hostValue = '127.0.0.1'; $voice = '9987'; $query = '10011'; $password = Get-LocalServerPassword
}

for ($attempt = 1; $attempt -le 3; $attempt++) {
    if (-not $useLocal) {
        $hostValue = Read-Value 'Адрес сервера TeamSpeak (сервер на этом компьютере — 127.0.0.1)' $hostValue
        $voice = Read-Port 'Голосовой порт' $voice
        if (-not $query) {
            $query = '10011'
            if (@('127.0.0.1', 'localhost', '::1') -contains $hostValue) {
                $found = Find-ListeningPort @(10011, 10022)
                if ($found) { $query = "$found"; Write-Host "Найден локальный ServerQuery на порту $found." }
            }
        }
        if ($Interactive) { Write-Host 'Порт ServerQuery: 10011 — обычный (TeamSpeak 3), 10022 — SSH (TeamSpeak 6).' }
        $query = Read-Port 'Порт ServerQuery' $query
        $hint = 'ввод скрыт'
        if ($password) { $hint = 'Enter — без изменений' }
        $password = Read-Secret 'Пароль serveradmin' $password $hint
    }
    Write-Host "Проверка подключения к ServerQuery ${hostValue}:$query..."
    $code = Invoke-Native $Py @('ym_bridge.py', '--check-query') @{
        TS3_SERVER_HOST = $hostValue; TS3_QUERY_PORT = $query; TS3_QUERY_PASSWORD = $password
    }
    if ($code -eq 0) { break }
    if ($code -eq 2) { Write-Host 'Пароль serveradmin не подошёл (или ваш IP заблокирован сервером TeamSpeak).' }
    if ($code -eq 3) { Write-Host 'Сервер не отвечает: проверьте адрес, порт ServerQuery и брандмауэр.' }
    if (-not $Interactive -or $useLocal -or $attempt -eq 3) {
        Write-Warn 'Продолжаю без успешной проверки. Исправить позже: vibespeak config, проверить: vibespeak check'
        break
    }
    Write-Host 'Попробуйте ещё раз (Enter оставляет введённое значение).'
}

# Сборка TS3AudioBot по версии сервера: к TeamSpeak 6 подключается только nightly
if ($code -eq 0 -and -not $AudioBot -and (Get-Content $AudioBotMarker -Raw -ErrorAction SilentlyContinue) -notmatch 'nightly') {
    $version = Invoke-Native $Py @('ym_bridge.py', '--server-version') @{
        TS3_SERVER_HOST = $hostValue; TS3_QUERY_PORT = $query; TS3_QUERY_PASSWORD = $password
    } -Capture | Select-Object -Last 1
    if ("$version" -like '6.*') {
        Write-Host "Сервер TeamSpeak ${version}: нужна сборка TS3AudioBot nightly (0.12 к TeamSpeak 6 не подключается)."
        $AudioBot = 'nightly'
        Install-AudioBot
    }
}

Write-Step '[4/5] Яндекс.Музыка'
$tokenValue = $Token
if (-not $tokenValue -and (Test-Path $TokenPath)) {
    $tokenValue = (Get-Content $TokenPath -Encoding UTF8 | Where-Object { $_ -match '\S' -and $_ -notmatch '^\s*#' } | Select-Object -First 1)
    if ($tokenValue) { $tokenValue = $tokenValue.Trim() }
}
$proxy = $YandexProxy
if (-not $proxy) { $proxy = Get-Setting $saved 'yandex_proxy' '' }
if ($Interactive) {
    Write-Host 'Токен Яндекс.Музыки нужен для полных треков (без него — отрывки по 30 секунд).'
    Write-Host 'Получить: https://oauth.yandex.ru/authorize?response_type=token&client_id=23cabbbdc6cd418abb4b39c32c41195d'
}
for ($attempt = 1; $attempt -le 3; $attempt++) {
    $hint = 'Enter — пропустить'
    if ($tokenValue) { $hint = 'Enter — оставить текущий' }
    $tokenValue = Read-Secret 'Токен Яндекс.Музыки (весь адрес или y0_...)' $tokenValue $hint
    Write-Host 'Проверка доступа к Яндекс.Музыке...'
    $code = Invoke-Native $Py @('ym_bridge.py', '--check-token') @{ YANDEX_MUSIC_TOKEN = $tokenValue; YANDEX_MUSIC_PROXY = $proxy }
    if ($code -eq 4 -and $Interactive -and $attempt -lt 3) {
        Write-Host 'Компьютер находится в стране, где Яндекс.Музыка недоступна: нужен прокси в её регионе.'
        $proxy = Read-Value 'Прокси (socks5://логин:пароль@хост:порт или http://хост:порт, Enter — без прокси)' $proxy
        if ($proxy) { continue }
    }
    if ($code -ne 2 -or -not $Interactive -or $attempt -eq 3) { break }
    Write-Host 'Попробуйте ещё раз или нажмите Enter, чтобы оставить этот токен.'
}

Write-Step '[5/5] Настройка и запуск'
$config = [ordered]@{}
foreach ($key in $saved.Keys) { $config[$key] = $saved[$key] }
$config['host'] = $hostValue
$config['voice_port'] = [int]$voice
$config['query_port'] = [int]$query
$config['query_user'] = Get-Setting $saved 'query_user' 'serveradmin'
$config['query_password'] = $password
$config['stream_port'] = [int](Get-Setting $saved 'stream_port' '58925')
$config['local_server'] = [bool]$useLocal
if ($proxy) { $config['yandex_proxy'] = $proxy } elseif ($config.Contains('yandex_proxy')) { $config.Remove('yandex_proxy') }
Write-TextFile $ConfigPath (($config | ConvertTo-Json) + "`r`n")
if ($tokenValue) { Write-TextFile $TokenPath "$tokenValue`r`n" }

if (-not (Test-Path $BotToml)) { Copy-Item (Join-Path $BotDir 'bots\default\bot.example.toml') $BotToml }
$script:VoiceAddress = $hostValue
if ($hostValue.Contains(':')) { $script:VoiceAddress = "[$hostValue]" }
if ($voice -ne '9987') { $script:VoiceAddress = "$($script:VoiceAddress):$voice" }
$toml = [IO.File]::ReadAllText($BotToml)
$addressPattern = New-Object Text.RegularExpressions.Regex '(?m)^(\s*address\s*=\s*)"[^"]*"'
$toml = $addressPattern.Replace($toml, [Text.RegularExpressions.MatchEvaluator] { param($m) $m.Groups[1].Value + '"' + $script:VoiceAddress + '"' }, 1)
Write-TextFile $BotToml $toml

if ($localProcess) {
    # Первый запуск локального сервера: ключ администратора для владельца (один раз)
    $key = $null
    $hasKey = (Test-Path $CredentialsPath) -and (Select-String -Path $CredentialsPath -Pattern 'token=' -Quiet)
    if (-not $hasKey) {
        $oldPreference = $ErrorActionPreference
        $ErrorActionPreference = 'Continue'
        $keyOutput = & $Py (Join-Path $BotDir 'ym_bridge.py') --create-admin-key
        if ($LASTEXITCODE -eq 0 -and $keyOutput) { $key = "$keyOutput".Trim() }
        $ErrorActionPreference = $oldPreference
    }
    # настройку закончили: дальше локальным сервером управляет run.ps1
    Stop-Process -Id $localProcess.Id -Force -ErrorAction SilentlyContinue
    if ($key) {
        Add-Content -Path $CredentialsPath -Value "# Ключ привилегий Server Admin (одноразовый): token=$key" -Encoding UTF8
        Write-Ok "Ключ администратора локального сервера: $key"
        Write-Host 'Введите его в клиенте TeamSpeak: «Права» → «Использовать ключ привилегий» (сохранён в server\credentials.txt).'
    }
}

$wantAutostart = $false
switch ($Autostart) {
    'yes' { $wantAutostart = $true }
    'no' { $wantAutostart = $false }
    default { $wantAutostart = Read-YesNo 'Запускать VibeSpeak автоматически вместе с Windows?' $true }
}
if ($wantAutostart) {
    $asSystem = Test-Admin
    Register-Autostart $asSystem
    if ($asSystem) { Write-Ok '✅ Автозапуск: при старте Windows (Планировщик заданий, задача VibeSpeak)' }
    else { Write-Ok '✅ Автозапуск: при входе пользователя в Windows (задача VibeSpeak)' }
} elseif (Get-ScheduledVibeSpeak) {
    Unregister-ScheduledTask -TaskName $TaskName -Confirm:$false
}

if ($NoStart) { Write-Ok 'Установка завершена. Запуск: start.bat или vibespeak start'; exit 0 }

$offset = Get-LogLength
Start-VibeSpeak -Window:(-not $wantAutostart)
Write-Host 'Проверка запуска (до 90 секунд)...'
$ready = Wait-BridgeReady $offset 90

Write-Host ''
Write-Host '================================================================' -ForegroundColor Green
Write-Host "  🎉 Установка VibeSpeak завершена (сервер: $hostValue)" -ForegroundColor Green
Write-Host '================================================================' -ForegroundColor Green
if ($ready.Bridge) { Write-Ok '✅ Шлюз подключился к ServerQuery и принимает команды' }
else { Write-Warn 'Шлюз не подключился к ServerQuery: vibespeak check, лог — bot\logs\bridge.log' }
if ($ready.Bot) { Write-Ok '✅ Бот 🎵 VibeSpeak зашёл на сервер TeamSpeak' }
else { Write-Warn 'Бот ещё не появился на сервере: смотрите bot\logs\ts3audiobot_*.log' }
Write-Host ''
Write-Host 'Напишите в чат канала: !play Король и Шут Лесник  или  !help'
Write-Host 'Управление: vibespeak.bat status | logs | check | start | stop | restart | config | token | update'
Write-Host 'Веб-интерфейс TS3AudioBot: http://localhost:58913'
if (-not $isLocalHost -and -not $useLocal) {
    Write-Warn ('Сервер TeamSpeak на другом компьютере: добавьте IP этого компьютера в query_ip_allowlist.txt ' +
        'сервера TeamSpeak, иначе защита от флуда ServerQuery может временно заблокировать шлюз.')
}
if ($Elevated) { [void](Read-Host 'Нажмите Enter, чтобы закрыть окно') }
