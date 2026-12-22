<div align="center">

<img src="assets/banner.png" alt="VibeSpeak — music bot for TeamSpeak 6 and TeamSpeak 3" width="920"/>

# VibeSpeak — music bot for TeamSpeak 6 and 3

**Yandex Music, a queue, temporary bots in channels and internet radio on your own TeamSpeak server**  
Linux (VPS) and Windows · One-command install · Tested against real TeamSpeak 6 and 3 servers

[![Русский](https://img.shields.io/badge/Язык-Русский-2b3242?style=flat-square)](README.md)
[![English](https://img.shields.io/badge/Language-English-f5a524?style=flat-square)](README.en.md)
![TeamSpeak 6 | 3](https://img.shields.io/badge/TeamSpeak-6%20%7C%203-1f6feb?style=flat-square)
![Linux | Windows](https://img.shields.io/badge/Linux%20%7C%20Windows-x64%20%C2%B7%20ARM-3fcf8e?style=flat-square)
[![tests](https://img.shields.io/github/actions/workflow/status/Roskud/teamspeak6-music-bot/tests.yml?branch=main&label=tests&style=flat-square)](https://github.com/Roskud/teamspeak6-music-bot/actions/workflows/tests.yml)
[![live e2e](https://img.shields.io/github/actions/workflow/status/Roskud/teamspeak6-music-bot/e2e.yml?branch=main&label=live%20e2e&style=flat-square)](https://github.com/Roskud/teamspeak6-music-bot/actions/workflows/e2e.yml)
[![License: GPL-3.0](https://img.shields.io/badge/License-GPL--3.0-4f545c?style=flat-square)](LICENSE)

</div>

> [!NOTE]
> The bot talks to users in Russian (chat answers and installer prompts); this page is a translation of the main [README](README.md).

---

## Quick install

**Linux (Debian or Ubuntu VPS)**, as `root`:

```bash
bash -c "$(curl -fsSL https://raw.githubusercontent.com/Roskud/teamspeak6-music-bot/main/debian-vps/install.sh)"
```

**Windows 10 / 11 / Server 2016+**: [download the archive](https://github.com/Roskud/teamspeak6-music-bot/archive/refs/heads/main.zip), unpack it (for example to `C:\VibeSpeak`) and run `install.bat`.

The installer asks for the TeamSpeak server address, the `serveradmin` password and a Yandex Music token and checks each of them right away, asking again on a mistake. It picks the TS3AudioBot build for the server version (nightly for TeamSpeak 6), enables autostart, starts the bot and makes sure it joined the server. TS3AudioBot, ffmpeg and Python are downloaded from their official sites. Then type `!play Король и Шут Лесник` in a channel.

<img src="assets/install-linux.png" alt="Installing on a VPS next to a TeamSpeak 6 server" width="920"/>

> [!TIP]
> **Unattended install** (Ansible, cloud-init, your own scripts):
> ```bash
> sudo VIBESPEAK_NONINTERACTIVE=1 VIBESPEAK_QUERY_PASSWORD='password' VIBESPEAK_TOKEN='y0_...' bash install.sh
> ```
> On Windows: `powershell -ExecutionPolicy Bypass -File windows\install.ps1 -NonInteractive -QueryPassword "password" -Token "y0_..."`.

---

## What it looks like

Commands work in channel chat, server chat and private messages to the bot; the answer goes back where the command came from.

<img src="assets/chat.png" alt="Bot commands and answers in a TeamSpeak channel" width="920"/>

> [!NOTE]
> The images are mockups rendered from HTML in `docs/mockup`, not screenshots of the TeamSpeak client. The bot answers and the installer output in them are real.

---

## Features

- **Yandex Music**: search by title and artist, links to tracks, albums, artists (top 10 tracks) and playlists (up to 500 tracks, shuffled). Full tracks (MP3 up to 320 kbps) with a token, 30-second previews without one. The bot avatar shows the current cover and its nickname shows the current track. Tracks are downloaded to a bounded local cache before playback so CDN network jitter does not interrupt the audio.
- **Queue**: `!play` while music is playing adds to the queue; albums and playlists are queued whole. `!queue`, `!skip`, `!remove`, `!shuffle`, `!clear`, `!loop`.
- **Temporary bots**: `!bot add` brings `VibeSpeak #2`, `#3`... into your channel (three at a time by default), each with its own queue and volume. `!play`, `!radio` and `!lofi` in a channel without a bot create one. A temporary bot leaves 20 seconds after its channel empties; kicked or moved to the default channel it is removed, dragged to another channel it keeps playing there.
- **Internet radio**: 11 stations, `!lofi` for Lo-Fi Hip Hop 24/7.
- **Clean chat**: one message per action, no permission errors or BBCode; other bots' commands are ignored. Both `!` and `/` prefixes work.
- **TeamSpeak 6 and 3**: raw ServerQuery (`10011`) and SSH ServerQuery (`10022`, the only one TeamSpeak 6 has); the installer finds the port of a local server.
- **Self-checks**: the password, token and Yandex Music availability are checked when entered, `vibespeak check` checks them any time.

---

## Commands

| Command | Aliases | What it does |
|---|---|---|
| `!play <title>` | `!p` | Play a song (or queue it if music is playing) |
| `!play <link>` | `!p <link>` | Yandex Music track, album, artist or playlist |
| `!queue` | `!q` | Queue, track time, loop state |
| `!skip` | `!next` | Next track |
| `!remove <number>` | `!del` | Remove a track from the queue |
| `!shuffle` | `!mix` | Shuffle the queue |
| `!clear` | | Clear the queue (the current track finishes) |
| `!loop` | `!repeat` | Loop the current track |
| `!pause` | `!resume` | Pause / resume |
| `!stop` | `!s` | Stop and clear the queue |
| `!volume <0..100>` | `!vol` | Volume (without a number: current volume) |
| `!song` | `!np` | Now playing |
| `!radio [number]` | `!r` | List the stations or play one |
| `!lofi` | | Lo-Fi Hip Hop 24/7 |
| `!bot add` / `remove` / `list` | `!bots` | Temporary bots in your channel |
| `!help` | `!commands` | Help |

---

## Full tracks: Yandex Music token

1. Open the [Yandex authorization page](https://oauth.yandex.ru/authorize?response_type=token&client_id=23cabbbdc6cd418abb4b39c32c41195d) and sign in.
2. The browser goes to `https://music.yandex.ru/#access_token=y0_AgAAAA...&token_type=bearer&...`.
3. Copy the token (starts with `y0_`) or the whole address: the bridge extracts the token.
4. Paste it when the installer asks; later: `vibespeak token`.

> [!IMPORTANT]
> **Region.** Yandex Music is not available everywhere. From a server outside its region Yandex answers **451** (for example from US servers). The installer detects it and offers a proxy in a supported country: `socks5://user:password@host:1080` or `http://host:3128` (`yandex_proxy` in `bridge_config.json`). Radio works in any country.

---

## TeamSpeak 6

- TeamSpeak 6 only has SSH ServerQuery, and it is off by default: start the server with `--query-ssh-enable` or `TSSERVER_QUERY_SSH_ENABLED=1` (Docker: `environment`). The port is `10022`.
- The server prints the `serveradmin` password on first start; set your own with `--query-admin-password` (`TSSERVER_QUERY_ADMIN_PASSWORD`).
- TS3AudioBot 0.12.0 cannot join TeamSpeak 6 ("Invalid license block type 8"), so the installers install the nightly build of its develop branch for TeamSpeak 6 servers. Force a build with `VIBESPEAK_AUDIOBOT=stable|nightly` or `-AudioBot stable|nightly`.
- The live tests run the same checks on TeamSpeak 6.0.0-beta14 as on TeamSpeak 3: channel and private commands, radio, temporary bots.

---

## How it works

<img src="assets/architecture.png" alt="TeamSpeak server, VibeSpeak bridge, TS3AudioBot, Yandex Music and radio" width="920"/>

- The **bridge** `bot/ym_bridge.py` connects to the TeamSpeak server over ServerQuery, takes commands from the chat, finds the music and drives TS3AudioBot through its Web API.
- **TS3AudioBot** runs the voice clients: the main bot and the temporary bots. They play the bridge's local audio stream.
- The Web API (`58913`) and the stream (`58925`) listen on `127.0.0.1` only.

---

## Managing the bot

`vibespeak` on Linux, `vibespeak.bat` in the bot folder on Windows: `status`, `logs`, `check`, `start`, `stop`, `restart`, `config` (server connection, checked), `token` (Yandex Music token, checked), `admin-key` (one-time Server Admin privilege key), `update` (keeps the settings), `uninstall`.

| Symptom | Cause and fix |
|---|---|
| `вход отклонён` (login rejected) | Wrong `serveradmin` password: `vibespeak config` |
| `нет соединения` (no connection) to another host | Add the bot's IP to `query_ip_allowlist.txt` of the TeamSpeak server, open the ServerQuery port |
| No connection to TeamSpeak 6 | SSH ServerQuery is off: start the server with `--query-ssh-enable` |
| Bot does not join TeamSpeak 6 | Needs the nightly build: `VIBESPEAK_AUDIOBOT=nightly vibespeak update` |
| `ошибка 451` (error 451) | Yandex Music is not available in the server's country: set `yandex_proxy` |
| 30-second tracks | No token or it expired: `vibespeak token` |

All settings of `bridge_config.json` and the security notes are listed in the [Russian README](README.md#настройки-шлюза).

---

## Development

```bash
python -m unittest discover -s tests   # the bridge against fake TeamSpeak, TS3AudioBot and Yandex Music
node scripts/render_assets.js          # redraw the README images from docs/mockup (Playwright)
```

The live tests (`.github/workflows/e2e.yml`, `tests/e2e_live.py`) install the bot with the real installers on clean Ubuntu and Windows next to real TeamSpeak 3 and TeamSpeak 6 servers on every push and check it with chat commands.

---

## License

[GNU GPL v3.0](LICENSE).

This project is not affiliated with or endorsed by TeamSpeak Systems or Yandex; TeamSpeak and Yandex Music are trademarks of their owners. TS3AudioBot is a separate project with its own license.
