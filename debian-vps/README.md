# VibeSpeak на Linux VPS (Debian / Ubuntu)

Пошаговая установка музыкального бота **VibeSpeak** на виртуальный выделенный сервер (VPS) с **Debian 10–12** или **Ubuntu 20.04–26.04** (процессор x86_64, ARM64 или ARMv7). Общее описание бота — в основном [README](../README.md).

<img src="../assets/install-linux.png" alt="Установка на VPS рядом с сервером TeamSpeak 6" width="920"/>

---

## Что нужно перед началом

1. **VPS** с Debian или Ubuntu: достаточно одного ядра и 512 МБ–1 ГБ памяти, доступ `root`.
2. **Сервер TeamSpeak 3 или TeamSpeak 6** и пароль пользователя ServerQuery `serveradmin`:
   - **сервер на этом же VPS** (`127.0.0.1`): пароль выводится при первом запуске сервера (`loginname= "serveradmin", password= "..."`);
   - **сервер на другом хосте**: его IP или домен и пароль `serveradmin`.
3. **Порт ServerQuery**: `10011` — обычный ServerQuery TeamSpeak 3, `10022` — SSH-ServerQuery (в TeamSpeak 6 только он; шлюз сам переключается на SSH для этого порта).

> [!IMPORTANT]
> В **TeamSpeak 6** SSH-ServerQuery по умолчанию выключен: запустите сервер с параметром `--query-ssh-enable` или переменной `TSSERVER_QUERY_SSH_ENABLED=1` (в Docker — в `environment`). Свой пароль `serveradmin` можно задать параметром `--query-admin-password` (`TSSERVER_QUERY_ADMIN_PASSWORD`).

> [!WARNING]
> Если сервер TeamSpeak на **другом** хосте, добавьте IP вашего VPS в `query_ip_allowlist.txt` (в старых версиях — `query_ip_whitelist.txt`) на сервере TeamSpeak, иначе защита от флуда ServerQuery может временно заблокировать шлюз.

---

## Установка в одну команду

Подключитесь к VPS по SSH под `root` и выполните:

```bash
bash -c "$(curl -fsSL https://raw.githubusercontent.com/Roskud/teamspeak6-music-bot/main/debian-vps/install.sh)"
```

Скрипт скачает только нужные файлы VibeSpeak (не весь репозиторий), установит зависимости и TS3AudioBot, задаст вопросы и запустит бота как службу `systemd`.

Либо из клона репозитория:

```bash
git clone https://github.com/Roskud/teamspeak6-music-bot.git
cd teamspeak6-music-bot/debian-vps
sudo bash install.sh
```

Проверить ветку до слияния с `main`:

```bash
VIBESPEAK_BRANCH=<ветка> bash -c "$(curl -fsSL https://raw.githubusercontent.com/Roskud/teamspeak6-music-bot/<ветка>/debian-vps/install.sh)"
```

---

## Шаги установщика

| Шаг | Что происходит |
|---|---|
| 1. Системные пакеты | ffmpeg, libopus, Python и `venv` |
| 2. Пользователь и каталог | Служебный пользователь `ts3bot`, каталог `/opt/ts3audiobot` |
| 3. Окружение Python | Библиотеки `yandex-music` и `paramiko` |
| 4. Настройка | Вопросы мастера (ниже) с проверкой каждого ответа |
| 5. TS3AudioBot | Сборка по версии сервера: 0.12.0 для TeamSpeak 3, nightly для TeamSpeak 6 |
| 6. Служба | `systemd`, команда `vibespeak`, запуск и проверка, что бот зашёл на сервер |

Мастер спрашивает:

1. **Адрес сервера TeamSpeak** (`127.0.0.1` по умолчанию) — Enter, если сервер на этом же VPS; иначе IP или домен.
2. **Голосовой порт** (`9987`). Нестандартный порт записывается и для основного бота, и для временных.
3. **Порт ServerQuery** — для сервера на этом же VPS установщик найдёт его сам.
4. **Пароль `serveradmin`** — ввод скрыт. Установщик сразу пробует войти и при ошибке переспрашивает (до трёх раз). Забыли пароль своего сервера TeamSpeak 3 — задайте новый параметром запуска `serveradmin_password=...`.
5. **Токен Яндекс.Музыки** — для полных треков (как получить — в [README](../README.md#полные-треки-токен-яндексмузыки)); ввод скрыт, Enter — добавить позже. Если Яндекс.Музыка недоступна из страны VPS, установщик предложит прокси.

При повторном запуске мастер предлагает текущие значения: достаточно нажимать Enter.

### Установка без вопросов

```bash
sudo VIBESPEAK_NONINTERACTIVE=1 VIBESPEAK_QUERY_PASSWORD='пароль' VIBESPEAK_TOKEN='y0_...' bash install.sh
```

| Переменная | Значение |
|---|---|
| `VIBESPEAK_HOST`, `VIBESPEAK_VOICE_PORT`, `VIBESPEAK_QUERY_PORT` | Адрес сервера, голосовой порт, порт ServerQuery |
| `VIBESPEAK_QUERY_PASSWORD` | Пароль `serveradmin` |
| `VIBESPEAK_TOKEN`, `VIBESPEAK_YANDEX_PROXY` | Токен и прокси для Яндекс.Музыки |
| `VIBESPEAK_AUDIOBOT` | `stable` или `nightly`: принудительно выбрать сборку TS3AudioBot |
| `VIBESPEAK_BRANCH` | Ветка репозитория, из которой брать файлы |

---

## Обновление

```bash
vibespeak update
```

Обновление сохраняет `bridge_config.json`, `yandex_token.txt` и `bots/default/bot.toml` — в нём хранится идентичность бота, поэтому выданные боту группы и права на сервере не теряются. Если сервер перешёл на TeamSpeak 6, обновление само поставит сборку TS3AudioBot nightly.

---

## Управление

```bash
vibespeak status     # статус бота
vibespeak logs       # логи в реальном времени (Ctrl+C — выход)
vibespeak check      # проверить ServerQuery, TS3AudioBot и токен
vibespeak restart    # перезапуск
vibespeak token      # изменить токен Яндекс.Музыки (с проверкой)
vibespeak config     # изменить адрес сервера или пароль serveradmin (с проверкой)
vibespeak admin-key  # одноразовый ключ привилегий Server Admin
vibespeak update     # обновить VibeSpeak
vibespeak stop       # остановить
vibespeak start      # запустить
vibespeak uninstall  # удалить VibeSpeak
```

Стандартные команды `systemd` тоже работают: `systemctl status ts3audiobot`, `journalctl -u ts3audiobot -f`, `systemctl restart ts3audiobot`.

Служба запускает TS3AudioBot и шлюз вместе: если один из процессов завершится, `systemd` перезапустит оба через 5 секунд; при остановке оба корректно отключаются от сервера.

---

## Веб-интерфейс TS3AudioBot

Веб-интерфейс слушает только `localhost:58913`. Откройте его через SSH-туннель со своего компьютера и затем `http://localhost:58913` в браузере:

```bash
ssh -L 58913:localhost:58913 root@IP_VPS
```

---

## Решение проблем

Начните с `vibespeak check` — он покажет, что именно не работает.

**Бот не заходит на сервер**
- Сервер TeamSpeak запущен? `ss -tuln | grep -E '9987|10011|10022'`.
- Сервер на другом VPS: откройте в фаерволе `9987/udp` и порт ServerQuery (`10011/tcp` или `10022/tcp`).
- В логах `Invalid license block type 8` — это TeamSpeak 6, нужна сборка nightly: `VIBESPEAK_AUDIOBOT=nightly vibespeak update`.
- Ошибки `libssl` / OpenSSL у сборки 0.12.0 — нужен `libssl1.1`; установщик ставит его сам и предупредит, если не смог.

**Бот зашёл, но не реагирует на команды**
- В `vibespeak logs` строка `login rejected` — неверный пароль `serveradmin`: `vibespeak config`.
- `you are banned` — сервер временно заблокировал IP за флуд: добавьте IP VPS в `query_ip_allowlist.txt`.
- `нет соединения` с TeamSpeak 6 — включён ли SSH-ServerQuery (`--query-ssh-enable`)?
- В личных сообщениях основному боту команды пишутся через `!` (`!play`, а не `/play`).

**Треки играют только 30 секунд** — нет токена Яндекс.Музыки или он устарел (`Token rejected` в логах): `vibespeak token`.

**«Яндекс.Музыка недоступна из страны... (ошибка 451)»** — VPS вне региона Яндекс.Музыки. Добавьте в `bridge_config.json` прокси в стране, где сервис доступен: `"yandex_proxy": "socks5://логин:пароль@хост:1080"` (или `http://хост:3128`), затем `vibespeak restart`. Радио работает без прокси.

**TS3AudioBot перезапускается по кругу** — `Couldn't find libopus`: `apt-get install libopus-dev` (установщик ставит его сам).

---

## Файлы на сервере

| Путь | Что там |
|---|---|
| `/opt/ts3audiobot` | Каталог бота |
| `/opt/ts3audiobot/bridge_config.json` | Настройки шлюза (все поля — в [README](../README.md#настройки-шлюза)) |
| `/opt/ts3audiobot/yandex_token.txt` | Токен Яндекс.Музыки |
| `/opt/ts3audiobot/bots/default/bot.toml` | Основной бот и его идентичность |
| `/opt/ts3audiobot/ts3audiobot.toml`, `rights.toml` | Конфигурация и права TS3AudioBot |
| `/opt/ts3audiobot/.audiobot_build` | Установленная сборка TS3AudioBot: `stable` или `nightly` |
| `journalctl -u ts3audiobot`, `/opt/ts3audiobot/logs` | Логи (файлы старше 14 дней удаляются при запуске) |
