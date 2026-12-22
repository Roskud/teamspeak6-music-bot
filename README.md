<div align="center">

<img src="assets/banner.png" alt="VibeSpeak — музыкальный бот для TeamSpeak 6 и TeamSpeak 3" width="920"/>

# VibeSpeak — музыкальный бот для TeamSpeak 6 и 3

**Яндекс.Музыка, очередь, временные боты в каналах и интернет-радио на вашем сервере TeamSpeak**  
Linux (VPS) и Windows · Установка одной командой · Проверяется на настоящих серверах TeamSpeak 6 и 3

[![Русский](https://img.shields.io/badge/Язык-Русский-f5a524?style=flat-square)](README.md)
[![English](https://img.shields.io/badge/Language-English-2b3242?style=flat-square)](README.en.md)
![TeamSpeak 6 | 3](https://img.shields.io/badge/TeamSpeak-6%20%7C%203-1f6feb?style=flat-square)
![Linux | Windows](https://img.shields.io/badge/Linux%20%7C%20Windows-x64%20%C2%B7%20ARM-3fcf8e?style=flat-square)
[![tests](https://img.shields.io/github/actions/workflow/status/Roskud/teamspeak6-music-bot/tests.yml?branch=main&label=tests&style=flat-square)](https://github.com/Roskud/teamspeak6-music-bot/actions/workflows/tests.yml)
[![live e2e](https://img.shields.io/github/actions/workflow/status/Roskud/teamspeak6-music-bot/e2e.yml?branch=main&label=live%20e2e&style=flat-square)](https://github.com/Roskud/teamspeak6-music-bot/actions/workflows/e2e.yml)
[![License: GPL-3.0](https://img.shields.io/badge/License-GPL--3.0-4f545c?style=flat-square)](LICENSE)

</div>

---

## Быстрая установка

**Linux (VPS с Debian или Ubuntu)** — под `root`:

```bash
bash -c "$(curl -fsSL https://raw.githubusercontent.com/Roskud/teamspeak6-music-bot/main/debian-vps/install.sh)"
```

**Windows 10 / 11 / Server 2016+** — [скачайте архив](https://github.com/Roskud/teamspeak6-music-bot/archive/refs/heads/main.zip), распакуйте (например, в `C:\VibeSpeak`) и запустите `install.bat`.

Установщик спросит адрес сервера TeamSpeak, пароль `serveradmin` и токен Яндекс.Музыки и сразу их проверит: при ошибке переспросит. Сборку TS3AudioBot он подберёт под версию сервера (для TeamSpeak 6 — nightly), включит автозапуск, запустит бота и убедится, что тот зашёл на сервер. TS3AudioBot, ffmpeg и Python скачиваются с официальных сайтов. Остаётся написать в чат канала `!play Король и Шут Лесник`.

<img src="assets/install-linux.png" alt="Установка на VPS рядом с сервером TeamSpeak 6" width="920"/>

> [!TIP]
> **Установка без вопросов** (Ansible, cloud-init, свои скрипты):
> ```bash
> sudo VIBESPEAK_NONINTERACTIVE=1 VIBESPEAK_QUERY_PASSWORD='пароль' VIBESPEAK_TOKEN='y0_...' bash install.sh
> ```
> На Windows: `powershell -ExecutionPolicy Bypass -File windows\install.ps1 -NonInteractive -QueryPassword "пароль" -Token "y0_..."`.

---

## Как это выглядит

Команды пишутся в чат канала, в чат сервера или в личные сообщения боту; ответ приходит туда же, откуда пришла команда.

<img src="assets/chat.png" alt="Команды и ответы бота в чате канала TeamSpeak" width="920"/>

> [!NOTE]
> Изображения в этом README — макеты, отрисованные из HTML в `docs/mockup`, а не снимки клиента TeamSpeak. Тексты ответов бота и вывод установщиков в них настоящие.

---

## Возможности

- **Яндекс.Музыка**
  - Поиск по названию и исполнителю: `!play Король и Шут Лесник`; если найден исполнитель, играет его самый популярный трек.
  - Ссылки на трек, альбом, исполнителя (10 популярных треков) и плейлист (до 500 треков, в случайном порядке).
  - С токеном — полные треки (MP3 до 320 kbps), без токена — 30-секундные отрывки, бот об этом предупреждает.
  - Аватар бота меняется на обложку текущего трека, а имя — на исполнителя и название песни. После остановки возвращаются обычные имя и аватар; слишком длинные названия сокращаются до лимита TeamSpeak.
  - Перед воспроизведением трек целиком сохраняется в локальный кэш: сетевые колебания Яндекса не прерывают звук. Кэш ограничен 256 МБ и очищается через 7 дней; при ошибке загрузки используется обычный поток.
- **Очередь** — `!play` во время воспроизведения не прерывает песню, а ставит новую в очередь; альбомы и плейлисты попадают в неё целиком. `!queue`, `!skip`, `!remove`, `!shuffle`, `!clear`, повтор трека — `!loop`.
- **Временные боты**
  - `!bot add` зовёт в ваш канал `VibeSpeak #2`, `#3` и т.д. (по умолчанию до трёх одновременно); у каждого бота своя очередь, громкость и повтор.
  - `!play`, `!radio` или `!lofi` в канале без бота сами создают временного.
  - Бот уходит через 20 секунд после того, как канал опустел. Кикнутый или перетащенный в канал по умолчанию — удаляется, перетащенный в другой канал — продолжает играть там.
- **Интернет-радио** — 11 станций, `!lofi` включает Lo-Fi Hip Hop 24/7.
- **Каналы на N человек** — в канале с `[N]` в названии (например, «Дуо [2]») шлюз держит лимит мест N + 1 + музыкальные боты в канале: ни служебное подключение шлюза, ни бот не займут место человека.
- **Без «призраков»** — зависшие служебные подключения `YB_Chan…` после обрыва связи шлюз убирает сам.
- **Меньше звуков «кто-то зашёл»** — служебный слушатель канала остаётся в опустевшем канале ещё 15 минут и не заходит в каналы из `"listen_exclude": [id, ...]` в `bridge_config.json` (например, «Создать комнату», AFK).
- **Чистый чат** — одно сообщение на действие, без ошибок прав и BBCode; команды других ботов шлюз не трогает. Работают префиксы `!` и `/`.
- **TeamSpeak 6 и 3** — обычный ServerQuery (`10011`) и SSH-ServerQuery (`10022`, единственный вариант в TeamSpeak 6); порт локального сервера установщик находит сам.
- **Самопроверка** — пароль, токен и доступность Яндекс.Музыки проверяются при вводе, `vibespeak check` — в любой момент.

---

## Команды

| Команда | Алиасы | Что делает |
|---|---|---|
| `!play <название>` | `!p`, `!плей`, `!играй` | Включить песню (если музыка уже играет — добавить в очередь) |
| `!play <ссылка>` | `!p <ссылка>` | Трек, альбом, исполнитель или плейлист Яндекс.Музыки |
| `!queue` | `!q`, `!очередь` | Очередь, время трека и статус повтора |
| `!skip` | `!next`, `!скип`, `!дальше` | Следующий трек |
| `!remove <номер>` | `!del`, `!удалить` | Удалить трек из очереди |
| `!shuffle` | `!mix`, `!перемешать` | Перемешать очередь |
| `!clear` | `!очистить` | Очистить очередь (текущий трек доиграет) |
| `!loop` | `!repeat`, `!повтор` | Повтор текущего трека |
| `!pause` | `!пауза`, `!resume` | Пауза / продолжить |
| `!stop` | `!s`, `!стоп` | Остановить музыку и очистить очередь |
| `!volume <0..100>` | `!vol`, `!громкость` | Громкость (без числа — текущая) |
| `!song` | `!np`, `!трек` | Что играет сейчас |
| `!radio [номер]` | `!r`, `!радио` | Список радиостанций или включить станцию |
| `!lofi` | `!лофи` | Lo-Fi Hip Hop 24/7 |
| `!bot add` | `!bot new`, `!bot +` | Позвать временного бота в ваш канал |
| `!bot remove` | `!bot kick`, `!bot del` | Отпустить временного бота |
| `!bot list` | `!bots`, `!боты` | Активные боты, их каналы и статус |
| `!help` | `!commands`, `!помощь` | Справка по командам |

<details>
<summary><b>Радиостанции</b> (<code>!radio &lt;номер&gt;</code>)</summary>

| Номер | Станция | Жанр |
|:---:|---|---|
| 1 | Hunter FM Lo-Fi Hip Hop | Lo-Fi для отдыха и учёбы, 24/7 |
| 2 | FluxFM Chillhop HQ | Chillhop и биты |
| 3 | Lo-Fi Girl 24/7 | Классический Lo-Fi Hip Hop |
| 4 | Nightride Chillsynth | Синтвейв, чиллвейв |
| 5 | Radio Record | Танцевальная музыка, EDM |
| 6 | DFM | Клубная музыка |
| 7 | Europa Plus | Мировые и российские хиты |
| 8 | Energy NRJ | Молодёжные хиты |
| 9 | Relax FM | Лаунж, эмбиент |
| 10 | Наше Радио | Русский рок |
| 11 | Маруся FM | Русская поп-музыка |

</details>

---

## Полные треки: токен Яндекс.Музыки

Без авторизации Яндекс.Музыка отдаёт только 30-секундные отрывки.

1. Откройте [страницу авторизации Яндекса](https://oauth.yandex.ru/authorize?response_type=token&client_id=23cabbbdc6cd418abb4b39c32c41195d) и войдите в аккаунт.
2. Браузер перейдёт на адрес вида `https://music.yandex.ru/#access_token=y0_AgAAAA...&token_type=bearer&...`.
3. Скопируйте токен (начинается с `y0_`) или весь адрес — шлюз сам извлечёт токен.
4. Вставьте его, когда установщик спросит. Позже: `vibespeak token`.

Установщик проверит токен и покажет аккаунт и наличие Яндекс Плюс.

> [!IMPORTANT]
> **Регион.** Яндекс.Музыка работает не во всех странах. С сервера за пределами её региона Яндекс отвечает ошибкой **451** (например, с серверов в США). Установщик это обнаружит и предложит прокси в стране, где сервис доступен: `socks5://логин:пароль@хост:1080` или `http://хост:3128` (поле `yandex_proxy` в `bridge_config.json`). Радио работает в любой стране.

---

## Установка подробно

### Linux (VPS)

Подойдёт VPS с Debian 10–12 или Ubuntu 20.04–26.04 на x86_64, ARM64 или ARMv7: хватает одного ядра и 512 МБ–1 ГБ памяти.

1. Ставит пакеты (ffmpeg, libopus, Python), окружение Python и пользователя службы `ts3bot`.
2. Спрашивает и проверяет подключение: адрес сервера (Enter — сервер на этом же VPS), порты, пароль `serveradmin`, токен Яндекс.Музыки и регион.
3. По версии сервера выбирает TS3AudioBot: 0.12.0 для TeamSpeak 3, сборку nightly для TeamSpeak 6.
4. Создаёт службу `systemd` и команду `vibespeak`, запускает бота и показывает, подключился ли шлюз и зашёл ли бот на сервер.

Повторный запуск (или `vibespeak update`) обновляет бота и сохраняет настройки: адрес, пароль, токен и идентичность бота — выданные ему на сервере группы не теряются. Подробности и решение проблем — в [debian-vps/README.md](debian-vps/README.md).

| Переменная | Значение |
|---|---|
| `VIBESPEAK_NONINTERACTIVE=1` | Не задавать вопросов |
| `VIBESPEAK_HOST`, `VIBESPEAK_VOICE_PORT`, `VIBESPEAK_QUERY_PORT` | Адрес сервера, голосовой порт, порт ServerQuery |
| `VIBESPEAK_QUERY_PASSWORD` | Пароль `serveradmin` |
| `VIBESPEAK_TOKEN`, `VIBESPEAK_YANDEX_PROXY` | Токен и прокси для Яндекс.Музыки |
| `VIBESPEAK_AUDIOBOT` | `stable` или `nightly` — принудительно выбрать сборку TS3AudioBot |
| `VIBESPEAK_BRANCH` | Ветка репозитория, из которой брать файлы |

> [!WARNING]
> Если сервер TeamSpeak на **другом** хосте, добавьте IP бота в `query_ip_allowlist.txt` сервера TeamSpeak (в старых версиях — `query_ip_whitelist.txt`), иначе защита от флуда ServerQuery может временно заблокировать шлюз. Порт ServerQuery (`10011` или `10022`) должен быть открыт в фаерволе.

### Windows

<img src="assets/install-windows.png" alt="Установка на Windows вместе с локальным сервером TeamSpeak 3" width="920"/>

1. [Скачайте архив](https://github.com/Roskud/teamspeak6-music-bot/archive/refs/heads/main.zip), распакуйте и запустите `install.bat`.
2. Установщик предложит права администратора — тогда бот будет стартовать вместе с Windows даже без входа в систему (без прав — при входе пользователя).
3. Скачает TS3AudioBot, портативный Python (используется только ботом и систему не меняет) и ffmpeg — около 130 МБ.
4. Найдёт сервер TeamSpeak на этом компьютере или спросит адрес. Если сервера нет, предложит поставить бесплатный TeamSpeak 3: сам задаст пароль ServerQuery и выдаст ключ администратора (в клиенте: «Права» → «Использовать ключ привилегий»; ключ сохраняется в `server\credentials.txt`).

`start.bat` запускает бота в окне с логом, если автозапуск не нужен. Логи: `bot\logs\bridge.log` (шлюз) и `bot\logs\ts3audiobot_*.log`.

| Параметр `windows\install.ps1` | Значение |
|---|---|
| `-NonInteractive` | Не задавать вопросов |
| `-ServerHost`, `-VoicePort`, `-QueryPort`, `-QueryPassword` | Подключение к серверу TeamSpeak |
| `-Token`, `-YandexProxy` | Токен и прокси для Яндекс.Музыки |
| `-AudioBot stable` / `nightly` | Принудительно выбрать сборку TS3AudioBot |
| `-Autostart yes` / `no` | Автозапуск через Планировщик заданий |
| `-LocalServer yes -AcceptTeamSpeakLicense` | Поставить локальный сервер TeamSpeak 3 |
| `-NoStart` | Не запускать бота после установки |

### TeamSpeak 6

- В TeamSpeak 6 есть только SSH-ServerQuery, и по умолчанию он выключен. Включите его параметром `--query-ssh-enable` или переменной `TSSERVER_QUERY_SSH_ENABLED=1` (в Docker — в `environment`). Порт — `10022`.
- Пароль `serveradmin` сервер печатает при первом запуске; задать свой можно параметром `--query-admin-password` (`TSSERVER_QUERY_ADMIN_PASSWORD`).
- TS3AudioBot 0.12.0 к TeamSpeak 6 не подключается («Invalid license block type 8»), поэтому установщики сами ставят сборку nightly из ветки develop.
- В автотестах на TeamSpeak 6.0.0-beta14 проходят те же проверки, что и на TeamSpeak 3: команды в канале и в личке, радио, временные боты.

---

## Как это устроено

<img src="assets/architecture.png" alt="Схема: сервер TeamSpeak, шлюз VibeSpeak, TS3AudioBot, Яндекс.Музыка и радио" width="920"/>

- **Шлюз** `bot/ym_bridge.py` подключается к серверу TeamSpeak через ServerQuery, получает команды из чата, ищет музыку и управляет TS3AudioBot через его Web API.
- **TS3AudioBot** — голосовые клиенты: основной бот и временные боты в каналах. Звук они берут из локального потока шлюза.
- Web API (`58913`) и поток (`58925`) слушают только `127.0.0.1`.

---

## Управление

Команда `vibespeak` на Linux и `vibespeak.bat` в папке бота на Windows:

| Команда | Что делает |
|---|---|
| `vibespeak status` | Состояние бота |
| `vibespeak logs` | Логи в реальном времени |
| `vibespeak check` | Проверить ServerQuery, TS3AudioBot и токен Яндекс.Музыки |
| `vibespeak start` / `stop` / `restart` | Запуск, остановка, перезапуск |
| `vibespeak config` | Изменить подключение к серверу (с проверкой) |
| `vibespeak token` | Изменить токен Яндекс.Музыки (с проверкой) |
| `vibespeak admin-key` | Одноразовый ключ привилегий Server Admin |
| `vibespeak update` | Обновить бота, сохранив настройки |
| `vibespeak uninstall` | Удалить бота |

---

## Проверка и частые проблемы

```text
$ vibespeak check
✅ ServerQuery 127.0.0.1:10022: вход выполнен (TeamSpeak 6.0.0-beta14 Linux, протокол ssh)
✅ TS3AudioBot Web API: отвечает (ботов: 1)
✅ Яндекс.Музыка: токен принят (аккаунт ivan, Яндекс Плюс: есть)
```

| Признак | Причина и решение |
|---|---|
| `ServerQuery ... вход отклонён` | Неверный пароль `serveradmin`: `vibespeak config` |
| `нет соединения` с другим хостом, `you are banned` | IP бота в `query_ip_allowlist.txt` сервера TeamSpeak, порт ServerQuery открыт в фаерволе |
| `нет соединения` с TeamSpeak 6 | SSH-ServerQuery выключен: запустите сервер с `--query-ssh-enable` |
| Бот не заходит на TeamSpeak 6, `Invalid license block type 8` | Нужна сборка nightly: `VIBESPEAK_AUDIOBOT=nightly vibespeak update` |
| `ошибка 451` | Яндекс.Музыка недоступна из страны сервера: задайте `yandex_proxy` |
| Треки по 30 секунд | Нет токена или он устарел: `vibespeak token` |
| Команды в личке не работают | В личных сообщениях основному боту пишите через `!`, а не `/` |

---

## Веб-интерфейс TS3AudioBot

Веб-интерфейс и Web API слушают только `localhost:58913`: Web API даёт права администратора любому запросу с этой машины, поэтому наружу он не открыт. На Windows откройте `http://localhost:58913`, с VPS — через SSH-туннель:

```bash
ssh -L 58913:localhost:58913 root@IP_VPS
```

---

## Настройки шлюза

Шлюз читает `bridge_config.json` рядом с `ym_bridge.py` (на VPS — `/opt/ts3audiobot/bridge_config.json`, его создаёт установщик). Все поля необязательны; переменные окружения важнее файла.

| Поле `bridge_config.json` | Переменная окружения | По умолчанию | Значение |
|---|---|---|---|
| `host` | `TS3_SERVER_HOST` | из `bot.toml` или `127.0.0.1` | Адрес сервера TeamSpeak |
| `voice_port` | `TS3_VOICE_PORT` | `9987` | Голосовой порт (для временных ботов) |
| `query_port` | `TS3_QUERY_PORT` | `10011` | Порт ServerQuery |
| `query_protocol` | `TS3_QUERY_PROTOCOL` | `auto` | `raw`, `ssh` или `auto` (SSH для порта 10022) |
| `query_user` | `TS3_QUERY_USER` | `serveradmin` | Логин ServerQuery |
| `query_password` | `TS3_QUERY_PASSWORD` | из `server/credentials.txt` | Пароль ServerQuery |
| `server_id` | `TS3_SERVER_ID` | `1` | Номер виртуального сервера |
| `max_temp_bots` | — | `3` | Сколько временных ботов можно позвать одновременно |
| `yandex_proxy` | `YANDEX_MUSIC_PROXY` | — | Прокси для Яндекс.Музыки |
| `local_server` | — | `false` | Windows: запускать локальный сервер TeamSpeak вместе с ботом |
| `stream_port` | `TS3_STREAM_PORT` | `58925` | Локальный порт потоков шлюза |
| `audiobot_api_port` | `TS3AB_API_PORT` | `58913` | Порт Web API TS3AudioBot |

---

## Безопасность

- Пароли, токены и ключи не хранятся в репозитории: `server/credentials.txt`, `bot/yandex_token.txt`, `bridge_config.json` и `bot/bots/default/bot.toml` (в него TS3AudioBot записывает ключ идентичности бота) указаны в `.gitignore`. В репозитории только шаблоны `*.example.*`.
- Web API TS3AudioBot доступен только локально. Не открывайте его в сеть с правилом `isapi` в `rights.toml`: оно даёт права администратора любому анонимному запросу.
- Чтобы пользователи не могли перетащить или кикнуть основного бота, выдайте ему группу с повышенными `i_client_needed_move_power`, `i_client_needed_kick_from_channel_power` и `i_client_needed_kick_from_server_power`.
- На VPS `bridge_config.json` и `yandex_token.txt` доступны только пользователю службы (`chmod 600`).

---

## Разработка

```bash
python -m unittest discover -s tests   # шлюз против имитаций TeamSpeak, TS3AudioBot и Яндекс.Музыки
node scripts/render_assets.js          # перерисовать картинки README из docs/mockup (Playwright)
```

Живые тесты (`.github/workflows/e2e.yml`, `tests/e2e_live.py`) на каждый push ставят бота настоящими установщиками на чистые Ubuntu и Windows рядом с настоящими серверами TeamSpeak 3 и TeamSpeak 6 и проверяют его командами из чата: каналы, личные сообщения, воспроизведение радио, временных ботов и чистую остановку.

| Путь | Что там |
|---|---|
| `install.bat`, `start.bat`, `vibespeak.bat` | Установка, запуск в окне и управление на Windows |
| `windows/` | Установщик и запуск для Windows (PowerShell) |
| `debian-vps/` | Установщик для Linux, служба `systemd`, конфигурация |
| `bot/ym_bridge.py` | Шлюз: команды, Яндекс.Музыка, радио, очередь, временные боты, диагностика |
| `bot/*.toml`, `bot/NLog.config` | Конфигурация TS3AudioBot |
| `tests/` | Модульные, сквозные и живые тесты |
| `docs/mockup/`, `assets/` | Исходники и готовые картинки README |

TS3AudioBot, ffmpeg, Python и сервер TeamSpeak в репозитории не хранятся: установщики скачивают их с официальных сайтов.

---

## Лицензия

Проект распространяется под лицензией [GNU GPL v3.0](LICENSE).

Проект не связан с TeamSpeak Systems и Яндексом и не одобрен ими; названия TeamSpeak и Яндекс.Музыка принадлежат их правообладателям. TS3AudioBot — отдельный проект с собственной лицензией.
