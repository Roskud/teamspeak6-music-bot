#!/usr/bin/env bash
# ==============================================================================
# Установка музыкального бота VibeSpeak на Debian / Ubuntu
# TeamSpeak 6 и TeamSpeak 3 • Яндекс.Музыка • Мульти-боты • Радио 24/7
#
# Повторный запуск обновляет бота и сохраняет настройки: bridge_config.json,
# yandex_token.txt и идентичность бота (bots/default/bot.toml).
# Ветка для загрузки файлов: VIBESPEAK_BRANCH=<ветка> (по умолчанию main).
# ==============================================================================
set -eo pipefail

INSTALL_DIR=/opt/ts3audiobot
CONFIG="$INSTALL_DIR/bridge_config.json"
TOKEN_FILE="$INSTALL_DIR/yandex_token.txt"
BOT_TOML="$INSTALL_DIR/bots/default/bot.toml"
BRANCH="${VIBESPEAK_BRANCH:-main}"
RAW_URL="https://raw.githubusercontent.com/Roskud/teamspeak6-music-bot/$BRANCH"
TS3AB_URL="https://github.com/Splamy/TS3AudioBot/releases/download/0.12.0/TS3AudioBot_linux_x64.tar.gz"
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
# grep без -q: с pipefail ранний выход grep -q обрывает ldconfig (SIGPIPE) и проверка «врёт»
have_libssl11() { ldconfig -p 2>/dev/null | grep -F 'libssl.so.1.1' >/dev/null; }
warn() { echo -e "${YELLOW}[Внимание] $*${NC}" >&2; }
fail() { echo -e "${RED}[Ошибка] $*${NC}" >&2; exit 1; }

echo -e "${BLUE}================================================================${NC}"
echo -e "${GREEN}  🎵 Установка Музыкального Бота VibeSpeak для TeamSpeak 6 / 3  ${NC}"
echo -e "${BLUE}  Яндекс.Музыка • Мульти-боты • Очередь • Радио Lo-Fi 24/7        ${NC}"
echo -e "${BLUE}================================================================${NC}"

[ "$(id -u)" -eq 0 ] || fail "Запустите скрипт от имени root (sudo ./install.sh)"
[ "$(uname -m)" = "x86_64" ] || fail "TS3AudioBot для Linux выпускается только для x86_64 (у вас: $(uname -m))."

# ------------------------------------------------------------------------------
step "[1/6] Установка системных пакетов..."
export DEBIAN_FRONTEND=noninteractive
apt-get update -y
apt-get install -y ffmpeg libopus0 curl ca-certificates tar python3 python3-venv \
  || fail "Не удалось установить обязательные пакеты (ffmpeg, libopus0, python3-venv)."
# Необязательные пакеты: их может не быть в некоторых выпусках
apt-get install -y nano >/dev/null 2>&1 || true
apt-get install -y libasound2 >/dev/null 2>&1 || apt-get install -y libasound2t64 >/dev/null 2>&1 || true

# TS3AudioBot 0.12 собран на .NET Core 3.1, которому нужен libssl1.1.
# В Debian 12+ и Ubuntu 22.04+ его нет в репозиториях: берём пакет из архива Debian 11 / Ubuntu 20.04.
if ! have_libssl11; then
  step "Установка libssl1.1 для .NET Core 3.1..."
  SSL_DEB=""
  for pool in https://deb.debian.org/debian/pool/main/o/openssl/ \
              https://archive.debian.org/debian/pool/main/o/openssl/ \
              http://security.ubuntu.com/ubuntu/pool/main/o/openssl/ \
              http://archive.ubuntu.com/ubuntu/pool/main/o/openssl/; do
    deb_name=$(curl -fsSL --max-time 20 "$pool" 2>/dev/null \
      | grep -oE 'libssl1\.1_[0-9A-Za-z.+~-]+_amd64\.deb' | sort -uV | tail -n 1 || true)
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
[ -x "$INSTALL_DIR/venv/bin/python3" ] || python3 -m venv "$INSTALL_DIR/venv"
"$INSTALL_DIR/venv/bin/pip" install --upgrade pip --quiet || true
"$INSTALL_DIR/venv/bin/pip" install --upgrade --quiet -r "$REPO_DIR/requirements.txt" \
  || fail "Не удалось установить Python-зависимости (requirements.txt)."

# ------------------------------------------------------------------------------
step "[4/6] TS3AudioBot 0.12.0 (Linux x64)..."
if [ ! -x "$INSTALL_DIR/TS3AudioBot" ]; then
  curl -fL --retry 3 "$TS3AB_URL" -o /tmp/ts3audiobot.tar.gz || fail "Не удалось скачать TS3AudioBot."
  tar -xzf /tmp/ts3audiobot.tar.gz -C "$INSTALL_DIR"
  rm -f /tmp/ts3audiobot.tar.gz
  chmod +x "$INSTALL_DIR/TS3AudioBot"
else
  echo "TS3AudioBot уже установлен."
fi

# ------------------------------------------------------------------------------
step "[5/6] Конфигурация и модули VibeSpeak..."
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
# TS3AudioBot создаёт новый лог-файл при каждом запуске: старые удаляем
find /opt/ts3audiobot/logs -name 'ts3audiobot_*.log' -mtime +14 -delete 2>/dev/null || true

PY_BIN=/opt/ts3audiobot/venv/bin/python3
[ -x "$PY_BIN" ] || PY_BIN=python3

"$PY_BIN" -u /opt/ts3audiobot/ym_bridge.py &
BRIDGE_PID=$!
/opt/ts3audiobot/TS3AudioBot --non-interactive &
BOT_PID=$!

stop_all() {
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
has_tty() { [ -t 0 ] || { : </dev/tty; } 2>/dev/null; }

ask() {  # ask "Вопрос" "значение по умолчанию" [secret]
  local prompt="$1" default="$2" secret="${3:-}" answer="" src=/dev/stdin
  [ -t 0 ] || src=/dev/tty
  if has_tty; then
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
  "$INSTALL_DIR/venv/bin/python3" - "$CONFIG" "$1" "$2" << 'PY'
import json, sys
try:
    with open(sys.argv[1], encoding="utf-8-sig") as fh:
        value = json.load(fh).get(sys.argv[2])
except Exception:
    value = None
print(sys.argv[3] if value in (None, "") else value, end="")
PY
}

echo ""
echo -e "${CYAN}================================================================${NC}"
echo -e "${GREEN}  ⚙️  Настройка подключения к серверу TeamSpeak                  ${NC}"
echo -e "${CYAN}================================================================${NC}"
echo "Если ваш TeamSpeak сервер расположен на этом же VPS — оставьте 127.0.0.1"
echo "Если сервер на другом хосте — введите его внешний IP адрес или домен."
echo ""

DEF_ADDR=$(cfg_get host 127.0.0.1)
DEF_VPORT=$(cfg_get voice_port 9987)
DEF_QPORT=$(cfg_get query_port 10011)
DEF_QPW=$(cfg_get query_password "")
DEF_TOKEN=""
[ -f "$TOKEN_FILE" ] && DEF_TOKEN=$(grep -v -e '^[[:space:]]*#' -e '^[[:space:]]*$' "$TOKEN_FILE" | head -n 1 | tr -d '\r ' || true)

TS_ADDRESS=$(ask "Адрес TeamSpeak сервера [$DEF_ADDR]: " "$DEF_ADDR")
TS_VOICE_PORT=$(ask_port "Голосовой порт TeamSpeak [$DEF_VPORT]: " "$DEF_VPORT")
echo "Порт ServerQuery: 10011 — обычный (TeamSpeak 3), 10022 — SSH (TeamSpeak 6)."
TS_QUERY_PORT=$(ask_port "Порт ServerQuery [$DEF_QPORT]: " "$DEF_QPORT")
echo ""
echo -e "${YELLOW}Пароль Query-пользователя 'serveradmin':${NC}"
echo "• Нужен шлюзу для приёма команд, создания временных ботов и защиты чата."
PW_HINT="Enter — без изменений"; [ -n "$DEF_QPW" ] || PW_HINT="ввод скрыт"
TS_QUERY_PASSWORD=$(ask "Пароль serveradmin [$PW_HINT]: " "$DEF_QPW" secret)
[ -n "$TS_QUERY_PASSWORD" ] || warn "Пароль serveradmin не задан: шлюз не сможет подключиться (vibespeak config)."
echo ""
TOKEN_HINT="Enter — пропустить"; [ -n "$DEF_TOKEN" ] && TOKEN_HINT="Enter — оставить текущий"
YM_TOKEN=$(ask "Токен Яндекс.Музыки (для полных треков) [$TOKEN_HINT]: " "$DEF_TOKEN" secret)

# bridge_config.json пишем через Python: корректно экранирует любые символы пароля
VS_HOST="$TS_ADDRESS" VS_VOICE_PORT="$TS_VOICE_PORT" VS_QUERY_PORT="$TS_QUERY_PORT" \
VS_QUERY_PASSWORD="$TS_QUERY_PASSWORD" "$INSTALL_DIR/venv/bin/python3" - "$CONFIG" << 'PY'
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
with open(path, "w", encoding="utf-8") as fh:
    json.dump(cfg, fh, ensure_ascii=False, indent=2)
    fh.write("\n")
PY

# Адрес сервера для основного бота (с портом, если он не стандартный)
VOICE_ADDR="$TS_ADDRESS"
case "$TS_ADDRESS" in *:*) VOICE_ADDR="[$TS_ADDRESS]" ;; esac
[ "$TS_VOICE_PORT" = "9987" ] || VOICE_ADDR="$VOICE_ADDR:$TS_VOICE_PORT"
VS_ADDR="$VOICE_ADDR" "$INSTALL_DIR/venv/bin/python3" - "$BOT_TOML" << 'PY'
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
  token)
    "$EDITOR_BIN" "$DIR/yandex_token.txt"
    [ -f "$DIR/yandex_token.txt" ] && chown ts3bot:ts3bot "$DIR/yandex_token.txt" && chmod 600 "$DIR/yandex_token.txt"
    systemctl restart "$SERVICE" && echo "Бот VibeSpeak перезапущен с новым токеном."
    ;;
  config)
    "$EDITOR_BIN" "$DIR/bridge_config.json"
    systemctl restart "$SERVICE" && echo "Бот VibeSpeak перезапущен с новыми настройками."
    ;;
  update)
    bash -c "$(curl -fsSL https://raw.githubusercontent.com/Roskud/teamspeak6-music-bot/main/debian-vps/install.sh)"
    ;;
  *)
    echo "Команды управления VibeSpeak:"
    echo "  vibespeak status   — статус бота"
    echo "  vibespeak logs     — логи в реальном времени (Ctrl+C — выход)"
    echo "  vibespeak start    — запустить бота"
    echo "  vibespeak stop     — остановить бота"
    echo "  vibespeak restart  — перезапустить бота"
    echo "  vibespeak token    — изменить токен Яндекс.Музыки"
    echo "  vibespeak config   — изменить адрес сервера и пароль serveradmin"
    echo "  vibespeak update   — обновить VibeSpeak (настройки сохраняются)"
    ;;
esac
EOF
chmod 755 /usr/local/bin/vibespeak

# ------------------------------------------------------------------------------
step "[6/6] Служба systemd..."
install -m 644 "$REPO_DIR/debian-vps/ts3audiobot.service" /etc/systemd/system/ts3audiobot.service
systemctl daemon-reload
systemctl enable ts3audiobot >/dev/null 2>&1
systemctl restart ts3audiobot
sleep 3
systemctl is-active --quiet ts3audiobot || warn "Служба ts3audiobot не запустилась: смотрите vibespeak logs"

echo ""
echo -e "${GREEN}================================================================${NC}"
echo -e "${GREEN}  🎉 Установка VibeSpeak успешно завершена!                     ${NC}"
echo -e "${GREEN}  Бот запущен и подключается к серверу: $TS_ADDRESS${NC}"
echo -e "${GREEN}================================================================${NC}"
echo -e "Удобные команды на сервере (работают из любой папки):"
echo -e "  Статус бота:       ${CYAN}vibespeak status${NC}"
echo -e "  Живые логи:        ${CYAN}vibespeak logs${NC}"
echo -e "  Перезапуск:        ${CYAN}vibespeak restart${NC}"
echo -e "  Смена токена:      ${CYAN}vibespeak token${NC}"
echo -e "  Смена IP/пароля:   ${CYAN}vibespeak config${NC}"
echo -e "  Обновление:        ${CYAN}vibespeak update${NC}"
echo ""
echo -e "Веб-интерфейс TS3AudioBot доступен только с этого сервера. С вашего компьютера:"
echo -e "  ${CYAN}ssh -L 58913:localhost:58913 root@<IP_VPS>${NC}  →  http://localhost:58913"
case "$TS_ADDRESS" in
  127.0.0.1|localhost|::1) ;;
  *)
    echo ""
    warn "Сервер TeamSpeak на другом хосте: добавьте IP этого VPS в query_ip_allowlist.txt" \
         "(query_ip_whitelist.txt в старых версиях) на сервере TeamSpeak, иначе защита от флуда" \
         "ServerQuery может временно заблокировать шлюз."
    ;;
esac
