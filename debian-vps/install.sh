#!/usr/bin/env bash
# ==============================================================================
# Установка музыкального бота VibeSpeak на Debian / Ubuntu (x86_64, ARM64, ARMv7)
# TeamSpeak 6 и TeamSpeak 3 • Яндекс.Музыка • Мульти-боты • Радио 24/7
#
# Повторный запуск обновляет бота и сохраняет настройки: bridge_config.json,
# yandex_token.txt и идентичность бота (bots/default/bot.toml).
#
# Установка без вопросов (автоматизация): задайте переменные окружения
#   VIBESPEAK_NONINTERACTIVE=1   не задавать вопросов
#   VIBESPEAK_HOST=127.0.0.1     адрес сервера TeamSpeak
#   VIBESPEAK_VOICE_PORT=9987    голосовой порт
#   VIBESPEAK_QUERY_PORT=10011   порт ServerQuery (10022 — SSH, TeamSpeak 6)
#   VIBESPEAK_QUERY_PASSWORD=... пароль serveradmin
#   VIBESPEAK_TOKEN=...          токен Яндекс.Музыки (необязательно)
#   VIBESPEAK_YANDEX_PROXY=...   прокси для Яндекс.Музыки, если сервер за пределами её региона
#   VIBESPEAK_AUDIOBOT=nightly   сборка TS3AudioBot: stable (0.12.0) или nightly (ветка develop).
#                                По умолчанию: для TeamSpeak 6 — nightly, иначе stable
#   VIBESPEAK_BRANCH=main        ветка репозитория, из которой брать файлы
# ==============================================================================
set -eo pipefail

INSTALL_DIR=/opt/ts3audiobot
CONFIG="$INSTALL_DIR/bridge_config.json"
TOKEN_FILE="$INSTALL_DIR/yandex_token.txt"
BOT_TOML="$INSTALL_DIR/bots/default/bot.toml"
PY="$INSTALL_DIR/venv/bin/python3"
BRANCH="${VIBESPEAK_BRANCH:-main}"
RAW_URL="https://raw.githubusercontent.com/Roskud/teamspeak6-music-bot/$BRANCH"
TS3AB_RELEASE="https://github.com/Splamy/TS3AudioBot/releases/download/0.12.0"
TS3AB_NIGHTLY="https://splamy.de/api/nightly/projects/ts3ab"
TS3AB_MARKER="$INSTALL_DIR/.audiobot_build"
REPO_FILES=(
  bot/ym_bridge.py bot/ym_logo.png bot/NLog.config bot/rights.toml requirements.txt
  debian-vps/ts3audiobot.service debian-vps/config/ts3audiobot.toml
  debian-vps/config/bots/default/bot.toml debian-vps/config/disable_ytdl.sh
)

RED='\033[0;31m'
GREEN='\033[0;32m'
BLUE='\033[0;34m'
YELLOW='\033[1;33m'
CYAN='\033[0;36m'
NC='\033[0m'

step() { echo -e "${YELLOW}$*${NC}"; }
ok()   { echo -e "${GREEN}$*${NC}"; }
warn() { echo -e "${YELLOW}[Внимание] $*${NC}" >&2; }
fail() { echo -e "${RED}[Ошибка] $*${NC}" >&2; exit 1; }
# grep без -q: с pipefail ранний выход grep -q обрывает ldconfig (SIGPIPE) и проверка «врёт»
have_libssl11() { ldconfig -p 2>/dev/null | grep -F 'libssl.so.1.1' >/dev/null; }

echo -e "${BLUE}================================================================${NC}"
echo -e "${GREEN}  🎵 Установка Музыкального Бота VibeSpeak для TeamSpeak 6 / 3  ${NC}"
echo -e "${BLUE}  Яндекс.Музыка • Мульти-боты • Очередь • Радио Lo-Fi 24/7        ${NC}"
echo -e "${BLUE}================================================================${NC}"

[ "$(id -u)" -eq 0 ] || fail "Запустите скрипт от имени root (sudo bash install.sh)"
case "$(uname -m)" in
  x86_64|amd64)  TS3AB_ASSET=TS3AudioBot_linux_x64.tar.gz;   NIGHTLY_ARCH=linux_x64;   DEB_ARCH=amd64 ;;
  aarch64|arm64) TS3AB_ASSET=TS3AudioBot_linux_arm64.tar.gz; NIGHTLY_ARCH=linux_arm64; DEB_ARCH=arm64 ;;
  armv7l|armhf)  TS3AB_ASSET=TS3AudioBot_linux_arm.tar.gz;   NIGHTLY_ARCH=linux_arm;   DEB_ARCH=armhf ;;
  *) fail "Архитектура $(uname -m) не поддерживается TS3AudioBot (нужна x86_64, ARM64 или ARMv7)." ;;
esac
# Сборка TS3AudioBot: из переменной, иначе та, что уже установлена, иначе stable
AUDIOBOT_BUILD="${VIBESPEAK_AUDIOBOT:-$(cat "$TS3AB_MARKER" 2>/dev/null || echo stable)}"
case "$AUDIOBOT_BUILD" in
  stable|nightly) ;;
  *) fail "VIBESPEAK_AUDIOBOT: ожидается stable или nightly, получено «$AUDIOBOT_BUILD»." ;;
esac

# ------------------------------------------------------------------------------
# TS3AudioBot
#   stable  — выпуск 0.12.0 (.NET Core 3.1), работает с серверами TeamSpeak 3;
#   nightly — сборка ветки develop (.NET 8+): понимает лицензию серверов TeamSpeak 6
#             (0.12.0 к ним не подключается: «Invalid license block type 8»).
# ------------------------------------------------------------------------------
install_audiobot_deps() {
  # Сборке nightly (.NET 8+) нужна библиотека ICU: имя пакета зависит от выпуска (libicu72, libicu74...)
  if [ "$AUDIOBOT_BUILD" = nightly ]; then
    ICU_PKG=$(apt-cache pkgnames libicu 2>/dev/null | grep -E '^libicu[0-9]+$' | sort -V | tail -n 1 || true)
    if [ -n "$ICU_PKG" ]; then
      apt-get install -y "$ICU_PKG" >/dev/null || warn "Не удалось установить $ICU_PKG: TS3AudioBot может не запуститься."
    fi
  fi

  # TS3AudioBot 0.12 собран на .NET Core 3.1, которому нужен libssl1.1.
  # В Debian 12+ и Ubuntu 22.04+ его нет в репозиториях: берём пакет из архива Debian 11 / Ubuntu 20.04.
  if [ "$AUDIOBOT_BUILD" = stable ] && ! have_libssl11; then
    step "Установка libssl1.1 для .NET Core 3.1..."
    SSL_DEB=""
    for pool in https://deb.debian.org/debian/pool/main/o/openssl/ \
                https://archive.debian.org/debian/pool/main/o/openssl/ \
                http://security.ubuntu.com/ubuntu/pool/main/o/openssl/ \
                http://archive.ubuntu.com/ubuntu/pool/main/o/openssl/ \
                http://ports.ubuntu.com/ubuntu-ports/pool/main/o/openssl/; do
      deb_name=$(curl -fsSL --max-time 20 "$pool" 2>/dev/null \
        | grep -oE "libssl1\\.1_[0-9A-Za-z.+~-]+_${DEB_ARCH}\\.deb" | sort -uV | tail -n 1 || true)
      if [ -n "$deb_name" ] && curl -fsSL --max-time 120 "$pool$deb_name" -o /tmp/libssl1.1.deb; then
        SSL_DEB=/tmp/libssl1.1.deb
        break
      fi
    done
    if [ -n "$SSL_DEB" ]; then
      dpkg -i "$SSL_DEB" || apt-get install -f -y || true
      rm -f "$SSL_DEB"
    fi
    have_libssl11 \
      || warn "libssl1.1 не установлен: TS3AudioBot может не запуститься. Установите пакет libssl1.1 вручную."
  fi
}

install_audiobot() {
  install_audiobot_deps
  local url="$TS3AB_RELEASE/$TS3AB_ASSET" unpacked
  if [ "$AUDIOBOT_BUILD" = nightly ]; then url="$TS3AB_NIGHTLY/develop_$NIGHTLY_ARCH/download"; fi
  if [ -x "$INSTALL_DIR/TS3AudioBot" ] && [ "$(cat "$TS3AB_MARKER" 2>/dev/null || echo stable)" = "$AUDIOBOT_BUILD" ]; then
    echo "TS3AudioBot ($AUDIOBOT_BUILD) уже установлен."
    return
  fi
  curl -fL --retry 3 "$url" -o /tmp/ts3audiobot.tar.gz || fail "Не удалось скачать TS3AudioBot ($url)."
  unpacked=$(mktemp -d /tmp/ts3audiobot_XXXXXX)
  tar -xzf /tmp/ts3audiobot.tar.gz -C "$unpacked" || fail "Архив TS3AudioBot повреждён ($url)."
  rm -f /tmp/ts3audiobot.tar.gz
  # настройки VibeSpeak уже на месте: файлы из архива их не заменяют
  rm -rf "$unpacked/NLog.config" "$unpacked/ts3audiobot.toml" "$unpacked/rights.toml" "$unpacked/bots"
  # файлы другой сборки (библиотеки .NET Core 3.1) не должны смешиваться с новой
  find "$INSTALL_DIR" -maxdepth 1 -type f \( -name '*.dll' -o -name '*.so' -o -name '*.json' -o -name 'TS3AudioBot*' \) \
    ! -name bridge_config.json -delete
  rm -rf "${INSTALL_DIR:?}/WebInterface" "${INSTALL_DIR:?}/lib"
  cp -a "$unpacked/." "$INSTALL_DIR/"
  rm -rf "$unpacked"
  chmod +x "$INSTALL_DIR/TS3AudioBot"
  echo "$AUDIOBOT_BUILD" > "$TS3AB_MARKER"
  chown -R ts3bot:ts3bot "$INSTALL_DIR"
}

# ------------------------------------------------------------------------------
step "[1/6] Установка системных пакетов..."
export DEBIAN_FRONTEND=noninteractive
apt-get update -y
# libopus-dev: TS3AudioBot загружает «libopus.so», а эта ссылка есть только в -dev пакете
apt-get install -y ffmpeg libopus0 libopus-dev curl ca-certificates tar python3 python3-venv \
  || fail "Не удалось установить обязательные пакеты (ffmpeg, libopus-dev, python3-venv)."
# Необязательные пакеты: их может не быть в некоторых выпусках
apt-get install -y nano >/dev/null 2>&1 || true
apt-get install -y libasound2 >/dev/null 2>&1 || apt-get install -y libasound2t64 >/dev/null 2>&1 || true

# ------------------------------------------------------------------------------
step "[2/6] Пользователь ts3bot и каталог $INSTALL_DIR..."
id -u ts3bot &>/dev/null || useradd --system --home-dir "$INSTALL_DIR" --shell /usr/sbin/nologin ts3bot
install -d "$INSTALL_DIR" "$INSTALL_DIR/logs" "$INSTALL_DIR/bots/default"

# Файлы VibeSpeak: из клона репозитория или (при запуске через curl) только нужные файлы с GitHub
SCRIPT_DIR="$(cd "$(dirname "${BASH_SOURCE[0]:-$0}")" 2>/dev/null && pwd)" || SCRIPT_DIR="$PWD"
REPO_DIR="$(dirname "$SCRIPT_DIR")"
TMP_REPO=""
cleanup() { if [ -n "$TMP_REPO" ]; then rm -rf "$TMP_REPO"; fi; }
trap cleanup EXIT
if [ ! -f "$REPO_DIR/bot/ym_bridge.py" ] || [ ! -f "$REPO_DIR/debian-vps/config/ts3audiobot.toml" ]; then
  step "Загрузка файлов VibeSpeak с GitHub (ветка $BRANCH)..."
  TMP_REPO="$(mktemp -d /tmp/vibespeak_XXXXXX)"
  for file in "${REPO_FILES[@]}"; do
    mkdir -p "$TMP_REPO/$(dirname "$file")"
    curl -fsSL --retry 3 "$RAW_URL/$file" -o "$TMP_REPO/$file" || fail "Не удалось скачать $file"
  done
  REPO_DIR="$TMP_REPO"
fi

# ------------------------------------------------------------------------------
step "[3/6] Виртуальное окружение Python (yandex-music, paramiko)..."
[ -x "$PY" ] || python3 -m venv "$INSTALL_DIR/venv"
"$INSTALL_DIR/venv/bin/pip" install --upgrade pip --quiet || true
"$INSTALL_DIR/venv/bin/pip" install --upgrade --quiet -r "$REPO_DIR/requirements.txt" \
  || fail "Не удалось установить Python-зависимости (requirements.txt)."


# ------------------------------------------------------------------------------
step "[4/6] Конфигурация и модули VibeSpeak..."
install -m 644 "$REPO_DIR/bot/ym_bridge.py" "$INSTALL_DIR/ym_bridge.py"
install -m 644 "$REPO_DIR/bot/ym_logo.png" "$INSTALL_DIR/ym_logo.png"
install -m 644 "$REPO_DIR/bot/NLog.config" "$INSTALL_DIR/NLog.config"
install -m 644 "$REPO_DIR/bot/rights.toml" "$INSTALL_DIR/rights.toml"
install -m 644 "$REPO_DIR/requirements.txt" "$INSTALL_DIR/requirements.txt"
install -m 644 "$REPO_DIR/debian-vps/config/ts3audiobot.toml" "$INSTALL_DIR/ts3audiobot.toml"
install -m 755 "$REPO_DIR/debian-vps/config/disable_ytdl.sh" "$INSTALL_DIR/disable_ytdl.sh"
# TS3AudioBot записывает в bot.toml ключ идентичности бота: существующий файл не перезаписываем,
# иначе бот получит новую идентичность и потеряет выданные ему на сервере группы и права.
[ -f "$BOT_TOML" ] || install -m 644 "$REPO_DIR/debian-vps/config/bots/default/bot.toml" "$BOT_TOML"
if [ -f "$REPO_DIR/debian-vps/config/yandex_token.txt" ] && [ ! -f "$TOKEN_FILE" ]; then
  install -m 600 "$REPO_DIR/debian-vps/config/yandex_token.txt" "$TOKEN_FILE"
fi

# Обёртка ffmpeg: автопереподключение HTTP-потоков (меньше заиканий и обрывов)
cat > "$INSTALL_DIR/ffmpeg_opt.sh" << 'EOF'
#!/usr/bin/env bash
# VibeSpeak: adds auto-reconnect options before "-i" when ffmpeg reads an HTTP(S) stream.
FFMPEG_BIN=$(command -v ffmpeg || echo /usr/bin/ffmpeg)
HAS_HTTP=false
for arg in "$@"; do
  [[ "$arg" =~ ^https?:// ]] && HAS_HTTP=true
done
ARGS=()
for arg in "$@"; do
  if [ "$arg" = "-i" ] && [ "$HAS_HTTP" = true ]; then
    ARGS+=(-reconnect 1 -reconnect_streamed 1 -reconnect_delay_max 5 -i)
  else
    ARGS+=("$arg")
  fi
done
exec "$FFMPEG_BIN" "${ARGS[@]}"
EOF
chmod 755 "$INSTALL_DIR/ffmpeg_opt.sh"

# Запуск шлюза и TS3AudioBot одной службой: если один процесс падает, systemd перезапускает оба
cat > "$INSTALL_DIR/start.sh" << 'EOF'
#!/usr/bin/env bash
cd /opt/ts3audiobot || exit 1
export DOTNET_SYSTEM_GLOBALIZATION_INVARIANT=1
# .NET 8+ (сборка nightly) без этого отказывается создавать культуру «en»: «Language not found»
export DOTNET_SYSTEM_GLOBALIZATION_PREDEFINED_CULTURES_ONLY=0
# TS3AudioBot создаёт новый лог-файл при каждом запуске: старые удаляем
find /opt/ts3audiobot/logs -name 'ts3audiobot_*.log' -mtime +14 -delete 2>/dev/null || true

PY_BIN=/opt/ts3audiobot/venv/bin/python3
[ -x "$PY_BIN" ] || PY_BIN=python3

"$PY_BIN" -u /opt/ts3audiobot/ym_bridge.py &
BRIDGE_PID=$!
/opt/ts3audiobot/TS3AudioBot --non-interactive &
BOT_PID=$!

stop_all() {
  # Disconnect voice clients before killing .NET. Otherwise TeamSpeak 6 may keep
  # the old identity for ~20 seconds and reject the restarted bot as a duplicate.
  for id in 0 1 2 3; do
    curl --noproxy '*' -fsS --max-time 1 \
      "http://127.0.0.1:58913/api/bot/use/$id/(disconnect)" >/dev/null 2>&1 || true
  done
  sleep 1
  kill -TERM "$BOT_PID" "$BRIDGE_PID" 2>/dev/null || true
  wait "$BOT_PID" "$BRIDGE_PID" 2>/dev/null || true
}
trap 'stop_all; exit 0' INT TERM

wait -n || true   # one of the two processes has exited
stop_all
exit 1
EOF
chmod 755 "$INSTALL_DIR/start.sh"

# ------------------------------------------------------------------------------
# Мастер настройки (работает и при запуске через curl | bash)
# ------------------------------------------------------------------------------
interactive() { [ -z "${VIBESPEAK_NONINTERACTIVE:-}" ] && { [ -t 0 ] || { : </dev/tty; } 2>/dev/null; }; }

ask() {  # ask "Вопрос" "значение по умолчанию" [secret]
  local prompt="$1" default="$2" secret="${3:-}" answer="" src=/dev/stdin
  [ -t 0 ] || src=/dev/tty
  if interactive; then
    if [ -n "$secret" ]; then
      read -r -s -p "$prompt" answer < "$src" || true
      echo >&2
    else
      read -r -p "$prompt" answer < "$src" || true
    fi
  fi
  printf '%s' "${answer:-$default}"
}

ask_port() {  # ask_port "Вопрос" default
  local value
  value=$(ask "$1" "$2")
  case "$value" in
    ''|*[!0-9]*) warn "«$value» — не номер порта, используется $2" ; printf '%s' "$2" ;;
    *) printf '%s' "$value" ;;
  esac
}

cfg_get() {  # cfg_get key default — значение из существующего bridge_config.json
  "$PY" - "$CONFIG" "$1" "$2" << 'PY'
import json, sys
try:
    with open(sys.argv[1], encoding="utf-8-sig") as fh:
        value = json.load(fh).get(sys.argv[2])
except Exception:
    value = None
print(sys.argv[3] if value in (None, "") else value, end="")
PY
}

is_local() { case "$1" in 127.0.0.1|localhost|::1) return 0 ;; *) return 1 ;; esac; }

detect_query_port() {  # ServerQuery локального сервера: 10011 (TeamSpeak 3) или 10022 (SSH, TeamSpeak 6)
  local listening
  listening=$(ss -ltnH 2>/dev/null || true)
  case "$listening" in *:10011\ *) echo 10011; return ;; esac
  case "$listening" in *:10022\ *) echo 10022; return ;; esac
}

bridge_check() {  # bridge_check --check-query | --check-token (значения передаются переменными окружения)
  (cd "$INSTALL_DIR" && "$PY" ym_bridge.py "$@")
}

echo ""
echo -e "${CYAN}================================================================${NC}"
echo -e "${GREEN}  ⚙️  Настройка подключения к серверу TeamSpeak                  ${NC}"
echo -e "${CYAN}================================================================${NC}"
if interactive; then
  echo "Если ваш TeamSpeak сервер расположен на этом же VPS — оставьте 127.0.0.1"
  echo "Если сервер на другом хосте — введите его внешний IP адрес или домен."
  echo ""
fi

DEF_ADDR="${VIBESPEAK_HOST:-$(cfg_get host 127.0.0.1)}"
DEF_VPORT="${VIBESPEAK_VOICE_PORT:-$(cfg_get voice_port 9987)}"
DEF_QPORT="${VIBESPEAK_QUERY_PORT:-$(cfg_get query_port "")}"
DEF_QPW="${VIBESPEAK_QUERY_PASSWORD:-$(cfg_get query_password "")}"
DEF_TOKEN="${VIBESPEAK_TOKEN:-}"
if [ -z "$DEF_TOKEN" ] && [ -f "$TOKEN_FILE" ]; then
  DEF_TOKEN=$(grep -v -e '^[[:space:]]*#' -e '^[[:space:]]*$' "$TOKEN_FILE" | head -n 1 | tr -d '\r ' || true)
fi

for attempt in 1 2 3; do
  TS_ADDRESS=$(ask "Адрес TeamSpeak сервера [$DEF_ADDR]: " "$DEF_ADDR")
  TS_VOICE_PORT=$(ask_port "Голосовой порт TeamSpeak [$DEF_VPORT]: " "$DEF_VPORT")
  QPORT_DEFAULT="$DEF_QPORT"
  if [ -z "$QPORT_DEFAULT" ]; then
    QPORT_DEFAULT=10011
    if is_local "$TS_ADDRESS"; then
      detected=$(detect_query_port || true)
      if [ -n "$detected" ]; then
        QPORT_DEFAULT="$detected"
        echo "Найден локальный ServerQuery на порту $detected."
      fi
    fi
  fi
  interactive && echo "Порт ServerQuery: 10011 — обычный (TeamSpeak 3), 10022 — SSH (TeamSpeak 6)."
  TS_QUERY_PORT=$(ask_port "Порт ServerQuery [$QPORT_DEFAULT]: " "$QPORT_DEFAULT")
  if interactive; then
    echo ""
    echo -e "${YELLOW}Пароль Query-пользователя 'serveradmin':${NC}"
    echo "• Нужен шлюзу для приёма команд, создания временных ботов и защиты чата."
  fi
  PW_HINT="ввод скрыт"; [ -n "$DEF_QPW" ] && PW_HINT="Enter — без изменений"
  TS_QUERY_PASSWORD=$(ask "Пароль serveradmin [$PW_HINT]: " "$DEF_QPW" secret)

  echo "Проверка подключения к ServerQuery $TS_ADDRESS:$TS_QUERY_PORT..."
  rc=0
  TS3_SERVER_HOST="$TS_ADDRESS" TS3_QUERY_PORT="$TS_QUERY_PORT" TS3_QUERY_PASSWORD="$TS_QUERY_PASSWORD" \
    bridge_check --check-query || rc=$?
  [ "$rc" -eq 0 ] && break
  [ "$rc" -eq 2 ] && echo "Пароль serveradmin не подошёл (или IP этого VPS заблокирован сервером TeamSpeak)."
  [ "$rc" -eq 3 ] && echo "Сервер не отвечает: проверьте адрес, порт ServerQuery и фаервол."
  if ! interactive || [ "$attempt" -eq 3 ]; then
    warn "Продолжаю без успешной проверки. Исправить позже: vibespeak config, проверить: vibespeak check"
    break
  fi
  echo "Попробуйте ещё раз (Enter оставляет введённое значение)."
  DEF_ADDR="$TS_ADDRESS"; DEF_VPORT="$TS_VOICE_PORT"; DEF_QPORT="$TS_QUERY_PORT"; DEF_QPW="$TS_QUERY_PASSWORD"
done

if interactive; then
  echo ""
  echo "Токен Яндекс.Музыки нужен для полных треков (без него — отрывки по 30 секунд)."
  echo "Получить: https://oauth.yandex.ru/authorize?response_type=token&client_id=23cabbbdc6cd418abb4b39c32c41195d"
fi
TOKEN_HINT="Enter — пропустить"; [ -n "$DEF_TOKEN" ] && TOKEN_HINT="Enter — оставить текущий"
YM_PROXY="${VIBESPEAK_YANDEX_PROXY:-$(cfg_get yandex_proxy "")}"
for attempt in 1 2 3; do
  YM_TOKEN=$(ask "Токен Яндекс.Музыки (весь адрес или y0_...) [$TOKEN_HINT]: " "$DEF_TOKEN" secret)
  echo "Проверка доступа к Яндекс.Музыке..."
  rc=0
  YANDEX_MUSIC_TOKEN="$YM_TOKEN" YANDEX_MUSIC_PROXY="$YM_PROXY" bridge_check --check-token || rc=$?
  if [ "$rc" -eq 4 ] && interactive && [ "$attempt" -lt 3 ]; then
    echo "Сервер находится в стране, где Яндекс.Музыка недоступна: нужен прокси в регионе Яндекс.Музыки."
    YM_PROXY=$(ask "Прокси (socks5://логин:пароль@хост:порт или http://хост:порт) [Enter — без прокси]: " "$YM_PROXY")
    if [ -n "$YM_PROXY" ]; then DEF_TOKEN="$YM_TOKEN"; continue; fi
  fi
  { [ "$rc" -ne 2 ] || ! interactive || [ "$attempt" -eq 3 ]; } && break
  echo "Попробуйте ещё раз или нажмите Enter, чтобы оставить этот токен."
  DEF_TOKEN="$YM_TOKEN"
done

# bridge_config.json пишем через Python: корректно экранирует любые символы пароля
VS_HOST="$TS_ADDRESS" VS_VOICE_PORT="$TS_VOICE_PORT" VS_QUERY_PORT="$TS_QUERY_PORT" \
VS_QUERY_PASSWORD="$TS_QUERY_PASSWORD" VS_YANDEX_PROXY="$YM_PROXY" "$PY" - "$CONFIG" << 'PY'
import json, os, sys
path = sys.argv[1]
try:
    with open(path, encoding="utf-8-sig") as fh:
        cfg = json.load(fh)
except Exception:
    cfg = {}
cfg.update({
    "host": os.environ["VS_HOST"],
    "voice_port": int(os.environ["VS_VOICE_PORT"]),
    "query_port": int(os.environ["VS_QUERY_PORT"]),
    "query_user": cfg.get("query_user") or "serveradmin",
    "query_password": os.environ["VS_QUERY_PASSWORD"],
    "stream_port": cfg.get("stream_port") or 58925,
})
if os.environ.get("VS_YANDEX_PROXY"):
    cfg["yandex_proxy"] = os.environ["VS_YANDEX_PROXY"]
else:
    cfg.pop("yandex_proxy", None)
with open(path, "w", encoding="utf-8") as fh:
    json.dump(cfg, fh, ensure_ascii=False, indent=2)
    fh.write("\n")
PY

# Адрес сервера для основного бота (с портом, если он не стандартный)
VOICE_ADDR="$TS_ADDRESS"
case "$TS_ADDRESS" in *:*) VOICE_ADDR="[$TS_ADDRESS]" ;; esac
[ "$TS_VOICE_PORT" = "9987" ] || VOICE_ADDR="$VOICE_ADDR:$TS_VOICE_PORT"
VS_ADDR="$VOICE_ADDR" "$PY" - "$BOT_TOML" << 'PY'
import os, re, sys
path = sys.argv[1]
with open(path, encoding="utf-8") as fh:
    text = fh.read()
address = os.environ["VS_ADDR"].replace('"', "")
text = re.sub(r'(?m)^(\s*address\s*=\s*)"[^"]*"', lambda m: m.group(1) + '"' + address + '"', text, count=1)
with open(path, "w", encoding="utf-8") as fh:
    fh.write(text)
PY

if [ -n "$YM_TOKEN" ]; then
  printf '%s\n' "$YM_TOKEN" > "$TOKEN_FILE"
fi

chown -R ts3bot:ts3bot "$INSTALL_DIR"
chmod 600 "$CONFIG"
[ -f "$TOKEN_FILE" ] && chmod 600 "$TOKEN_FILE"

# ------------------------------------------------------------------------------
# Сборка TS3AudioBot по версии сервера: к TeamSpeak 6 подключается только nightly
if [ -z "${VIBESPEAK_AUDIOBOT:-}" ] && [ "$AUDIOBOT_BUILD" = stable ]; then
  SERVER_VERSION=$(bridge_check --server-version 2>/dev/null | tail -n 1 || true)
  case "$SERVER_VERSION" in
    6.*) echo "Сервер TeamSpeak $SERVER_VERSION: нужна сборка TS3AudioBot nightly (0.12 к TeamSpeak 6 не подключается)."
         AUDIOBOT_BUILD=nightly ;;
  esac
fi
step "[5/6] TS3AudioBot ($AUDIOBOT_BUILD)..."
install_audiobot

# ------------------------------------------------------------------------------
# Утилита управления vibespeak
# ------------------------------------------------------------------------------
cat > /usr/local/bin/vibespeak << 'EOF'
#!/usr/bin/env bash
SERVICE=ts3audiobot
DIR=/opt/ts3audiobot
[ "$(id -u)" -eq 0 ] || exec sudo "$0" "$@"
EDITOR_BIN="${EDITOR:-nano}"
command -v "$EDITOR_BIN" >/dev/null 2>&1 || EDITOR_BIN="vi"

case "${1:-}" in
  status)  systemctl status "$SERVICE" --no-pager ;;
  start)   systemctl start "$SERVICE" && echo "Бот VibeSpeak запущен." ;;
  stop)    systemctl stop "$SERVICE" && echo "Бот VibeSpeak остановлен." ;;
  restart) systemctl restart "$SERVICE" && echo "Бот VibeSpeak перезапущен." ;;
  logs)    journalctl -u "$SERVICE" -f -n 100 ;;
  check)   cd "$DIR" && "$DIR/venv/bin/python3" ym_bridge.py --check ;;
  admin-key) cd "$DIR" && "$DIR/venv/bin/python3" ym_bridge.py --create-admin-key ;;
  version) cd "$DIR" && "$DIR/venv/bin/python3" ym_bridge.py --version ;;
  token)
    "$EDITOR_BIN" "$DIR/yandex_token.txt"
    [ -f "$DIR/yandex_token.txt" ] && chown ts3bot:ts3bot "$DIR/yandex_token.txt" && chmod 600 "$DIR/yandex_token.txt"
    (cd "$DIR" && "$DIR/venv/bin/python3" ym_bridge.py --check-token)
    systemctl restart "$SERVICE" && echo "Бот VibeSpeak перезапущен с новым токеном."
    ;;
  config)
    "$EDITOR_BIN" "$DIR/bridge_config.json"
    (cd "$DIR" && "$DIR/venv/bin/python3" ym_bridge.py --check-query)
    systemctl restart "$SERVICE" && echo "Бот VibeSpeak перезапущен с новыми настройками."
    ;;
  update)
    bash -c "$(curl -fsSL https://raw.githubusercontent.com/Roskud/teamspeak6-music-bot/main/debian-vps/install.sh)"
    ;;
  uninstall)
    read -r -p "Удалить VibeSpeak полностью (службу, $DIR и настройки)? [y/N]: " answer
    case "$answer" in
      y|Y|д|Д)
        systemctl disable --now "$SERVICE" 2>/dev/null || true
        rm -f "/etc/systemd/system/$SERVICE.service" && systemctl daemon-reload
        rm -rf "$DIR"
        userdel ts3bot 2>/dev/null || true
        rm -f /usr/local/bin/vibespeak
        echo "VibeSpeak удалён."
        ;;
      *) echo "Отменено." ;;
    esac
    ;;
  *)
    echo "Команды управления VibeSpeak:"
    echo "  vibespeak status     — статус бота"
    echo "  vibespeak logs       — логи в реальном времени (Ctrl+C — выход)"
    echo "  vibespeak check      — проверить пароль ServerQuery, TS3AudioBot и токен"
    echo "  vibespeak start      — запустить бота"
    echo "  vibespeak stop       — остановить бота"
    echo "  vibespeak restart    — перезапустить бота"
    echo "  vibespeak token      — изменить токен Яндекс.Музыки"
    echo "  vibespeak config     — изменить адрес сервера и пароль serveradmin"
    echo "  vibespeak admin-key  — создать ключ привилегий Server Admin"
    echo "  vibespeak update     — обновить VibeSpeak (настройки сохраняются)"
    echo "  vibespeak uninstall  — удалить VibeSpeak"
    ;;
esac
EOF
chmod 755 /usr/local/bin/vibespeak

# ------------------------------------------------------------------------------
step "[6/6] Служба systemd..."
install -m 644 "$REPO_DIR/debian-vps/ts3audiobot.service" /etc/systemd/system/ts3audiobot.service
systemctl daemon-reload
systemctl enable ts3audiobot >/dev/null 2>&1
START_TS=$(date '+%Y-%m-%d %H:%M:%S')
systemctl restart ts3audiobot

echo "Проверка запуска (до 60 секунд)..."
BRIDGE_OK=""; BOT_OK=""
for _ in $(seq 1 60); do
  sleep 1
  journal=$(journalctl -u ts3audiobot --since "$START_TS" --no-pager -o cat 2>/dev/null || true)
  case "$journal" in *"Connected and listening"*) BRIDGE_OK=1 ;; esac
  case "$journal" in *"Main bot"*"is online"*) BOT_OK=1 ;; esac
  [ -n "$BRIDGE_OK" ] && [ -n "$BOT_OK" ] && break
done
case "$journal" in
  *"Couldn't find libopus"*) warn "TS3AudioBot не нашёл libopus: установите пакет libopus-dev (apt-get install libopus-dev)" ;;
  *"Invalid license block type"*)
    warn "Сервер TeamSpeak 6: TS3AudioBot 0.12 к нему не подключается. Поставьте сборку nightly: VIBESPEAK_AUDIOBOT=nightly vibespeak update" ;;
  *"ICU package"*)           warn "TS3AudioBot не нашёл библиотеку ICU: установите пакет libicu (apt-cache search ^libicu)" ;;
  *libssl*|*OpenSSL*)        warn "TS3AudioBot не может загрузить OpenSSL: нужен пакет libssl1.1" ;;
esac

echo ""
echo -e "${GREEN}================================================================${NC}"
echo -e "${GREEN}  🎉 Установка VibeSpeak завершена (сервер: $TS_ADDRESS)${NC}"
echo -e "${GREEN}================================================================${NC}"
if [ -n "$BRIDGE_OK" ]; then ok "✅ Шлюз подключился к ServerQuery и принимает команды"
else warn "Шлюз не подключился к ServerQuery: проверьте пароль и порт (vibespeak check, vibespeak logs)"; fi
if [ -n "$BOT_OK" ]; then ok "✅ Бот 🎵 VibeSpeak зашёл на сервер TeamSpeak"
else warn "Бот ещё не появился на сервере TeamSpeak: смотрите vibespeak logs"; fi
echo ""
echo -e "Напишите в чат канала: ${CYAN}!play Король и Шут Лесник${NC}  или  ${CYAN}!help${NC}"
echo ""
echo -e "Команды на сервере (работают из любой папки):"
echo -e "  ${CYAN}vibespeak status${NC} | ${CYAN}logs${NC} | ${CYAN}check${NC} | ${CYAN}restart${NC} | ${CYAN}token${NC} | ${CYAN}config${NC} | ${CYAN}update${NC}"
echo ""
echo -e "Веб-интерфейс TS3AudioBot доступен только с этого сервера. С вашего компьютера:"
echo -e "  ${CYAN}ssh -L 58913:localhost:58913 root@<IP_VPS>${NC}  →  http://localhost:58913"
if ! is_local "$TS_ADDRESS"; then
  echo ""
  warn "Сервер TeamSpeak на другом хосте: добавьте IP этого VPS в query_ip_allowlist.txt" \
       "(query_ip_whitelist.txt в старых версиях) на сервере TeamSpeak, иначе защита от флуда" \
       "ServerQuery может временно заблокировать шлюз."
fi
