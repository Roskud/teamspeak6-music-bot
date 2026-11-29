# 🐧 VibeSpeak — установка на Linux VPS (Debian / Ubuntu)

Пошаговая инструкция для установки музыкального бота **VibeSpeak** на виртуальный выделенный сервер (VPS) под **Debian 10 / 11 / 12** или **Ubuntu 20.04 / 22.04 / 24.04** (процессор x86_64, ARM64 или ARMv7).

---

## 📋 Что нужно перед началом

1. **VPS** с Debian или Ubuntu: достаточно 1 ядра процессора и 512–1024 МБ оперативной памяти, доступ `root`.
2. **Сервер TeamSpeak 3 или TeamSpeak 6** и пароль пользователя ServerQuery `serveradmin`:
   * **Сервер на этом же VPS** (`127.0.0.1`): пароль выводится в консоль при первом запуске сервера (`loginname= "serveradmin", password= "..."`).
   * **Сервер на другом хосте**: его IP или домен и пароль `serveradmin`. Добавьте IP вашего VPS в `query_ip_allowlist.txt` (в старых версиях — `query_ip_whitelist.txt`) на сервере TeamSpeak, иначе защита от флуда ServerQuery может временно заблокировать шлюз.
3. **Порт ServerQuery**: `10011` — обычный ServerQuery TeamSpeak 3, `10022` — SSH-ServerQuery (для TeamSpeak 6; шлюз сам переключается на SSH для этого порта).

---

## 🚀 Установка в одну команду

Подключитесь к VPS по Secure Shell (SSH) под `root` и выполните:

```bash
bash -c "$(curl -fsSL https://raw.githubusercontent.com/Roskud/teamspeak6-music-bot/main/debian-vps/install.sh)"
```

Скрипт скачает только нужные файлы VibeSpeak (не весь репозиторий), установит зависимости и TS3AudioBot, задаст вопросы и запустит бота как службу `systemd`.

Либо через клон репозитория:
```bash
git clone https://github.com/Roskud/teamspeak6-music-bot.git
cd teamspeak6-music-bot/debian-vps
sudo bash install.sh
```

Проверить ветку до слияния с `main` (например, с исправлениями):
```bash
VIBESPEAK_BRANCH=<ветка> bash -c "$(curl -fsSL https://raw.githubusercontent.com/Roskud/teamspeak6-music-bot/<ветка>/debian-vps/install.sh)"
```

---

## ⚙️ Что спросит мастер установки

Каждый ответ сразу проверяется: установщик пробует войти в ServerQuery и проверяет токен; при ошибке переспрашивает (до 3 раз).

1. **Адрес сервера TeamSpeak** (`127.0.0.1` по умолчанию) — Enter, если сервер на этом же VPS; иначе IP или домен.
2. **Голосовой порт** (`9987` по умолчанию). Нестандартный порт записывается и в `bot.toml` основного бота, и в настройки временных ботов.
3. **Порт ServerQuery**: если сервер TeamSpeak на этом же VPS, установщик сам найдёт его порт (`10011` — TeamSpeak 3, `10022` — SSH-ServerQuery TeamSpeak 6).
4. **Пароль serveradmin** — ввод скрыт. Забыли пароль? На своём сервере его можно задать параметром запуска `serveradmin_password=новый_пароль`.
5. **Токен Яндекс.Музыки** — для полных треков без лимита 30 секунд (как получить — в основном [README](../README.md#-полные-треки-без-лимита-30-секунд)); ввод скрыт, Enter — добавить позже.

При повторном запуске мастер предлагает текущие значения: достаточно нажимать Enter.

В конце установщик запускает бота и показывает, подключился ли шлюз к ServerQuery и зашёл ли бот на сервер.

### Установка без вопросов

```bash
sudo VIBESPEAK_NONINTERACTIVE=1 VIBESPEAK_QUERY_PASSWORD='пароль' VIBESPEAK_TOKEN='y0_...' bash install.sh
```

Переменные: `VIBESPEAK_HOST`, `VIBESPEAK_VOICE_PORT`, `VIBESPEAK_QUERY_PORT`, `VIBESPEAK_QUERY_PASSWORD`, `VIBESPEAK_TOKEN`, `VIBESPEAK_YANDEX_PROXY`, `VIBESPEAK_BRANCH`.

---

## 🔄 Обновление

```bash
vibespeak update
```

Обновление сохраняет `bridge_config.json`, `yandex_token.txt` и `bots/default/bot.toml` — в нём хранится идентичность бота, поэтому выданные боту группы и права на сервере не теряются.

---

## 🎛️ Управление ботом (утилита vibespeak)

```bash
vibespeak status     # статус бота
vibespeak logs       # логи в реальном времени (Ctrl+C — выход)
vibespeak check      # проверить пароль ServerQuery, TS3AudioBot и токен
vibespeak restart    # перезапуск
vibespeak token      # изменить токен Яндекс.Музыки (с проверкой)
vibespeak config     # изменить адрес сервера или пароль serveradmin (с проверкой)
vibespeak admin-key  # создать одноразовый ключ привилегий Server Admin
vibespeak update     # обновить VibeSpeak
vibespeak stop       # остановить
vibespeak start      # запустить
vibespeak uninstall  # удалить VibeSpeak
```

Стандартные команды `systemd` тоже работают:
```bash
sudo systemctl status ts3audiobot
sudo journalctl -u ts3audiobot -f
sudo systemctl restart ts3audiobot
```

Служба запускает TS3AudioBot и шлюз вместе: если один из процессов завершится, `systemd` перезапустит оба через 5 секунд; при остановке оба корректно отключаются от сервера.

---

## 🌐 Веб-интерфейс TS3AudioBot

Веб-интерфейс слушает только `localhost:58913`. Откройте его через SSH-туннель со своего компьютера:

```bash
ssh -L 58913:localhost:58913 root@IP_VPS
```

и затем `http://localhost:58913` в браузере.

---

## 🔍 Решение проблем

Начните с `vibespeak check` — он покажет, что именно не работает.

### 1. Бот не заходит на сервер
* Проверьте, что сервер TeamSpeak запущен:
  ```bash
  ss -tuln | grep -E '9987|10011|10022'
  ```
* Если сервер на другом VPS, откройте в фаерволе (UFW / iptables) порт `9987/udp` и порт ServerQuery (`10011/tcp` или `10022/tcp`).
* Проверьте адрес и порты: `vibespeak config`.
* В логах `libssl` / `OpenSSL`: TS3AudioBot (.NET Core 3.1) нужен `libssl1.1`. Установщик ставит его сам; если это не удалось, он предупредит — установите пакет `libssl1.1` вручную.

### 2. Бот зашёл, но не реагирует на команды
* Откройте `vibespeak logs`. Строка `ServerQuery login rejected` — **неверный пароль `serveradmin`**: исправьте его через `vibespeak config` (бот перезапустится сам).
* Строка `connection failed, you are banned` — сервер временно заблокировал IP за флуд: добавьте IP VPS в `query_ip_allowlist.txt` на сервере TeamSpeak.
* В личных сообщениях основному боту команды пишутся через `!` (`!play`, а не `/play`).

### 3. Треки играют только 30 секунд
* Не указан токен Яндекс.Музыки или он устарел (в логах: `Token rejected`). Укажите новый: `vibespeak token`.

### 4. «Яндекс.Музыка недоступна из страны... (ошибка 451)»
* VPS находится вне региона Яндекс.Музыки. Добавьте в `bridge_config.json` прокси в стране, где сервис доступен: `"yandex_proxy": "socks5://логин:пароль@хост:1080"` (или `http://хост:3128`), затем `vibespeak restart`. Радио работает без прокси.

### 5. TS3AudioBot перезапускается по кругу
* `Couldn't find libopus` — установите `libopus-dev` (`apt-get install libopus-dev`); новый установщик ставит его сам.
* Ошибки OpenSSL/`libssl` — нужен пакет `libssl1.1` (установщик пытается поставить его автоматически).

---

## 📂 Пути к файлам на сервере

* Каталог бота: `/opt/ts3audiobot`
* Настройки шлюза: `/opt/ts3audiobot/bridge_config.json` (все поля — в разделе «Настройки шлюза» основного [README](../README.md))
* Токен Яндекс.Музыки: `/opt/ts3audiobot/yandex_token.txt`
* Конфигурация основного бота: `/opt/ts3audiobot/bots/default/bot.toml`
* Конфигурация и права TS3AudioBot: `/opt/ts3audiobot/ts3audiobot.toml`, `/opt/ts3audiobot/rights.toml`
* Логи: `journalctl -u ts3audiobot` и `/opt/ts3audiobot/logs` (файлы старше 14 дней удаляются при запуске)
