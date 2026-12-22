#!/usr/bin/env python3
"""VibeSpeak bridge: Yandex Music, radio and multi-bot control for TS3AudioBot.

The bridge glues three pieces together:
  * TeamSpeak ServerQuery (raw TCP on 10011 or SSH on 10022): chat commands,
    client join/move/leave events and all chat replies;
  * TS3AudioBot Web API (http://127.0.0.1:58913): playback, temporary bots, avatars;
  * Yandex Music (the ``yandex-music`` library): search and direct audio links.

Threads:
  main            event connection "YandexBridge": chat of the default channel,
                  server chat, private messages, client events;
  ChanListener    one connection per other occupied channel (TeamSpeak delivers
                  channel chat only to clients sitting in that channel);
  log watcher     tails the TS3AudioBot log to catch private messages to the bot;
  command worker  runs chat commands one at a time, so slow Yandex requests never
                  block event processing;
  lifecycle       channel/bot synchronisation, auto-leave, end-of-track detection;
  stream server   http://127.0.0.1:58925/stream/<bot>/... serves cached Yandex
                  tracks from disk and redirects radio to the live audio URL.
"""
from __future__ import annotations

import argparse
import collections
import glob
import hashlib
import http.server
import json
import logging
import os
import queue
import random
import re
import shutil
import socket
import sys
import threading
import time
import traceback
import urllib.error
import urllib.parse
import urllib.request

logging.getLogger("yandex_music").setLevel(logging.CRITICAL)

try:
    import paramiko  # optional: only needed for SSH ServerQuery (TeamSpeak 6, port 10022)
except ImportError:
    paramiko = None

try:
    import yandex_music
except ImportError:
    yandex_music = None

__version__ = "2.4.0"

# ---------------------------------------------------------------------------
# Settings
# ---------------------------------------------------------------------------
BASE_DIR = os.path.dirname(os.path.abspath(__file__))
PARENT_DIR = os.path.dirname(BASE_DIR)
VPS_DIR = "/opt/ts3audiobot"

STREAM_HOST = "127.0.0.1"
STREAM_PORT = 58925
AUDIOBOT_API_PORT = 58913
RAW_QUERY_PORT = 10011
SSH_QUERY_PORT = 10022
DEFAULT_VOICE_PORT = 9987

MAIN_BOT_NAME = "🎵 VibeSpeak"
TEMP_BOT_NAME = "🎵 VibeSpeak #{}"
BOT_NICK_MARKERS = ("VibeSpeak", "MusicBot")
BRIDGE_NICK_MARKERS = ("YandexBridge", "YB_")

MAX_TEMP_BOTS = 3            # temporary bots at the same time
AUTO_LEAVE_SECONDS = 20.0    # a temporary bot leaves an empty channel after this delay
SYNC_INTERVAL = 5.0          # periodic full resync (client events trigger extra ones)
START_GRACE = 3.5            # time TS3AudioBot gets to start a stream before it is checked
MAX_FAILED_STARTS = 3        # tracks in a row that stop at once -> playback is stopped
MAX_UNRESOLVED = 5           # unplayable queue items skipped in a row before giving up
DIRECT_LINK_TTL = 60.0       # Yandex direct links expire: older ones are resolved again
AUDIO_CACHE_DIR = os.path.join(VPS_DIR, "cache")
AUDIO_CACHE_MAX_BYTES = 256 * 1024 * 1024
AUDIO_CACHE_MAX_AGE = 7 * 86400
AUDIO_DOWNLOAD_TIMEOUT = 12.0
AUDIO_DOWNLOAD_ATTEMPTS = 2
AUDIO_MAX_FILE_BYTES = 40 * 1024 * 1024
MAX_PLAYLIST_TRACKS = 500
ARTIST_TOP_TRACKS = 10
TS_MAX_MESSAGE_BYTES = 1024  # TeamSpeak limit for one text message (escaped UTF-8 bytes)
TS_MAX_NICKNAME_CHARS = 30   # keep the music prefix and shorten long track titles
CHAT_DEDUP_WINDOW = 5.0      # chat message vs. the same command in the TS3AudioBot log
REPEAT_WINDOW = 1.5          # the same command from the same user is ignored this long
BOT_CONNECT_TIMEOUT = 10.0   # how long a new temporary bot may take to join the server
LIMIT_SYNC_INTERVAL = 15.0   # how often channel slot limits "[N]" are checked
LISTENER_NICK_PREFIX = "YB_Chan"
# A listener joining a channel makes clients there play a "someone joined" sound. So it stays in a
# channel that became empty for a while (people hopping between channels do not trigger new joins),
# and it never goes where music makes no sense (bridge_config.json "listen_exclude": [cid, ...]).
LISTENER_LINGER = 900.0      # keep a listener this long in an empty channel
MAX_IDLE_LISTENERS = 6       # at most this many listeners in empty channels

REASON_MOVED = 1             # notifyclientmoved: moved by another client
REASON_CHANNEL_KICK = 4      # notifyclientmoved: kicked from the channel
ERR_ALREADY_IN_CHANNEL = 770

LOGO_PATHS = (
    os.path.join(BASE_DIR, "ym_logo.png"),
    os.path.join(BASE_DIR, "config", "ym_logo.png"),
    os.path.join(PARENT_DIR, "config", "ym_logo.png"),
)
TOKEN_PATHS = (
    os.path.join(BASE_DIR, "yandex_token.txt"),
    os.path.join(BASE_DIR, "config", "yandex_token.txt"),
    os.path.join(PARENT_DIR, "config", "yandex_token.txt"),
    os.path.join(VPS_DIR, "yandex_token.txt"),
)
CREDENTIALS_PATHS = (
    os.path.join(PARENT_DIR, "server", "credentials.txt"),
    os.path.join(BASE_DIR, "server", "credentials.txt"),
    os.path.join(BASE_DIR, "credentials.txt"),
)
CONFIG_PATHS = (
    os.path.join(BASE_DIR, "bridge_config.json"),
    os.path.join(PARENT_DIR, "bridge_config.json"),
    os.path.join(BASE_DIR, "config", "bridge_config.json"),
    os.path.join(PARENT_DIR, "config", "bridge_config.json"),
    os.path.join(VPS_DIR, "bridge_config.json"),
)
BOT_TOML_PATHS = (
    os.path.join(BASE_DIR, "bots", "default", "bot.toml"),
    os.path.join(BASE_DIR, "config", "bots", "default", "bot.toml"),
    os.path.join(BASE_DIR, "ts3audiobot.toml"),
    os.path.join(VPS_DIR, "bots", "default", "bot.toml"),
    os.path.join(VPS_DIR, "ts3audiobot.toml"),
)
LOG_DIRS = (
    os.path.join(BASE_DIR, "logs"),
    os.path.join(PARENT_DIR, "logs"),
    os.path.join(VPS_DIR, "logs"),
)


def _to_int(value, default=None):
    try:
        return int(value)
    except (TypeError, ValueError):
        return default


def _to_float(value, default=0.0):
    try:
        return float(value)
    except (TypeError, ValueError):
        return default


def _fmt_time(seconds):
    seconds = max(0, int(seconds))
    return f"{seconds // 60:02d}:{seconds % 60:02d}"


def _is_bot_nick(nick):
    return any(marker in nick for marker in BOT_NICK_MARKERS)


def _is_bridge_nick(nick):
    return any(marker in nick for marker in BRIDGE_NICK_MARKERS)


# ---------------------------------------------------------------------------
# ServerQuery text protocol
# ---------------------------------------------------------------------------
_ESCAPE_TABLE = str.maketrans({
    "\\": "\\\\", "/": "\\/", " ": "\\s", "|": "\\p",
    "\a": "\\a", "\b": "\\b", "\f": "\\f", "\n": "\\n", "\t": "\\t", "\v": "\\v",
    "\r": "",
})
_UNESCAPE_MAP = {
    "\\": "\\", "/": "/", "s": " ", "p": "|",
    "a": "\a", "b": "\b", "f": "\f", "n": "\n", "r": "\r", "t": "\t", "v": "\v",
}
_UNESCAPE_RE = re.compile(r"\\(.)", re.S)


def ts3_escape(text: str) -> str:
    return text.translate(_ESCAPE_TABLE)


def ts3_unescape(text: str) -> str:
    # One pass: sequential str.replace() calls would turn "\\s" into "\ " instead of "\s".
    return _UNESCAPE_RE.sub(lambda m: _UNESCAPE_MAP.get(m.group(1), m.group(0)), text)


def parse_query_params(text: str) -> dict:
    """'key=value key2=value2' -> dict with unescaped values ('' for keys without '=')."""
    params = {}
    for token in text.split(" "):
        if token:
            key, _, value = token.partition("=")
            params[key] = ts3_unescape(value)
    return params


def parse_query_list(text: str) -> list:
    """'|'-separated list (clientlist, notifyclientmoved with several clients...)."""
    return [parse_query_params(entry) for entry in text.strip().split("|") if entry.strip()]


def ts3_text_length(text: str) -> int:
    """Size of a text message the way TeamSpeak counts it: escaped UTF-8 bytes."""
    return len(ts3_escape(text).encode("utf-8"))


def _split_hard(text: str, max_bytes: int) -> list:
    pieces, current, size = [], [], 0
    for ch in text:
        width = ts3_text_length(ch)
        if current and size + width > max_bytes:
            pieces.append("".join(current))
            current, size = [], 0
        current.append(ch)
        size += width
    if current:
        pieces.append("".join(current))
    return pieces


def split_ts3_message(text: str, max_bytes: int = TS_MAX_MESSAGE_BYTES) -> list:
    """Split text into TeamSpeak-sized messages, on paragraph, then line boundaries."""
    if ts3_text_length(text) <= max_bytes:
        return [text]
    chunks = []
    current = ""

    def add(piece, sep):
        nonlocal current
        candidate = current + sep + piece if current else piece
        if ts3_text_length(candidate) <= max_bytes:
            current = candidate
            return True
        return False

    def flush():
        nonlocal current
        if current:
            chunks.append(current)
            current = ""

    for paragraph in text.split("\n\n"):
        if add(paragraph, "\n\n"):
            continue
        flush()
        if add(paragraph, "\n\n"):
            continue
        for line in paragraph.split("\n"):
            if add(line, "\n"):
                continue
            flush()
            if add(line, "\n"):
                continue
            pieces = _split_hard(line, max_bytes)
            chunks.extend(pieces[:-1])
            current = pieces[-1]
    flush()
    return [chunk for chunk in chunks if chunk.strip()]


def normalize_cmd_key(user: str, text: str) -> str:
    """Key that identifies "this user sent this command" across chat and log sources."""
    first_line = text.strip().split("\n", 1)[0]
    cleaned = re.sub(r"\s+", " ", first_line.lower()).strip()
    if cleaned[:1] in ("!", "/"):
        cleaned = "!" + cleaned[1:].lstrip()
    return f"{user.strip().lower()}:{cleaned}"


# ---------------------------------------------------------------------------
# ServerQuery connections
# ---------------------------------------------------------------------------
class QueryError(Exception):
    """ServerQuery connection or protocol error."""


class QueryAuthError(QueryError):
    """The server rejected the login (wrong user/password) or banned the address."""


class QueryTimeout(QueryError):
    """The server did not answer in time."""


class QueryResponse:
    __slots__ = ("error_id", "message", "lines")

    def __init__(self, error_id, message, lines):
        self.error_id = error_id
        self.message = message
        self.lines = lines

    @property
    def ok(self):
        return self.error_id == 0

    def entries(self):
        result = []
        for line in self.lines:
            result.extend(parse_query_list(line))
        return result

    def first(self):
        entries = self.entries()
        return entries[0] if entries else {}

    def value(self, key, default=None):
        """Value of key in the first entry that has it."""
        return next((e[key] for e in self.entries() if key in e), default)


SSH_TERMINAL_WIDTH = 8192
_ANSI_RE = re.compile(r"\x1b\[[0-9;?]*[ -/]*[@-~]")
# "serveradmin@9987(1):online> ": TeamSpeak 6 prompt, also glued to the start of notifications
_SSH_PROMPT_RE = re.compile(r"^(?:[^\s=|>]+> ?)+")


def clean_ssh_line(line, sent=()):
    """Line of an SSH ServerQuery shell -> server output without prompt and echo ("" if nothing is left).
    sent: commands recently sent on this connection (their echo is dropped)."""
    echo = "\x1b" in line
    if echo:  # the line editor redraws our input: only text after the last control sequence can be output
        last = None
        for last in _ANSI_RE.finditer(line):
            pass
        line = line[last.end():] if last is not None else line.replace("\x1b", "")
    stripped = _SSH_PROMPT_RE.sub("", line)
    if stripped != line:
        echo = True
        line = stripped
    if echo and line and any(command.startswith(line) for command in sent):
        return ""  # (part of) the echo of a command we sent
    return line


class SSHSocket:
    """Socket-like wrapper around a paramiko shell channel (SSH ServerQuery)."""

    def __init__(self, host, port, user, password, timeout=6.0, pty=False):
        if paramiko is None:
            raise QueryError("SSH ServerQuery needs paramiko: pip install paramiko")
        self.client = paramiko.SSHClient()
        self.client.set_missing_host_key_policy(paramiko.AutoAddPolicy())
        try:
            self.client.connect(host, port=port, username=user, password=password, timeout=timeout,
                                banner_timeout=timeout, auth_timeout=timeout,
                                look_for_keys=False, allow_agent=False)
        except paramiko.AuthenticationException as exc:
            self.client.close()
            raise QueryAuthError(f"SSH login rejected: {exc}") from exc
        except paramiko.SSHException as exc:
            self.client.close()
            raise QueryError(f"SSH error: {exc}") from exc
        try:
            if pty:
                # With a pseudo-terminal TeamSpeak 6 runs a line editor: a prompt and the echo of every
                # command with terminal control sequences (QueryConnection removes them). A very wide
                # terminal keeps the echo of long commands on one line.
                self.channel = self.client.invoke_shell(width=SSH_TERMINAL_WIDTH, height=24)
            else:  # plain ServerQuery protocol, as on the raw port
                self.channel = self.client.get_transport().open_session()
                self.channel.invoke_shell()
        except Exception as exc:
            self.client.close()
            raise QueryError(f"SSH shell: {exc}") from exc
        self.channel.settimeout(timeout)

    def sendall(self, data):
        self.channel.sendall(data)

    def recv(self, size):
        return self.channel.recv(size)

    def settimeout(self, value):
        self.channel.settimeout(value)

    def close(self):
        for closer in (self.channel.close, self.client.close):
            try:
                closer()
            except Exception:
                pass


def resolve_query_protocol(protocol, port):
    protocol = (protocol or "auto").lower()
    if protocol == "auto":
        return "ssh" if port == SSH_QUERY_PORT else "raw"
    return protocol


class QueryConnection:
    """One ServerQuery session. request() is for connections without a reader thread;
    connections with a reader thread only use send() after open()."""

    def __init__(self, host, port, user, password, protocol="auto", server_id=1, timeout=6.0):
        self.host = host
        self.port = port
        self.user = user
        self.password = password
        self.protocol = resolve_query_protocol(protocol, port)
        self.server_id = server_id
        self.timeout = timeout
        self.sock = None
        self.clid = None
        self.cid = None  # channel this query client sits in
        self._buf = b""
        self._send_lock = threading.Lock()
        self._sent = collections.deque(maxlen=16)  # SSH: recent commands, to recognise their echo

    _ssh_needs_pty = {}  # (host, port) -> True when a server refused the shell without a pseudo-terminal

    def _connect(self):
        self._buf = b""
        if self.protocol != "ssh":
            self.sock = socket.create_connection((self.host, self.port), timeout=self.timeout)
            self._read_greeting()
            return
        key = (self.host, self.port)
        for pty in ((True,) if QueryConnection._ssh_needs_pty.get(key) else (False, True)):
            self._buf = b""
            try:
                self.sock = SSHSocket(self.host, self.port, self.user, self.password, timeout=self.timeout, pty=pty)
            except QueryError as exc:
                if pty or not str(exc).startswith("SSH shell"):
                    raise
                continue
            try:
                self._read_greeting()
                QueryConnection._ssh_needs_pty[key] = pty
                return
            except (QueryAuthError, QueryTimeout):
                raise
            except (QueryError, socket.timeout, OSError):
                self.close()
                if pty:
                    raise
                print(f"[TS3] SSH {self.host}:{self.port}: no greeting without a terminal, retrying with one")
        raise QueryError("SSH shell closed by the server")

    def open(self, nickname):
        """Connect, log in, select the virtual server, set the nickname, read own ids."""
        self.close()
        try:
            self._connect()
            if self.protocol != "ssh" and self.password:
                reply = self.request(f"login {ts3_escape(self.user)} {ts3_escape(self.password)}")
                if not reply.ok:
                    raise QueryAuthError(f"{reply.message} (error id={reply.error_id})")
            reply = self.request(f"use sid={self.server_id}")
            if not reply.ok:
                raise QueryError(f"use sid={self.server_id}: {reply.message} (error id={reply.error_id})")
            reply = self.request(f"clientupdate client_nickname={ts3_escape(nickname)}")
            if not reply.ok:
                print(f"[TS3] Cannot set nickname '{nickname}': {reply.message}")
            me = next((e for e in self.request("whoami").entries() if "client_id" in e), {})
            self.clid = _to_int(me.get("client_id"))
            self.cid = _to_int(me.get("client_channel_id"))
            if not self.clid:
                raise QueryError("whoami returned no client_id")
        except Exception:
            self.close()
            raise
        return self

    def _read_greeting(self):
        first = self.read_line()
        if first is None:
            raise QueryError("connection closed by the server")
        if first.startswith("error "):
            params = parse_query_params(first.partition(" ")[2])
            raise QueryAuthError(f"{params.get('msg', first)} (error id={params.get('id')})")
        if first in ("TS3", "TS6"):
            try:  # the welcome line follows the banner
                self.sock.settimeout(2.0)
                self.read_line()
            except socket.timeout:
                pass
            finally:
                self.sock.settimeout(self.timeout)

    def read_line(self):
        """Next line without '\\r' (None on EOF). Raises socket.timeout."""
        while b"\n" not in self._buf:
            chunk = self.sock.recv(65536)
            if not chunk:
                return None
            self._buf += chunk
        line, _, self._buf = self._buf.partition(b"\n")
        # Decode whole lines only: a recv() boundary may split a UTF-8 character.
        text = line.decode("utf-8", errors="replace").strip()
        if self.protocol == "ssh":
            text = clean_ssh_line(text, tuple(self._sent)).strip()
        return text

    def send(self, command):
        command = command.rstrip("\n")
        data = (command + "\n").encode("utf-8")
        with self._send_lock:
            if self.sock is None:
                raise QueryError("not connected")
            if self.protocol == "ssh":
                self._sent.append(command)
            self.sock.sendall(data)

    def request(self, command):
        self.send(command)
        lines = []
        deadline = time.monotonic() + self.timeout
        try:
            while True:
                remaining = deadline - time.monotonic()
                if remaining <= 0:
                    raise socket.timeout()
                self.sock.settimeout(remaining)
                line = self.read_line()
                if line is None:
                    raise QueryError("connection closed by the server")
                if line.startswith("error "):
                    params = parse_query_params(line.partition(" ")[2])
                    return QueryResponse(_to_int(params.get("id"), -1), params.get("msg", ""), lines)
                if line and not line.startswith("notify") and not line.startswith("Welcome to the TeamSpeak"):
                    lines.append(line)
        except socket.timeout:
            raise QueryTimeout(f"no answer to '{command.split(' ', 1)[0]}'") from None
        finally:
            if self.sock is not None:
                self.sock.settimeout(self.timeout)

    def settimeout(self, value):
        if self.sock is not None:
            self.sock.settimeout(value)

    def close(self):
        sock, self.sock = self.sock, None
        if sock is None:
            return
        try:  # log out politely: the server drops the query client at once instead of after a timeout
            sock.settimeout(1.0)
            with self._send_lock:
                sock.sendall(b"quit\n")
        except Exception:
            pass
        try:
            if isinstance(sock, socket.socket):
                sock.shutdown(socket.SHUT_RDWR)  # wakes up a thread blocked in recv()
        except OSError:
            pass
        try:
            sock.close()
        except Exception:
            pass


class TS3QueryClient:
    """Thread-safe request/response connection ("YandexBridgeCmd") with auto-reconnect."""

    def __init__(self, host, port, user, password, protocol="auto", server_id=1, nickname="YandexBridgeCmd"):
        self.host = host
        self.port = port
        self.user = user
        self.password = password
        self.protocol = protocol
        self.server_id = server_id
        self.nickname = nickname
        self.lock = threading.RLock()
        self.conn = None
        self.clid = None
        self.cid = None          # channel the command connection currently sits in
        self.default_cid = None  # default channel of the virtual server
        self._last_error_log = 0.0
        self._shut_down = False

    def connect(self):
        with self.lock:
            self.close()
            if self._shut_down:
                raise QueryError("client is shut down")
            conn = QueryConnection(self.host, self.port, self.user, self.password,
                                   protocol=self.protocol, server_id=self.server_id)
            conn.open(self.nickname)
            self.conn = conn
            self.clid = conn.clid
            self.cid = conn.cid
            self.default_cid = conn.cid
            return conn

    def _log_error(self, text):
        now = time.time()
        if now - self._last_error_log > 30:
            self._last_error_log = now
            print(f"[TS3] Command connection: {text}")

    def execute(self, command, idempotent=True):
        """Run a command (str, or a callable building it from the current connection).
        Returns QueryResponse, or None when the server is unreachable."""
        with self.lock:
            for attempt in range(2):
                try:
                    if self.conn is None:
                        self.connect()
                    text = command() if callable(command) else command
                    return self.conn.request(text)
                except QueryAuthError as exc:
                    self.close()
                    self._log_error(f"login rejected: {exc}")
                    return None
                except QueryTimeout as exc:
                    self.close()
                    if not idempotent:  # it may have run already: do not send it twice
                        self._log_error(str(exc))
                        return None
                    if attempt:
                        self._log_error(str(exc))
                except Exception as exc:
                    self.close()
                    if not idempotent:  # the command may have run before the connection failed
                        self._log_error(str(exc))
                        return None
                    if attempt:
                        self._log_error(str(exc))
            return None

    def send_channel_text(self, cid, text):
        """Enter channel cid and post text there. Move and send are redone together after a
        reconnect: a new session starts in the default channel."""
        with self.lock:
            for attempt in range(2):
                try:
                    if self.conn is None:
                        self.connect()
                    reply = self.conn.request(f"clientmove clid={self.clid} cid={cid}")
                    if not (reply.ok or reply.error_id == ERR_ALREADY_IN_CHANNEL):
                        self._log_error(f"cannot enter channel #{cid}: {reply.message}")
                        return False
                    self.cid = cid
                    reply = self.conn.request(f"sendtextmessage targetmode=2 msg={ts3_escape(text)}")
                    if not reply.ok:
                        self._log_error(f"message to channel #{cid} rejected: {reply.message}")
                    return reply.ok
                except QueryTimeout as exc:  # the message may be out already: do not repeat it
                    self.close()
                    self._log_error(str(exc))
                    return False
                except QueryAuthError as exc:
                    self.close()
                    self._log_error(f"login rejected: {exc}")
                    return False
                except Exception as exc:
                    self.close()
                    if attempt:
                        self._log_error(str(exc))
            return False

    def close(self):
        with self.lock:
            if self.conn is not None:
                self.conn.close()
            self.conn = None

    def shutdown(self):
        """Close for good: later calls fail instead of reconnecting."""
        with self.lock:
            self._shut_down = True
            self.close()


class ChanListener:
    """Extra connection that sits in one channel and receives its chat."""

    def __init__(self, host, port, user, password, cid, on_message, on_disconnect,
                 protocol="auto", server_id=1):
        self.cid = cid
        self.on_message = on_message
        self.on_disconnect = on_disconnect
        self.conn = QueryConnection(host, port, user, password, protocol=protocol, server_id=server_id)
        self.running = False
        self._closing = False

    @property
    def clid(self):
        return self.conn.clid

    def start(self):
        try:
            self.conn.open(f"YB_Chan{self.cid}_{random.randint(1000, 9999)}")
            reply = self.conn.request(f"clientmove clid={self.conn.clid} cid={self.cid}")
            if not reply.ok and reply.error_id != ERR_ALREADY_IN_CHANNEL:
                raise QueryError(f"clientmove: {reply.message}")
            reply = self.conn.request(f"servernotifyregister event=textchannel id={self.cid}")
            if not reply.ok:
                raise QueryError(f"servernotifyregister: {reply.message}")
        except Exception as exc:
            print(f"[LISTENER] Cannot listen to channel #{self.cid}: {exc}")
            self.conn.close()
            return False
        self.conn.cid = self.cid
        self.conn.settimeout(1.0)
        self.running = True
        threading.Thread(target=self._loop, daemon=True, name=f"listener-{self.cid}").start()
        return True

    def _loop(self):
        last_ping = time.time()
        try:
            while self.running:
                try:
                    line = self.conn.read_line()
                except socket.timeout:
                    if time.time() - last_ping > 45:
                        self.conn.send("whoami")  # keep-alive
                        last_ping = time.time()
                    continue
                if line is None:
                    break
                name, _, rest = line.partition(" ")
                if name == "notifytextmessage":
                    try:
                        self.on_message(parse_query_params(rest), self.cid)
                    except Exception:
                        traceback.print_exc()
        except Exception:
            pass
        finally:
            self.running = False
            self.conn.close()
            if not self._closing:
                try:
                    self.on_disconnect(self)
                except Exception:
                    pass

    def send_text(self, text):
        try:
            self.conn.send(f"sendtextmessage targetmode=2 msg={ts3_escape(text)}")
            return True
        except Exception as exc:
            print(f"[LISTENER] Cannot send to channel #{self.cid}: {exc}")
            return False

    def close(self):
        self._closing = True
        self.running = False
        self.conn.close()


# ---------------------------------------------------------------------------
# TS3AudioBot Web API
# ---------------------------------------------------------------------------
class AudioBotError(Exception):
    """TS3AudioBot answered with an error (for example: nothing is playing)."""


class AudioBotUnavailable(Exception):
    """TS3AudioBot Web API is not reachable."""


class AudioBotApi:
    """Minimal client; URLs are built like in the official web interface."""

    def __init__(self, base_url, timeout=3.0):
        self.base_url = base_url.rstrip("/")
        self.timeout = timeout
        # Never send local API calls through an HTTP(S)_PROXY from the environment.
        self._opener = urllib.request.build_opener(urllib.request.ProxyHandler({}))

    @staticmethod
    def build_path(*parts):
        path = ""
        for part in parts:
            if isinstance(part, (tuple, list)):
                path += "/(" + AudioBotApi.build_path(*part) + ")"
            else:
                path += "/" + urllib.parse.quote(str(part), safe="")
        return path

    def call(self, *parts, bot_id=None, timeout=None):
        if bot_id is not None:
            parts = ("bot", "use", bot_id, tuple(parts))
        url = self.base_url + self.build_path(*parts)
        try:
            with self._opener.open(url, timeout=timeout or self.timeout) as resp:
                body = resp.read()
        except urllib.error.HTTPError as exc:
            detail = ""
            try:
                detail = json.loads(exc.read().decode("utf-8")).get("ErrorMessage", "")
            except Exception:
                pass
            finally:
                exc.close()
            raise AudioBotError(detail or f"HTTP {exc.code}") from None
        except (urllib.error.URLError, OSError) as exc:
            raise AudioBotUnavailable(str(getattr(exc, "reason", exc))) from None
        if not body:
            return None
        try:
            return json.loads(body.decode("utf-8"))
        except ValueError:
            return None

    def try_call(self, *parts, bot_id=None, timeout=None):
        """call() that logs instead of raising; True on success."""
        try:
            self.call(*parts, bot_id=bot_id, timeout=timeout)
            return True
        except (AudioBotError, AudioBotUnavailable) as exc:
            print(f"[API] '{' '.join(str(p) for p in parts)}' on bot {bot_id} failed: {exc}")
            return False


# ---------------------------------------------------------------------------
# Local stream / avatar server
# ---------------------------------------------------------------------------
class TrackCache:
    """Download finite Yandex tracks once; ffmpeg then reads them over localhost.

    Direct CDN streaming makes every network gap audible. A complete local file also
    survives expiring CDN URLs and can be reused by loop mode or another bot.
    """
    def __init__(self, directory=AUDIO_CACHE_DIR):
        self.directory = directory
        self.lock = threading.Lock()
        self.last_cleanup = 0.0

    def _path(self, item, url):
        key = str(item.get("track_id") or hashlib.sha256(url.encode("utf-8")).hexdigest())
        digest = hashlib.sha256(key.encode("utf-8")).hexdigest()[:32]
        return os.path.join(self.directory, digest + ".mp3")

    def prepare(self, item, url):
        path = self._path(item, url)
        try:
            if os.path.getsize(path) >= 1024:
                os.utime(path, None)
                return path
        except OSError:
            pass
        try:
            os.makedirs(self.directory, mode=700, exist_ok=True)
        except OSError as exc:
            print(f"[CACHE] Cannot create {self.directory}: {exc}; using direct stream")
            return None
        part = f"{path}.{os.getpid()}.{threading.get_ident()}.part"
        try:
            for attempt in range(AUDIO_DOWNLOAD_ATTEMPTS):
                try:
                    request = urllib.request.Request(url, headers={"User-Agent": "VibeSpeak/2.4"})
                    with urllib.request.urlopen(request, timeout=AUDIO_DOWNLOAD_TIMEOUT) as response:
                        length = _to_int(response.headers.get("Content-Length"), 0)
                        if length > AUDIO_MAX_FILE_BYTES:
                            raise ValueError("audio file is too large")
                        with open(part, "wb") as output:
                            while True:
                                chunk = response.read(65536)
                                if not chunk:
                                    break
                                output.write(chunk)
                                if output.tell() > AUDIO_MAX_FILE_BYTES:
                                    raise ValueError("audio file is too large")
                    if os.path.getsize(part) < 1024:
                        raise ValueError("audio file is empty")
                    os.chmod(part, 0o640)
                    os.replace(part, path)
                    print(f"[CACHE] Ready: {item.get('title')} ({os.path.getsize(path) // 1024} KiB)")
                    self.cleanup()
                    return path
                except Exception as exc:
                    try:
                        os.unlink(part)
                    except OSError:
                        pass
                    if attempt + 1 >= AUDIO_DOWNLOAD_ATTEMPTS:
                        raise
                    time.sleep(0.4)
        except Exception as exc:
            print(f"[CACHE] Download failed for {item.get('title')}: {exc}; using direct stream")
            return None

    def cleanup(self):
        now = time.time()
        with self.lock:
            if now - self.last_cleanup < 600:
                return
            self.last_cleanup = now
            try:
                entries = []
                for name in os.listdir(self.directory):
                    path = os.path.join(self.directory, name)
                    if not name.endswith(".mp3") or not os.path.isfile(path):
                        continue
                    stat = os.stat(path)
                    if now - stat.st_mtime > AUDIO_CACHE_MAX_AGE:
                        os.unlink(path)
                    else:
                        entries.append((stat.st_mtime, stat.st_size, path))
                total = sum(size for _, size, _ in entries)
                for _, size, path in sorted(entries):
                    if total <= AUDIO_CACHE_MAX_BYTES:
                        break
                    os.unlink(path)
                    total -= size
            except OSError as exc:
                print(f"[CACHE] Cleanup failed: {exc}")


class StreamHandler(http.server.BaseHTTPRequestHandler):
    streams = {}  # bot_id -> original audio URL (radio redirect / cache fallback)
    cached_files = {}  # bot_id -> complete local MP3, served without the external network
    logo = None   # cached ym_logo.png
    server_version = "VibeSpeakBridge"

    def _respond(self, head_only):
        path = self.path.split("?", 1)[0]
        parts = path.strip("/").split("/")
        if parts[0] == "stream":
            bot_id = _to_int(parts[1]) if len(parts) > 1 else None
            cached = self.cached_files.get(bot_id)
            if cached and os.path.isfile(cached):
                try:
                    source = open(cached, "rb")
                except OSError:
                    source = None
                if source is not None:
                    with source:
                        self.send_response(200)
                        self.send_header("Content-Type", "audio/mpeg")
                        self.send_header("Content-Length", str(os.path.getsize(cached)))
                        self.send_header("Cache-Control", "no-cache")
                        self.end_headers()
                        if not head_only:
                            try:
                                shutil.copyfileobj(source, self.wfile, length=65536)
                            except (BrokenPipeError, ConnectionResetError):
                                pass
                    return
            url = self.streams.get(bot_id)
            if url:
                # Radio and a failed cache download still use the live source.
                self.send_response(302)
                self.send_header("Location", url)
                self.send_header("Content-Length", "0")
                self.end_headers()
            else:
                self.send_error(404)
            return
        if parts[0] == "ym_logo.png":
            if self.logo is None:
                self.send_error(404)
                return
            self.send_response(200)
            self.send_header("Content-Type", "image/png")
            self.send_header("Content-Length", str(len(self.logo)))
            self.send_header("Cache-Control", "public, max-age=86400")
            self.end_headers()
            if not head_only:
                self.wfile.write(self.logo)
            return
        body = b"VibeSpeak Multi-Bot Stream Bridge OK"
        self.send_response(200)
        self.send_header("Content-Type", "text/plain; charset=utf-8")
        self.send_header("Content-Length", str(len(body)))
        self.end_headers()
        if not head_only:
            self.wfile.write(body)

    def do_GET(self):
        self._respond(head_only=False)

    def do_HEAD(self):
        self._respond(head_only=True)

    def log_message(self, format, *args):
        pass  # no access log: keeps CPU and disk usage minimal


def load_logo():
    for path in LOGO_PATHS:
        try:
            with open(path, "rb") as fh:
                return fh.read()
        except OSError:
            continue
    return None


def start_stream_server(host, port):
    StreamHandler.logo = load_logo()
    server = http.server.ThreadingHTTPServer((host, port), StreamHandler)
    server.daemon_threads = True
    threading.Thread(target=server.serve_forever, daemon=True, name="stream-server").start()
    print(f"[STREAM] Local audio & avatar server active on http://{host}:{port}")
    return server


# ---------------------------------------------------------------------------
# Configuration
# ---------------------------------------------------------------------------
def _read_text(path):
    # utf-8-sig: files saved by Windows Notepad start with a BOM
    with open(path, "r", encoding="utf-8-sig") as fh:
        return fh.read()


_PASSWORD_PATTERNS = (
    # TeamSpeak console output on first start:  loginname= "serveradmin", password= "xxxx"
    re.compile(r'loginname\s*=\s*"[^"\r\n]*"\s*,\s*password\s*=\s*"([^"\r\n]+)"', re.I),
    re.compile(r"^[ \t]*(?:Пароль|Password)[ \t]*[:=][ \t]*(\S+)", re.I | re.M),
)


def parse_serveradmin_password(text):
    for pattern in _PASSWORD_PATTERNS:
        match = pattern.search(text)
        if match:
            return match.group(1).strip()
    return ""


def find_serveradmin_password():
    env_pw = os.environ.get("TS3_SERVERADMIN_PASSWORD") or os.environ.get("SERVERADMIN_PASSWORD")
    if env_pw:
        return env_pw.strip()
    for path in CREDENTIALS_PATHS:
        try:
            password = parse_serveradmin_password(_read_text(path))
        except OSError:
            continue
        if password:
            return password
    return ""


def parse_yandex_token(raw):
    clean = raw.strip()
    if not clean or clean.startswith("#"):
        return None
    match = re.search(r"access_token=([A-Za-z0-9_\-]+)", clean)
    if match:
        return match.group(1)
    clean = re.sub(r"^(?:token\s*[=:]\s*|OAuth\s+)", "", clean, flags=re.I).strip("'\" ")
    # the rest of the address after the token: "y0_...&token_type=bearer&expires_in=..."
    clean = re.split(r"[&#\s]", clean, maxsplit=1)[0]
    return clean or None


def read_yandex_token():
    env_token = os.environ.get("YANDEX_MUSIC_TOKEN") or os.environ.get("YMTOKEN")
    if env_token:
        token = parse_yandex_token(env_token)
        if token:
            return token
    for path in TOKEN_PATHS:
        try:
            lines = _read_text(path).splitlines()
        except OSError:
            continue
        for line in lines:
            token = parse_yandex_token(line)
            if token:
                return token
    return None


def yandex_error_text(exc, action="Ошибка Яндекс.Музыки"):
    """Short chat text for a Yandex Music API error (the raw ones contain whole JSON bodies)."""
    text = str(exc)
    if "451" in text or "Unavailable For Legal Reasons" in text:
        return ("Яндекс.Музыка недоступна из страны, где работает бот (ошибка 451). Нужен сервер "
                "в регионе Яндекс.Музыки или прокси (yandex_proxy в bridge_config.json).")
    if type(exc).__name__ == "UnauthorizedError" or "401" in text:
        return "Яндекс.Музыка отклонила токен: получите новый (vibespeak token)."
    if type(exc).__name__ in ("NetworkError", "TimedOutError") or "timed out" in text.lower():
        return "Яндекс.Музыка не отвечает, попробуйте позже."
    return f"{action}: {text[:150]}"


def make_yandex_client(token=None, proxy=None):
    """yandex_music.Client, optionally through an HTTP(S)/SOCKS5 proxy (yandex_proxy)."""
    request = None
    if proxy:
        from yandex_music.utils.request import Request
        request = Request(proxy_url=proxy)
    return yandex_music.Client(token, request=request).init()


def split_host_port(address):
    """'1.2.3.4:9988' -> ('1.2.3.4', 9988); '[::1]:9987' -> ('::1', 9987); 'host' -> ('host', None)."""
    address = (address or "").strip()
    if address.startswith("["):
        host, _, rest = address[1:].partition("]")
        return host, _to_int(rest.lstrip(":")) if rest.startswith(":") else None
    if address.count(":") == 1:
        host, _, port = address.partition(":")
        if port.isdigit():
            return host, int(port)
    return address, None


def join_host_port(host, port):
    if ":" in host:
        host = f"[{host}]"
    return f"{host}:{port}" if port else host


def _read_toml_address():
    pattern = re.compile(r"""^\s*address\s*=\s*["']([^"']+)["']""", re.M)
    for path in BOT_TOML_PATHS:
        try:
            match = pattern.search(_read_text(path))
        except OSError:
            continue
        if match and match.group(1).strip():
            return match.group(1).strip()
    return None


def load_config(quiet=False):
    file_cfg = {}
    for path in CONFIG_PATHS:
        if not os.path.exists(path):
            continue
        try:
            file_cfg = json.loads(_read_text(path))
            if not quiet:
                print(f"[CONFIG] Loaded configuration from {path}")
            break
        except (OSError, ValueError) as exc:
            print(f"[CONFIG] Error loading {path}: {exc}")

    env = os.environ.get
    toml_host, toml_port = split_host_port(_read_toml_address() or "")
    host, _ = split_host_port(env("TS3_SERVER_HOST") or file_cfg.get("host") or toml_host or "127.0.0.1")
    voice_port = _to_int(env("TS3_VOICE_PORT") or file_cfg.get("voice_port") or toml_port, DEFAULT_VOICE_PORT)
    voice_host = toml_host or host
    if file_cfg.get("host") or env("TS3_SERVER_HOST"):
        voice_host = host  # the address from the installer wins over a stale bot.toml
    api_port = _to_int(env("TS3AB_API_PORT") or file_cfg.get("audiobot_api_port"), AUDIOBOT_API_PORT)

    return {
        "host": host,
        "query_port": _to_int(env("TS3_QUERY_PORT") or file_cfg.get("query_port"), RAW_QUERY_PORT),
        "query_protocol": (env("TS3_QUERY_PROTOCOL") or file_cfg.get("query_protocol") or "auto").lower(),
        "server_id": _to_int(env("TS3_SERVER_ID") or file_cfg.get("server_id"), 1),
        "user": env("TS3_QUERY_USER") or file_cfg.get("query_user") or "serveradmin",
        "password": env("TS3_QUERY_PASSWORD") or file_cfg.get("query_password") or find_serveradmin_password(),
        "voice_address": join_host_port(voice_host, voice_port),
        "stream_port": _to_int(env("TS3_STREAM_PORT") or file_cfg.get("stream_port"), STREAM_PORT),
        "api_url": f"http://127.0.0.1:{api_port}/api",
        "max_temp_bots": _to_int(file_cfg.get("max_temp_bots"), MAX_TEMP_BOTS),
        "listen_exclude": [c for c in (_to_int(x) for x in file_cfg.get("listen_exclude") or []) if c],
        "yandex_proxy": env("YANDEX_MUSIC_PROXY") or file_cfg.get("yandex_proxy") or None,
        "log_dirs": list(LOG_DIRS),
    }


# ---------------------------------------------------------------------------
# Commands, radio, help texts
# ---------------------------------------------------------------------------
RADIO_STATIONS = {
    "1": ("Hunter FM Lo-Fi Hip Hop", "https://live.hunter.fm/lofi_high", "24/7 чилл/учеба"),
    "2": ("FluxFM Chillhop HQ", "https://streams.fluxfm.de/chillhop/mp3-320/audio/", "Берлин"),
    "3": ("Lo-Fi Girl 24/7", "https://play.streamafrica.net/lofi-hip-hop", "Beats to relax/study"),
    "4": ("Nightride Chillsynth", "https://stream.nightride.fm/chillsynth.mp3", "Синтвейв"),
    "5": ("Radio Record", "https://hls-01-radiorecord.hostingradio.ru/record/playlist.m3u8", "Танцевальная/EDM"),
    "6": ("DFM", "http://dfm.hostingradio.ru/dfm128.mp3", "Клубная"),
    "7": ("Europa Plus", "https://ep256.hostingradio.ru:8052/europaplus256.mp3", "Топ хиты"),
    "8": ("Energy NRJ", "https://ic7.101.ru:8000/region_energy_161", "Поп"),
    "9": ("Relax FM", "https://ic7.101.ru:8000/region_relax_161", "Лаунж/Chillout"),
    "10": ("Наше Радио", "https://nashe1.hostingradio.ru/nashe-256", "Русский рок"),
    "11": ("Маруся FM", "https://radio-holding.ru:9433/marusya_default", "Русские хиты"),
}
RADIO_COUNT = len(RADIO_STATIONS)

RADIO_HELP_TEXT = (
    "📻 ДОСТУПНЫЕ РАДИОСТАНЦИИ:\n"
    + "".join(f"• !radio {num} — {name} ({desc})\n" for num, (name, _url, desc) in RADIO_STATIONS.items())
    + "Для запуска напишите: !radio <номер> (например, !radio 1 или !lofi)"
)

COMMANDS_HELP_TEXT = (
    "🎵 КОМАНДЫ VIBESPEAK:\n\n"
    "▶ ВОСПРОИЗВЕДЕНИЕ (Яндекс.Музыка):\n"
    "• !play <название или артист> — воспроизвести трек (если уже играет — добавить в очередь)\n"
    "• !play <ссылка> — трек, альбом, исполнитель или плейлист (плейлисты играют в случайном порядке 🔀)\n\n"
    "📋 ОЧЕРЕДЬ И ЗАЦИКЛИВАНИЕ:\n"
    "• !queue (или !q) — показать текущую очередь и статус повтора\n"
    "• !shuffle (или !шаффл) — перемешать треки в очереди в случайном порядке\n"
    "• !loop (или !repeat) — включить / выключить зацикливание текущего трека\n"
    "• !skip (или !next) — пропустить текущий трек и включить следующий из очереди\n"
    "• !remove <номер> — удалить трек из очереди (например: !remove 2)\n"
    "• !clear — очистить очередь ожидания\n\n"
    "🤖 МУЛЬТИ-БОТЫ (ДЛЯ ДРУГИХ КАНАЛОВ):\n"
    "• !bot add — позвать временного бота в ваш текущий канал (если основной занят)\n"
    "• !bot remove — убрать временного бота из вашего канала\n"
    "• !bot list — список всех активных ботов и их каналов\n"
    "  (Временный бот сам выйдет, когда все покинут канал!)\n\n"
    "📻 РАДИОСТАНЦИИ (24/7 Lo-Fi и радио):\n"
    f"• !radio — список всех {RADIO_COUNT} доступных радиостанций\n"
    f"• !radio <1..{RADIO_COUNT}> (или !r <1..{RADIO_COUNT}>) — включить радиостанцию\n"
    "• !lofi — быстрый запуск круглосуточного Lo-Fi Hip Hop (#1)\n\n"
    "⚙️ УПРАВЛЕНИЕ ЗВУКОМ:\n"
    "• !pause — пауза / продолжить воспроизведение\n"
    "• !stop (или !s) — остановить воспроизведение и сбросить очередь\n"
    "• !vol <0..100> — изменить громкость (или !vol без чисел — текущая громкость)\n"
    "• !song (или !np) — информация о текущем треке\n"
    "• !commands (или !help) — открыть этот список команд\n\n"
    "В чате канала и сервера команды работают и со слэшем (/play, /queue, /skip, /bot add). "
    "В личных сообщениях боту используйте «!»."
)

BOT_HELP_TEXT = (
    "🤖 Управление ботами VibeSpeak:\n"
    "• !bot add — добавить временного бота в ваш канал\n"
    "• !bot remove — убрать временного бота из вашего канала\n"
    "• !bot list — показать всех активных ботов"
)

NO_BOT_TEXT = (
    "ℹ️ В вашем канале сейчас нет музыкального бота.\n"
    "Напишите: !bot add, чтобы позвать временного бота в ваш канал!"
)

COMMAND_ALIASES = {
    "help": ("help", "commands", "cmd", "команды", "помощь"),
    "bot": ("bot",),
    "bots": ("bots", "боты"),
    "radio": ("radio", "r", "радио"),
    "lofi": ("lofi", "lo-fi", "лофи"),
    "play": ("play", "p", "плей", "играй"),
    "queue": ("queue", "q", "очередь"),
    "loop": ("loop", "repeat", "повтор"),
    "skip": ("skip", "next", "скип", "дальше"),
    "remove": ("remove", "rem", "del", "delete", "удалить"),
    "clear": ("clear", "очистить"),
    "shuffle": ("shuffle", "шаффл", "перемешать", "рандом", "random", "mix", "микс"),
    "stop": ("stop", "s", "стоп"),
    "pause": ("pause", "пауза", "resume"),
    "volume": ("volume", "vol", "громкость"),
    "song": ("song", "np", "трек", "песня"),
}
ALIAS_TO_COMMAND = {alias: cmd for cmd, aliases in COMMAND_ALIASES.items() for alias in aliases}
SUMMON_COMMANDS = frozenset({"play", "radio", "lofi"})  # create a bot in the channel if needed
BOT_ADD_WORDS = frozenset({"add", "new", "+", "добавь", "создать"})
BOT_REMOVE_WORDS = frozenset({"remove", "kick", "del", "delete", "-", "убрать", "удалить"})
BOT_LIST_WORDS = frozenset({"list", "список", "боты"})

_TRACK_RE = re.compile(r"track/(\d+)")
_ALBUM_RE = re.compile(r"album/(\d+)(?:[/?#\s]|$)")
_ARTIST_RE = re.compile(r"artist/(\d+)")
_USER_PLAYLIST_RE = re.compile(r"users/([^/?#\s]+)/playlists/([^/?#\s]+)")
_USER_LIKES_RE = re.compile(r"users/([^/?#\s]+)/(?:favorites|likes)")
_PLAYLIST_UUID_RE = re.compile(r"playlists/([A-Za-z0-9_\-.]+)")
_LOG_REQUEST_RE = re.compile(r"User\s+(.+?)\s+requested:\s*(.+?)\s*$")
_SLOT_LIMIT_RE = re.compile(r"\[(\d{1,3})\]")  # "Room [4]": a channel for 4 people


def _looks_like_url(text):
    lowered = text.lower()
    return "://" in lowered or lowered.startswith("www.") or "music.yandex." in lowered


def _strip_quotes(text):
    if len(text) >= 2 and text[0] == text[-1] == '"':
        return text[1:-1]
    return text


# ---------------------------------------------------------------------------
# Bridge
# ---------------------------------------------------------------------------
class BotInstance:
    def __init__(self, bot_id, name, is_main, cid=None):
        self.bot_id = bot_id
        self.name = name
        self.is_main = is_main
        self.cid = cid
        self.clid = None
        self.cldbid = None
        self.silenced_cldbid = None
        self.queue = []             # pending track items
        self.current_item = None    # item that is playing now
        self.is_looping = False
        self.is_radio = False
        self.avatar_url = None
        self.current_nickname = name
        self.play_started_at = 0.0
        self.next_check_at = 0.0
        self.play_seq = 0           # changes on every start/stop: guards against double advance
        self.failed_starts = 0
        self.seen_playing = False   # TS3AudioBot reported progress for the current item
        self.empty_since = None
        self.play_lock = threading.RLock()


class PendingCommand:
    __slots__ = ("text", "invoker", "cid", "source", "clid", "received_at", "key")

    def __init__(self, text, invoker, cid, source, clid, received_at, key):
        self.text = text
        self.invoker = invoker
        self.cid = cid
        self.source = source
        self.clid = clid
        self.received_at = received_at
        self.key = key


class TS3Bridge:
    def __init__(self, cfg):
        self.cfg = cfg
        self.host = cfg["host"]
        self.port = cfg["query_port"]
        self.user = cfg["user"]
        self.password = cfg["password"]
        self.protocol = cfg.get("query_protocol", "auto")
        self.server_id = cfg.get("server_id", 1)
        self.voice_address = cfg["voice_address"]
        self.stream_port = cfg["stream_port"]
        self.max_temp_bots = cfg.get("max_temp_bots", MAX_TEMP_BOTS)
        self.listen_exclude = set(cfg.get("listen_exclude") or ())
        self.log_dirs = cfg.get("log_dirs", LOG_DIRS)
        self.api = AudioBotApi(cfg["api_url"])
        self.ym_client = None
        self.track_cache = TrackCache(cfg.get("cache_dir", AUDIO_CACHE_DIR))

        self.cmd_client = TS3QueryClient(self.host, self.port, self.user, self.password,
                                         protocol=self.protocol, server_id=self.server_id)
        self.event_conn = None
        self._default_cid = None

        self.lock = threading.RLock()
        self.bots = {0: BotInstance(0, MAIN_BOT_NAME, is_main=True)}
        self.chan_listeners = {}         # cid -> ChanListener
        self._listeners_starting = set()
        self._last_limit_sync = 0.0
        self._listener_idle_since = {}   # cid -> time its channel became empty
        self._chat_marks = {}            # command key -> time it arrived via channel/server chat
        self._last_commands = {}         # command key -> time it was last accepted
        self._commands = queue.Queue()
        self._sync_wanted = threading.Event()
        self._stopped = threading.Event()
        self._stream_server = None
        self._threads = []

    # ----- small helpers ---------------------------------------------------
    @property
    def default_cid(self):
        return self._default_cid or self.cmd_client.default_cid or 1

    @property
    def logo_url(self):
        return f"http://{STREAM_HOST}:{self.stream_port}/ym_logo.png"

    def request_sync(self):
        self._sync_wanted.set()

    def _bot_in_channel(self, cid):
        if cid is None:
            return None
        with self.lock:
            main = self.bots.get(0)
            if main is not None and main.cid == cid:
                return main
            return next((bot for bot in self.bots.values() if bot.cid == cid), None)

    def _temp_bot_by_clid(self, clid):
        with self.lock:
            return next((bot for bot in self.bots.values() if not bot.is_main and bot.clid == clid), None)

    def _own_query_clids(self):
        clids = {self.cmd_client.clid}
        if self.event_conn is not None:
            clids.add(self.event_conn.clid)
        with self.lock:
            clids.update(listener.clid for listener in self.chan_listeners.values())
        clids.discard(None)
        return clids

    def _reply(self, source, cid, clid, text):
        if source == "pm":
            if clid:
                self.send_pm_msg(clid, text)
            else:
                print("[REPLY] Cannot answer in private: unknown client id")
        else:
            self.send_channel_msg(text, cid=cid)

    # ----- sending -----------------------------------------------------------
    def _send_on_event_conn(self, command):
        conn = self.event_conn
        if conn is None:
            return False
        try:
            conn.send(command)
            return True
        except Exception:
            return False

    def send_pm_msg(self, clid, text):
        # Sent from the event connection: it receives private messages, so the user can
        # answer in the same private chat.
        for chunk in split_ts3_message(text):
            command = f"sendtextmessage targetmode=1 target={clid} msg={ts3_escape(chunk)}"
            if not self._send_on_event_conn(command):
                self.cmd_client.execute(command, idempotent=False)

    def send_channel_msg(self, text, cid=None):
        target = cid or self.default_cid
        first_line = text.split("\n", 1)[0]
        print(f"[MSG] Chan #{target}: {first_line}{' …' if first_line != text else ''}")
        for chunk in split_ts3_message(text):
            command = "sendtextmessage targetmode=2 msg=" + ts3_escape(chunk)
            conn = self.event_conn
            if conn is not None and conn.cid == target and self._send_on_event_conn(command):
                continue
            with self.lock:
                listener = self.chan_listeners.get(target)
            if listener is not None and listener.running and listener.send_text(chunk):
                continue
            if not self.cmd_client.send_channel_text(target, chunk):
                print(f"[MSG] Message to channel #{target} could not be delivered")
                return

    # ----- Yandex Music ------------------------------------------------------
    def init_ym(self):
        if self.ym_client is not None:
            return
        if yandex_music is None:
            print("[YM] Warning: yandex-music is not installed (pip install -r requirements.txt).")
            return
        token = read_yandex_token()
        proxy = self.cfg.get("yandex_proxy")
        if token:
            try:
                self.ym_client = make_yandex_client(token, proxy)
                print("[YM] Yandex Music Client initialized with AUTH TOKEN (Full tracks enabled)!")
                return
            except Exception as exc:
                if "451" in str(exc):
                    print("[YM] Yandex Music is not available from this server's country (HTTP 451): "
                          "set yandex_proxy in bridge_config.json.")
                    return
                print(f"[YM] Token rejected ({str(exc)[:150]}); falling back to anonymous mode (30 s previews).")
        try:
            self.ym_client = make_yandex_client(None, proxy)
            print("[YM] Yandex Music Client initialized anonymously (Preview mode 30s).")
        except Exception as exc:
            print(f"[YM] Error initializing Yandex Music: {yandex_error_text(exc)}")

    def _make_track_item(self, track):
        artists = ", ".join(a.name for a in (getattr(track, "artists", None) or []) if getattr(a, "name", None))
        seconds = int((getattr(track, "duration_ms", None) or 0) / 1000)
        duration = f" [{_fmt_time(seconds)}]" if seconds else ""
        cover_uri = getattr(track, "cover_uri", None)
        return {
            "title": f"{artists or 'Исполнитель'} — {track.title}{duration}",
            "track": track,
            "track_id": track.id,
            "cover_url": f"https://{cover_uri.replace('%%', '400x400')}" if cover_uri else self.logo_url,
            "duration_sec": seconds,
            "source": "yandex",
        }

    def _items_from_tracks(self, tracks):
        return [self._make_track_item(t) for t in tracks
                if t is not None and getattr(t, "title", None) and getattr(t, "available", True) is not False]

    def _playlist_result(self, playlist):
        entries = []  # Track objects, or ids of tracks that still have to be fetched
        for short in getattr(playlist, "tracks", None) or []:
            full = getattr(short, "track", None)
            if full is not None and getattr(full, "title", None):
                entries.append(full)
            elif getattr(short, "title", None):
                entries.append(short)
            elif getattr(short, "id", None):
                entries.append(str(short.id))
        random.shuffle(entries)
        total = len(entries)
        entries = entries[:MAX_PLAYLIST_TRACKS]
        missing = [e for e in entries if isinstance(e, str)]
        fetched = {}
        for start in range(0, len(missing), 100):
            try:
                for track in self.ym_client.tracks(missing[start:start + 100]) or []:
                    fetched[str(track.id)] = track
            except Exception as exc:
                print(f"[YM] Cannot fetch playlist tracks: {exc}")
        tracks = [fetched.get(e) if isinstance(e, str) else e for e in entries]
        items = self._items_from_tracks(tracks)
        if not items:
            return None, "В плейлисте нет доступных треков или он является приватным."
        label = f"плейлист \"{getattr(playlist, 'title', None) or 'Плейлист'}\" (случайный порядок 🔀)"
        if total > MAX_PLAYLIST_TRACKS:
            label += f", {len(items)} из {total}"
        return items, label

    def resolve_yandex(self, query):
        """-> (items, info): items is None on failure and info is the error text;
        for albums/playlists info describes what was added."""
        if self.ym_client is None:
            self.init_ym()
        if self.ym_client is None:
            return None, "Не удалось подключиться к сервису Яндекс.Музыка."
        query = query.strip()

        match = _TRACK_RE.search(query)
        if match:
            try:
                items = self._items_from_tracks(self.ym_client.tracks([match.group(1)]) or [])
            except Exception as exc:
                return None, yandex_error_text(exc, "Ошибка загрузки трека")
            return (items[:1], None) if items else (None, "Трек не найден или недоступен.")

        match = _ALBUM_RE.search(query)
        if match:
            try:
                album = self.ym_client.albums_with_tracks(match.group(1))
            except Exception as exc:
                return None, yandex_error_text(exc, "Ошибка загрузки альбома")
            tracks = [t for volume in (getattr(album, "volumes", None) or []) for t in volume]
            items = self._items_from_tracks(tracks)
            if not items:
                return None, "В альбоме нет доступных треков."
            return items, f"альбом \"{album.title or 'Альбом'}\""

        match = _ARTIST_RE.search(query)
        if match:
            try:
                page = self.ym_client.artists_tracks(match.group(1), page_size=ARTIST_TOP_TRACKS)
            except Exception as exc:
                return None, yandex_error_text(exc, "Ошибка загрузки исполнителя")
            items = self._items_from_tracks(getattr(page, "tracks", None) or [])
            if not items:
                return None, "У исполнителя нет доступных треков."
            return items, "популярные треки исполнителя"

        user_id = kind = None
        match = _USER_PLAYLIST_RE.search(query)
        if match:
            user_id, kind = match.group(1), match.group(2)
        else:
            match = _USER_LIKES_RE.search(query)
            if match:
                user_id, kind = match.group(1), "3"
        if user_id and (kind.isdigit() or kind.lower() in ("likes", "favorites")):
            try:
                playlist = self.ym_client.users_playlists(3 if not kind.isdigit() else int(kind), user_id)
                if isinstance(playlist, list):
                    playlist = playlist[0] if playlist else None
            except Exception as exc:
                if "not-found" in str(exc).lower():
                    return None, "Плейлист не найден. Убедитесь, что плейлист открыт (публичный) в Яндекс.Музыке."
                return None, yandex_error_text(exc, "Ошибка загрузки плейлиста")
            if not playlist or not getattr(playlist, "tracks", None):
                return None, ("Плейлист пуст или скрыт настройками приватности "
                              "(сделайте плейлист публичным в Яндекс.Музыке).")
            return self._playlist_result(playlist)

        match = _PLAYLIST_UUID_RE.search(query)
        if match:
            try:
                playlist = self.ym_client.playlist(match.group(1))
            except Exception as exc:
                return None, yandex_error_text(exc, "Ошибка загрузки плейлиста")
            if not playlist or not getattr(playlist, "tracks", None):
                return None, "Плейлист пуст или скрыт настройками приватности."
            return self._playlist_result(playlist)

        if _looks_like_url(query):
            return None, ("Ссылка не распознана. Поддерживаются ссылки Яндекс.Музыки "
                          "на трек, альбом, исполнителя или плейлист.")
        return self._search(re.sub(r"^(?:ym:\s*|#\s*|№\s*)", "", query, flags=re.I).strip(" \"'"))

    def _search(self, text):
        if not text:
            return None, "Пустой поисковый запрос."
        try:
            result = self.ym_client.search(text)
        except Exception as exc:
            return None, yandex_error_text(exc, "Ошибка поиска трека")
        best = getattr(result, "best", None)
        try:
            if best is not None and best.type == "track" and best.result is not None:
                items = self._items_from_tracks([best.result])
                if items:
                    return items, None
            if best is not None and best.type == "artist" and best.result is not None:
                popular = best.result.get_tracks()  # the artist's most popular track
                items = self._items_from_tracks(getattr(popular, "tracks", None) or [])
                if items:
                    return items[:1], None
        except Exception as exc:
            print(f"[YM] Best result lookup failed: {exc}")
        results = getattr(getattr(result, "tracks", None), "results", None) or []
        items = self._items_from_tracks(results)
        if items:
            return items[:1], None
        return None, f"Трек не найден на Яндекс.Музыке: {text}"

    def get_track_direct_link(self, item):
        link = item.get("direct_link")
        if link and time.time() - item.get("direct_link_at", 0) < DIRECT_LINK_TTL:
            return link
        track = item.get("track")
        if track is None:
            return None
        for attempt in range(2):
            try:
                if attempt:  # the track object may be stale: fetch it again
                    if self.ym_client is None:
                        break
                    track = self.ym_client.tracks([item["track_id"]])[0]
                # Legacy download-info may return the same short advertisement for
                # every track on accounts without Plus. The file-info API returns
                # the actual track audio (yandex-music 3.2+).
                if hasattr(track, "get_file_info"):
                    try:
                        file_info = track.get_file_info(
                            quality="nq", codecs=["mp3"], transport="raw")
                        download = getattr(file_info, "download_info", None)
                        link = getattr(download, "url", None)
                        if link:
                            item.update(direct_link=link, direct_link_at=time.time(),
                                        preview=False)
                            return link
                    except Exception as exc:
                        print(f"[YM] file-info failed for {item.get('title')}: {exc}; "
                              "trying legacy download-info")
                infos = track.get_download_info()
                if not infos:
                    continue
                best = max(infos, key=lambda d: (not getattr(d, "preview", False),
                                                 getattr(d, "bitrate_in_kbps", 0) or 0))
                link = best.get_direct_link()
                item.update(direct_link=link, direct_link_at=time.time(),
                            preview=bool(getattr(best, "preview", False)))
                return link
            except Exception as exc:
                print(f"[YM] Error resolving direct link for {item.get('title')}: {exc}")
        return None

    # ----- playback ----------------------------------------------------------
    @staticmethod
    def _playback_nickname(bot, item=None):
        if item is None:
            return bot.name
        title = re.sub(r"\s+\[\d+:\d{2}\]$", "", item.get("title", "")).strip()
        prefix = "📻 " if item.get("source") == "radio" else "🎵 "
        nickname = prefix + (title or bot.name)
        if len(nickname) > TS_MAX_NICKNAME_CHARS:
            nickname = nickname[:TS_MAX_NICKNAME_CHARS - 1].rstrip() + "…"
        return nickname

    def _set_playback_nickname(self, bot, item=None):
        nickname = self._playback_nickname(bot, item)
        if nickname == bot.current_nickname:
            return
        candidates = [nickname]
        if item is not None:
            # TeamSpeak nicknames are unique: distinguish bots playing the same song.
            suffix = f" #{bot.bot_id + 1}"
            candidates.append(nickname[:TS_MAX_NICKNAME_CHARS - len(suffix)].rstrip() + suffix)
        # A nickname collision or an API failure must never interrupt the music.
        for candidate in candidates:
            if self.api.try_call("bot", "name", candidate, bot_id=bot.bot_id):
                bot.current_nickname = candidate
                return
        print(f"[TS3] Cannot set bot #{bot.bot_id} nickname to '{nickname}'")

    def _set_avatar(self, bot, cover_url):
        if cover_url == bot.avatar_url:
            return  # albums: one upload instead of one per track
        if cover_url:
            ok = self.api.try_call("bot", "avatar", "set", cover_url, bot_id=bot.bot_id)
        else:
            ok = self.api.try_call("bot", "avatar", "clear", bot_id=bot.bot_id)
        if ok:
            bot.avatar_url = cover_url

    def _stop_playback(self, bot, clear_queue=True):
        with bot.play_lock:
            with self.lock:
                if clear_queue:
                    bot.queue.clear()
                    bot.is_looping = False
                bot.current_item = None
                bot.is_radio = False
                bot.failed_starts = 0
                bot.play_seq += 1
            StreamHandler.streams.pop(bot.bot_id, None)
            StreamHandler.cached_files.pop(bot.bot_id, None)
            self.api.try_call("stop", bot_id=bot.bot_id)
            self._set_playback_nickname(bot)
            self._set_avatar(bot, None)

    def play_item(self, bot, item, announce=True):
        """Start item on bot (skipping to the next queue items if a stream cannot be
        resolved or TS3AudioBot rejects playback). Returns the playing item, or None."""
        with bot.play_lock:
            skipped = 0
            while item is not None:
                url = item["stream_url"] if item.get("source") == "radio" else self.get_track_direct_link(item)
                if url:
                    cached = None if item.get("source") == "radio" else self.track_cache.prepare(item, url)
                    StreamHandler.streams[bot.bot_id] = url
                    if cached:
                        StreamHandler.cached_files[bot.bot_id] = cached
                    else:
                        StreamHandler.cached_files.pop(bot.bot_id, None)
                    now = time.time()
                    with self.lock:
                        bot.current_item = item
                        bot.is_radio = item.get("source") == "radio"
                        bot.play_started_at = now
                        bot.next_check_at = now + START_GRACE
                        bot.seen_playing = False
                        bot.play_seq += 1
                    self._set_avatar(bot, item.get("cover_url"))
                    stream_url = f"http://{STREAM_HOST}:{self.stream_port}/stream/{bot.bot_id}/{int(now * 1000)}.mp3"
                    print(f"[PLAY] Bot #{bot.bot_id}: {item.get('title')}")
                    if self.api.try_call("play", stream_url, bot_id=bot.bot_id, timeout=5):
                        self._set_playback_nickname(bot, item)
                        if skipped:
                            self.send_channel_msg(f"⚠️ Пропущено недоступных треков: {skipped}.", cid=bot.cid)
                        if announce:
                            prefix = "📻 Запуск радио" if bot.is_radio else "▶ Играет Яндекс.Музыка"
                            self.send_channel_msg(f"{prefix}: {item['title']}", cid=bot.cid)
                        return item
                    print(f"[PLAY] TS3AudioBot rejected playback for {item.get('title')}")
                    with self.lock:
                        if bot.current_item is item:
                            bot.current_item = None
                            bot.is_radio = False
                            bot.play_seq += 1
                    StreamHandler.streams.pop(bot.bot_id, None)
                    StreamHandler.cached_files.pop(bot.bot_id, None)
                else:
                    print(f"[PLAY] No audio stream for {item.get('title')}")
                skipped += 1
                with self.lock:
                    item = bot.queue.pop(0) if bot.queue and skipped < MAX_UNRESOLVED else None
            self._stop_playback(bot, clear_queue=False)
            self.send_channel_msg(f"⚠️ Не удалось получить аудиопоток (пропущено треков: {skipped}).", cid=bot.cid)
            return None

    def _advance(self, bot, expected_seq=None, announce=True):
        """Next track (or the current one again when looping).
        Returns ('played', item), ('finished', None) or ('stale', None)."""
        with bot.play_lock:
            with self.lock:
                if expected_seq is not None and bot.play_seq != expected_seq:
                    return "stale", None  # someone started/stopped something meanwhile
                looping = bot.is_looping and bot.current_item is not None and expected_seq is not None
                if looping:
                    item = bot.current_item
                elif bot.queue:
                    item = bot.queue.pop(0)
                else:
                    item = None
            if item is None:
                self._stop_playback(bot, clear_queue=False)
                return "finished", None
            played = self.play_item(bot, item, announce=announce and not looping)
            return ("played", played) if played else ("finished", None)

    # ----- channel / bot synchronisation ------------------------------------
    def query_clients(self):
        reply = self.cmd_client.execute("clientlist")
        if reply is None or not reply.ok:
            return None
        clients = {}
        for entry in reply.entries():
            clid, cid = _to_int(entry.get("clid")), _to_int(entry.get("cid"))
            if clid is None or cid is None:
                continue
            clients[clid] = {
                "cid": cid,
                "nick": entry.get("client_nickname", ""),
                "cldbid": _to_int(entry.get("client_database_id"), 0),
                "type": _to_int(entry.get("client_type"), 0),
            }
        return clients

    def _client_channel(self, clid):
        reply = self.cmd_client.execute(f"clientinfo clid={clid}") if clid else None
        cid = _to_int(reply.value("cid")) if reply is not None and reply.ok else None
        return cid or self.default_cid

    def _channel_names(self):
        reply = self.cmd_client.execute("channellist")
        if reply is None or not reply.ok:
            return {}
        return {_to_int(e.get("cid")): e.get("channel_name", "") for e in reply.entries()}

    def _suppress_audiobot_chat(self, cldbid):
        """TS3AudioBot must stay silent: every answer comes from the bridge."""
        for perm, value in (("b_client_channel_textmessage_send", 0),
                            ("b_client_server_textmessage_send", 0),
                            ("i_client_private_textmessage_power", -1)):
            self.cmd_client.execute(f"clientaddperm cldbid={cldbid} permsid={perm} permvalue={value} permskip=1")

    def sync_channels_and_bots(self):
        clients = self.query_clients()
        if not clients:
            return
        default_cid = self.default_cid
        to_cleanup, to_silence = [], []
        with self.lock:
            voice = {clid: c for clid, c in clients.items() if c["type"] == 0 and not _is_bridge_nick(c["nick"])}
            bot_clids = set()

            main = self.bots[0]
            candidates = [clid for clid, c in voice.items()
                          if clid == main.clid or
                           (_is_bot_nick(c["nick"]) and "#" not in c["nick"])]
            if candidates:
                exact = [clid for clid in candidates if voice[clid]["nick"] == main.current_nickname]
                clid = main.clid if main.clid in candidates else (exact or candidates)[-1]
                info = voice[clid]
                if main.clid is None:
                    print(f"[LIFECYCLE] Main bot {info['nick']} is online in Channel #{info['cid']}")
                elif main.cid != info["cid"]:
                    print(f"[MOVE] Main bot {main.name}: Channel #{main.cid} -> Channel #{info['cid']}")
                main.clid, main.cldbid, main.cid = clid, info["cldbid"], info["cid"]
                bot_clids.add(clid)
            elif main.clid is not None:
                print(f"[LIFECYCLE] Main bot {main.name} is not on the server.")
                main.clid = main.cid = None

            for bid, bot in list(self.bots.items()):
                if bot.is_main:
                    continue
                clid = bot.clid if bot.clid in voice else next(
                    (cl for cl, c in voice.items() if c["nick"] == bot.current_nickname), None)
                if clid is None:
                    print(f"[LIFECYCLE] Temporary bot {bot.name} (ID {bid}) is no longer on the server.")
                    to_cleanup.append(bid)
                    continue
                info = voice[clid]
                bot.clid, bot.cldbid = clid, info["cldbid"]
                bot_clids.add(clid)
                if bot.cid != info["cid"]:
                    print(f"[MOVE] Bot {bot.name} (ID {bid}): Channel #{bot.cid} -> Channel #{info['cid']}")
                    bot.cid = info["cid"]
                    bot.empty_since = None

            for bot in self.bots.values():
                if bot.cldbid and bot.silenced_cldbid != bot.cldbid:
                    bot.silenced_cldbid = bot.cldbid
                    to_silence.append(bot.cldbid)

            humans = {}
            for clid, c in voice.items():
                if clid not in bot_clids and not _is_bot_nick(c["nick"]):
                    humans[c["cid"]] = humans.get(c["cid"], 0) + 1

            now = time.time()
            for bid, bot in self.bots.items():
                if bot.is_main or bid in to_cleanup:
                    continue
                count = humans.get(bot.cid, 0)
                if count == 0 and bot.empty_since is None:
                    bot.empty_since = now
                    print(f"[AUTO-LEAVE] Channel #{bot.cid} for {bot.name} is empty. "
                          f"{AUTO_LEAVE_SECONDS:.0f}s countdown started.")
                elif count and bot.empty_since is not None:
                    print(f"[AUTO-LEAVE] Channel #{bot.cid} has {count} user(s). Countdown canceled for {bot.name}.")
                    bot.empty_since = None

            # Listen to every occupied channel, so that !play works anywhere.
            wanted = {cid for cid in humans if cid != default_cid and cid not in self.listen_exclude}
            wanted.update(bot.cid for bid, bot in self.bots.items()
                          if not bot.is_main and bid not in to_cleanup and bot.cid and bot.cid != default_cid)
            to_add = [cid for cid in wanted
                      if not (cid in self.chan_listeners and self.chan_listeners[cid].running)]
            # Listeners of channels that became empty linger (see LISTENER_LINGER)
            for cid in wanted:
                self._listener_idle_since.pop(cid, None)
            idle = []
            for cid in self.chan_listeners:
                if cid not in wanted:
                    idle.append((self._listener_idle_since.setdefault(cid, now), cid))
            idle.sort()
            to_remove = [cid for since, cid in idle
                         if now - since >= LISTENER_LINGER or cid in self.listen_exclude]
            keep = [cid for since, cid in idle if cid not in to_remove]
            to_remove += keep[:max(0, len(keep) - MAX_IDLE_LISTENERS)]  # oldest first
            for cid in to_remove:
                self._listener_idle_since.pop(cid, None)

            # Channel listeners left over from an earlier run or a lost connection
            zombies = []
            if not self._listeners_starting:
                own = {l.clid for l in self.chan_listeners.values() if l.clid}
                zombies = [clid for clid, c in clients.items()
                           if c["nick"].startswith(LISTENER_NICK_PREFIX) and clid not in own]
            music_bots = {}
            for bid, bot in self.bots.items():
                if bot.clid in voice and bid not in to_cleanup:
                    music_bots[voice[bot.clid]["cid"]] = music_bots.get(voice[bot.clid]["cid"], 0) + 1

        for cldbid in to_silence:
            self._suppress_audiobot_chat(cldbid)
        for bid in to_cleanup:
            self.cleanup_bot(bid)
        for cid in to_add:
            self.ensure_chan_listener(cid)
        for cid in to_remove:
            self.remove_chan_listener(cid)
        for clid in zombies:
            print(f"[BRIDGE] Removing stale listener client clid={clid} ({clients[clid]['nick']})")
            self.cmd_client.execute(f"clientkick clid={clid} reasonid=5 reasonmsg=Cleanup")
        now = time.time()
        if now - self._last_limit_sync >= LIMIT_SYNC_INTERVAL:
            self._last_limit_sync = now
            self.sync_channel_limits(music_bots)

    def sync_channel_limits(self, music_bots):
        """A channel named "... [N]" is meant for N people. Its slot limit is kept at
        N + 1 (the bridge listener) + the music bots in it, so they never take a person's place."""
        reply = self.cmd_client.execute("channellist -limits")
        if reply is None or not reply.ok:
            return
        for entry in reply.entries():
            cid = _to_int(entry.get("cid"))
            current = _to_int(entry.get("channel_maxclients"), -1)
            match = _SLOT_LIMIT_RE.search(entry.get("channel_name", ""))
            if cid is None or not match or current <= 0:
                continue  # no "[N]" in the name, or the channel has no limit at all
            target = int(match.group(1)) + 1 + music_bots.get(cid, 0)
            if current == target:
                continue
            reply = self.cmd_client.execute(
                f"channeledit cid={cid} channel_maxclients={target} channel_flag_maxclients_unlimited=0")
            if reply is not None and reply.ok:
                print(f"[LIMITS] Channel #{cid}: slots {current} -> {target}")

    def ensure_chan_listener(self, cid):
        if cid == self.default_cid or self._stopped.is_set():
            return  # the event connection already sits in the default channel
        with self.lock:
            existing = self.chan_listeners.get(cid)
            if (existing is not None and existing.running) or cid in self._listeners_starting:
                return
            self._listeners_starting.add(cid)
        old = None
        try:
            listener = ChanListener(self.host, self.port, self.user, self.password, cid,
                                    on_message=self._on_text_message,
                                    on_disconnect=self._on_listener_disconnect,
                                    protocol=self.protocol, server_id=self.server_id)
            if not listener.start():
                return
            if self._stopped.is_set():
                listener.close()
                return
            with self.lock:  # registered before leaving "starting": the stale-client cleanup never sees a gap
                old = self.chan_listeners.get(cid)
                self.chan_listeners[cid] = listener
        finally:
            with self.lock:
                self._listeners_starting.discard(cid)
        if old is not None:
            old.close()
        print(f"[BRIDGE] Active listener established for Channel #{cid}")

    def remove_chan_listener(self, cid):
        with self.lock:
            listener = self.chan_listeners.pop(cid, None)
        if listener is not None:
            listener.close()
            print(f"[BRIDGE] Removed listener for Channel #{cid}")

    def _on_listener_disconnect(self, listener):
        with self.lock:
            if self.chan_listeners.get(listener.cid) is listener:  # not a newer one for the same channel
                del self.chan_listeners[listener.cid]
        print(f"[BRIDGE] Listener for Channel #{listener.cid} disconnected")
        self.request_sync()

    def cleanup_bot(self, bot_id):
        """Forget a temporary bot and disconnect it in TS3AudioBot."""
        if bot_id == 0:
            return  # the main 24/7 bot is never removed
        with self.lock:
            bot = self.bots.pop(bot_id, None)
            StreamHandler.streams.pop(bot_id, None)
            StreamHandler.cached_files.pop(bot_id, None)
        if bot is None:
            return
        print(f"[CLEANUP] Removing temporary bot #{bot_id} ({bot.name}) from channel #{bot.cid}")
        with self.lock:
            bot.queue.clear()
            bot.current_item = None
            bot.play_seq += 1
        self.api.try_call("bot", "disconnect", bot_id=bot_id, timeout=2)
        self.request_sync()

    # ----- multi-bot commands -------------------------------------------------
    def handle_bot_add(self, user_cid, reply, notify=True, source="channel", invoker_clid=0):
        with self.lock:
            existing = self._bot_in_channel(user_cid)
            temp_count = sum(1 for bot in self.bots.values() if not bot.is_main)
            used_names = {bot.name for bot in self.bots.values()}
        if existing is not None:
            if notify:
                reply(f"ℹ️ В вашем канале уже находится бот {existing.name}.")
            return existing
        if temp_count >= self.max_temp_bots:
            reply(f"⚠️ Достигнут лимит временных ботов (максимум {self.max_temp_bots}). Освободите один из каналов.")
            return None

        taken = {c["nick"] for c in (self.query_clients() or {}).values()} | used_names
        num = 2
        while TEMP_BOT_NAME.format(num) in taken:
            num += 1
        bot_name = TEMP_BOT_NAME.format(num)

        try:
            info = self.api.call("bot", "connect", "to", self.voice_address, timeout=5)
        except (AudioBotError, AudioBotUnavailable) as exc:
            reply(f"❌ Ошибка подключения нового бота: {exc}")
            return None
        new_id = _to_int(info.get("Id")) if isinstance(info, dict) else None
        if new_id is None:
            reply("❌ TS3AudioBot не вернул номер нового бота.")
            return None

        new_clid, new_cldbid = self._wait_for_new_bot(new_id, bot_name)
        if new_clid is None:
            reply(f"❌ Не удалось обнаружить подключение бота {bot_name} на сервере.")
            self.api.try_call("bot", "disconnect", bot_id=new_id, timeout=2)
            return None
        moved = self.cmd_client.execute(f"clientmove clid={new_clid} cid={user_cid}")
        if moved is None or not (moved.ok or moved.error_id == ERR_ALREADY_IN_CHANNEL):
            reply(f"❌ Не удалось переместить бота {bot_name} в ваш канал.")
            self.api.try_call("bot", "disconnect", bot_id=new_id, timeout=2)
            return None

        bot = BotInstance(new_id, bot_name, is_main=False, cid=user_cid)
        bot.clid, bot.cldbid = new_clid, new_cldbid
        if new_cldbid:
            bot.silenced_cldbid = new_cldbid
            self._suppress_audiobot_chat(new_cldbid)
        with self.lock:
            self.bots[new_id] = bot
        self.ensure_chan_listener(user_cid)
        print(f"[BRIDGE] Temporary bot {bot_name} (ID {new_id}) joined Channel #{user_cid}")

        if notify:
            self.send_channel_msg(
                f"🤖 Временный бот {bot_name} прибыл в канал!\n"
                f"• Включите трек: !play <песня>\n"
                f"• Бот автоматически выйдет, когда в канале никого не останется.",
                cid=user_cid)
            if source == "pm" and invoker_clid:
                self.send_pm_msg(invoker_clid, f"🤖 Временный бот {bot_name} прибыл в ваш канал!")
        return bot

    def _wait_for_new_bot(self, bot_id, bot_name):
        """TS3AudioBot connects asynchronously: rename the bot once it is online, then find it."""
        deadline = time.time() + BOT_CONNECT_TIMEOUT
        renamed = False
        while time.time() < deadline:
            time.sleep(0.4)
            if not renamed:
                try:
                    self.api.call("bot", "name", bot_name, bot_id=bot_id, timeout=2)
                    renamed = True
                except AudioBotError:
                    continue  # still connecting
                except AudioBotUnavailable:
                    return None, None
            for clid, info in (self.query_clients() or {}).items():
                if info["nick"] == bot_name:
                    return clid, info["cldbid"]
        return None, None

    def handle_bot_remove(self, user_cid, reply):
        bot = self._bot_in_channel(user_cid)
        if bot is None:
            reply("В вашем канале нет музыкального бота.")
            return
        if bot.is_main:
            reply("⚠️ Основной бот VibeSpeak закреплен на сервере и не может быть удален.")
            return
        reply(f"👋 Временный бот {bot.name} покидает канал.")
        self.cleanup_bot(bot.bot_id)

    def handle_bot_list(self, reply):
        names = self._channel_names()
        lines = ["🤖 АКТИВНЫЕ БОТЫ VIBESPEAK:"]
        with self.lock:
            for bot in sorted(self.bots.values(), key=lambda b: b.bot_id):
                tag = "Основной" if bot.is_main else "Временный"
                status = f"играет: {bot.current_item['title']}" if bot.current_item else "свободен"
                where = f"Канал #{bot.cid}" if bot.cid else "не в сети"
                if names.get(bot.cid):
                    where += f" «{names[bot.cid]}»"
                lines.append(f"• [{bot.name}] ({tag}) — {where} ({status})")
        lines.append("")
        lines.append("Чтобы добавить бота в ваш канал: !bot add")
        reply("\n".join(lines))

    # ----- chat commands ------------------------------------------------------
    def submit_command(self, text, invoker, cid, source, clid):
        """Queue a chat command for the command worker."""
        raw = text.strip()
        if len(raw) < 2 or raw[0] not in "!/":
            return
        now = time.time()
        key = normalize_cmd_key(invoker, raw)
        if source in ("channel", "server"):
            with self.lock:
                self._chat_marks[key] = now
                if len(self._chat_marks) > 200:
                    self._chat_marks = {k: t for k, t in self._chat_marks.items() if now - t < 60}
        self._commands.put(PendingCommand(raw, invoker, cid, source, clid, now, key))

    def _command_worker(self):
        while not self._stopped.is_set():
            try:
                cmd = self._commands.get(timeout=0.5)
            except queue.Empty:
                continue
            try:
                with self.lock:
                    last = self._last_commands.get(cmd.key)
                    duplicate = last is not None and cmd.received_at - last < REPEAT_WINDOW
                    if not duplicate:
                        self._last_commands[cmd.key] = cmd.received_at
                        if len(self._last_commands) > 200:
                            self._last_commands = {k: t for k, t in self._last_commands.items()
                                                   if cmd.received_at - t < 30}
                if duplicate:
                    print(f"[CMD] Duplicate ignored: {cmd.invoker}: {cmd.text}")
                    continue
                self.handle_msg(cmd.text, cmd.invoker, cmd.cid, source=cmd.source, invoker_clid=cmd.clid)
            except Exception:
                traceback.print_exc()

    def _playback_status(self, bot):
        try:
            data = self.api.call("song", bot_id=bot.bot_id, timeout=1.5)
        except (AudioBotError, AudioBotUnavailable):
            return None
        return data if isinstance(data, dict) else None

    @staticmethod
    def _progress_text(status):
        if not status:
            return ""
        pos, length = _to_float(status.get("Position")), _to_float(status.get("Length"))
        if length > 0:
            return f" [{_fmt_time(pos)} / {_fmt_time(length)}]"
        return f" [{_fmt_time(pos)}]" if pos > 0 else ""

    def handle_msg(self, text, invoker, invoker_cid, source="channel", invoker_clid=0):
        raw = text.strip()
        parts = raw[1:].split(None, 1) if raw[:1] in ("!", "/") else []
        if not parts:
            return
        word = parts[0]
        arg = parts[1].strip() if len(parts) > 1 else ""
        cmd = ALIAS_TO_COMMAND.get(word.lower())
        if cmd is None:
            return  # not a VibeSpeak command (another bot, a typo...): stay silent
        print(f"[CMD] {invoker} (Chan #{invoker_cid}, src={source}): !{word} '{arg}'")

        def reply(message):
            self._reply(source, invoker_cid, invoker_clid, message)

        if cmd == "help":
            reply(COMMANDS_HELP_TEXT)
            return
        if cmd == "bot":
            sub = arg.lower().split(" ", 1)[0] if arg else ""
            if sub in BOT_ADD_WORDS:
                self.handle_bot_add(invoker_cid, reply, source=source, invoker_clid=invoker_clid)
            elif sub in BOT_REMOVE_WORDS:
                self.handle_bot_remove(invoker_cid, reply)
            elif sub in BOT_LIST_WORDS:
                self.handle_bot_list(reply)
            else:
                reply(BOT_HELP_TEXT)
            return
        if cmd == "bots":
            self.handle_bot_list(reply)
            return

        bot = self._bot_in_channel(invoker_cid)
        if bot is None:
            if cmd not in SUMMON_COMMANDS:
                reply(NO_BOT_TEXT)
                return
            bot = self.handle_bot_add(invoker_cid, reply, notify=False, source=source, invoker_clid=invoker_clid)
            if bot is None:
                return  # handle_bot_add already explained why

        if cmd in ("radio", "lofi"):
            if cmd == "radio" and not arg:
                reply(RADIO_HELP_TEXT)
                return
            choice = "1" if cmd == "lofi" else arg.lstrip("#№ ")
            station = RADIO_STATIONS.get(choice)
            if station is None:
                reply(f"Неверный номер станции. Напишите: !radio (доступны станции от 1 до {RADIO_COUNT})")
                return
            name, url, _desc = station
            suffix = " (24/7)" if cmd == "lofi" else ""
            item = {"title": f"Радио #{choice} — {name}{suffix}", "stream_url": url,
                    "cover_url": self.logo_url, "source": "radio"}
            with bot.play_lock:
                with self.lock:
                    bot.queue.clear()
                    bot.is_looping = False
                played = self.play_item(bot, item, announce=False)
            if played:
                reply(f"📻 Включено радио #{choice}: {name}{suffix}")
            return

        if cmd == "play":
            if not arg:
                reply("Используйте: !play <название или ссылка> (например: !play Король и Шут Лесник)")
                return
            print(f"[YM] Searching: {arg!r}...")
            items, info = self.resolve_yandex(arg)
            if not items:
                reply(f"❌ {info or 'Трек не найден'}")
                return
            played = None
            with bot.play_lock:
                with self.lock:
                    busy = bot.current_item is not None
                    if busy:
                        bot.queue.extend(items)
                        position = len(bot.queue)
                    else:
                        bot.queue[0:0] = items[1:]
                if not busy:
                    played = self.play_item(bot, items[0], announce=False)
            if busy:
                if len(items) == 1:
                    reply(f"➕ Добавлено в очередь (#{position}): {items[0]['title']}")
                else:
                    reply(f"➕ Добавлено в очередь: {len(items)} трек(ов) ({info}).")
                return
            if played is None:
                return
            lines = [f"▶ Играет Яндекс.Музыка: {played['title']}"]
            if len(items) > 1:
                lines.append(f"➕ В очереди ещё {len(bot.queue)} трек(ов) ({info}).")
            if played.get("preview"):
                lines.append("⚠️ Доступно только 30-секундное превью: добавьте токен Яндекс.Музыки.")
            reply("\n".join(lines))
            return

        if cmd == "queue":
            status = self._playback_status(bot) if bot.current_item else None
            with self.lock:
                current, pending, looping = bot.current_item, list(bot.queue), bot.is_looping
            if current is None and not pending:
                reply("Очередь воспроизведения пуста. Добавьте трек: !play <название>")
                return
            total = len(pending) + (1 if current else 0)
            lines = [f"🎵 ОЧЕРЕДЬ ВОСПРОИЗВЕДЕНИЯ ({total} трек(ов)):"]
            if current:
                loop_str = " (Повтор: ВКЛ)" if looping else " (Повтор: ВЫКЛ)"
                lines.append(f"▶ Сейчас играет: {current['title']}{self._progress_text(status)}{loop_str}")
            lines.append("")
            if pending:
                lines.append(f"📋 Следующие в очереди ({len(pending)}):")
                lines.extend(f"{idx}. {q_item['title']}" for idx, q_item in enumerate(pending[:10], 1))
                if len(pending) > 10:
                    lines.append(f"... и еще {len(pending) - 10} трек(ов)")
            else:
                lines.append("📋 Больше треков в очереди нет.")
            lines.append("")
            lines.append("Управление: !skip (пропуск) | !shuffle (перемешать) | !loop (повтор) | !clear (очистить)")
            reply("\n".join(lines))
            return

        if cmd == "loop":
            with self.lock:
                bot.is_looping = not bot.is_looping
                looping = bot.is_looping
            reply("🔁 Зацикливание включено: текущий трек будет повторяться." if looping
                  else "➡️ Зацикливание выключено: треки будут играть по очереди.")
            return

        if cmd == "skip":
            with self.lock:
                bot.is_looping = False
                has_next = bool(bot.queue)
                seq = bot.play_seq
            if not has_next:
                self._stop_playback(bot)
                reply("⏭️ Очередь пуста. Воспроизведение остановлено.")
                return
            outcome, played = self._advance(bot, expected_seq=seq, announce=False)
            if outcome == "played":
                reply(f"⏭️ Пропуск трека. Следующий: {played['title']}")
            elif outcome == "stale":  # the track ended on its own at the same moment
                reply("⏭️ Трек уже сменился.")
            return

        if cmd == "remove":
            num = _to_int(arg.lstrip("#№ "))
            if num is None:
                reply("Укажите номер трека в очереди: !remove <номер> (например: !remove 2)")
                return
            with self.lock:
                removed = bot.queue.pop(num - 1) if 1 <= num <= len(bot.queue) else None
            if removed:
                reply(f"🗑️ Удален из очереди (#{num}): {removed['title']}")
            else:
                reply(f"Трек #{num} не найден в очереди. Проверьте список: !queue")
            return

        if cmd == "clear":
            with self.lock:
                bot.queue.clear()
            reply("🗑️ Очередь треков очищена (текущий трек продолжит играть).")
            return

        if cmd == "shuffle":
            with self.lock:
                count = len(bot.queue)
                if count >= 2:
                    random.shuffle(bot.queue)
                    first = bot.queue[0]["title"]
            if count < 2:
                reply("В очереди должно быть хотя бы 2 трека для перемешивания. Добавьте треки: !play <плейлист>")
            else:
                reply(f"🔀 Очередь перемешана в случайном порядке! Следующий трек: {first} (всего в очереди: {count})")
            return

        if cmd == "stop":
            self._stop_playback(bot)
            reply("⏹️ Воспроизведение остановлено, очередь очищена.")
            return

        if cmd == "pause":
            if bot.current_item is None:
                reply("Сейчас ничего не играет. Включите трек: !play <название>")
                return
            status = self._playback_status(bot)
            if word.lower() == "resume" and status is not None and not status.get("Paused"):
                reply("▶️ Воспроизведение уже идет.")
                return
            if not self.api.try_call("pause", bot_id=bot.bot_id):
                reply("⚠️ Не удалось изменить состояние воспроизведения.")
                return
            status = self._playback_status(bot)
            if status is None:
                reply("⏸️ Пауза / продолжение воспроизведения.")
            elif status.get("Paused"):
                reply("⏸️ Пауза (воспроизведение приостановлено).")
            else:
                reply("▶️ Воспроизведение возобновлено.")
            return

        if cmd == "volume":
            if arg:
                if not re.fullmatch(r"[+-]?\d+", arg):
                    reply("Используйте: !vol <0..100> (например: !vol 50)")
                    return
                value = max(0, min(100, int(arg)))
                if self.api.try_call("volume", value, bot_id=bot.bot_id):
                    reply(f"🔊 Громкость установлена на {value}%.")
                else:
                    reply("⚠️ Не удалось изменить громкость.")
                return
            try:
                data = self.api.call("volume", bot_id=bot.bot_id, timeout=1.5)
                current = int(_to_float(data.get("Value", 50) if isinstance(data, dict) else data, 50))
                reply(f"🔊 Текущая громкость: {current}%. (Для изменения: !vol <0..100>)")
            except (AudioBotError, AudioBotUnavailable):
                reply("🔊 Громкость регулируется командой: !vol <0..100>")
            return

        if cmd == "song":
            with self.lock:
                current, looping, queued = bot.current_item, bot.is_looping, len(bot.queue)
            if current is None:
                reply(f"Сейчас ничего не играет. Включите трек: !play <название> или !radio 1..{RADIO_COUNT}")
                return
            status = self._playback_status(bot)
            paused = " (на паузе)" if status and status.get("Paused") else ""
            loop_str = " • 🔁 Повтор: ВКЛ" if looping else ""
            queue_str = f" • В очереди: {queued}" if queued else ""
            reply(f"🎵 Сейчас играет: {current['title']}{self._progress_text(status)}{paused}{loop_str}{queue_str}")
            return

    # ----- incoming events ----------------------------------------------------
    def _on_text_message(self, params, channel_cid):
        """notifytextmessage from the event connection or a channel listener."""
        text = params.get("msg", "")
        if text.lstrip()[:1] not in ("!", "/"):
            return
        invoker = params.get("invokername", "")
        clid = _to_int(params.get("invokerid"), 0)
        if _is_bot_nick(invoker) or _is_bridge_nick(invoker) or clid in self._own_query_clids():
            return
        mode = _to_int(params.get("targetmode"), 2)
        source = {1: "pm", 3: "server"}.get(mode, "channel")
        cid = channel_cid if source == "channel" else self._client_channel(clid)
        self.submit_command(text, invoker, cid, source, clid)

    def _on_clients_left(self, entries):
        for entry in entries:
            bot = self._temp_bot_by_clid(_to_int(entry.get("clid")))
            if bot is not None:
                print(f"[EVENT] Temporary bot {bot.name} left the server. Cleaning up...")
                self.cleanup_bot(bot.bot_id)
        self.request_sync()

    def _on_clients_moved(self, entries):
        if not entries:
            return
        common = entries[0]
        target = _to_int(common.get("ctid"))
        reason = _to_int(common.get("reasonid"), 0)
        moved_by_us = _to_int(common.get("invokerid")) in self._own_query_clids()
        for entry in entries:
            bot = self._temp_bot_by_clid(_to_int(entry.get("clid")))
            if bot is None or target is None:
                continue
            kicked = reason == REASON_CHANNEL_KICK
            dismissed = target == self.default_cid and reason == REASON_MOVED and not moved_by_us
            if kicked or dismissed:
                print(f"[EVENT] Temporary bot {bot.name} was {'kicked' if kicked else 'moved to the default channel'}. Resetting...")
                self.cleanup_bot(bot.bot_id)
            else:
                with self.lock:
                    bot.cid, bot.empty_since = target, None
                print(f"[EVENT] Temporary bot {bot.name} moved to channel #{target}.")
        self.request_sync()

    def _handle_event_line(self, line):
        name, _, rest = line.partition(" ")
        if name == "notifytextmessage":
            self._on_text_message(parse_query_params(rest), self.default_cid)
        elif name == "notifyclientmoved":
            self._on_clients_moved(parse_query_list(rest))
        elif name == "notifyclientleftview":
            self._on_clients_left(parse_query_list(rest))
        elif name == "notifycliententerview":
            self.request_sync()
        elif name == "error":
            params = parse_query_params(rest)
            if params.get("id") not in ("0", None):
                print(f"[TS3] Event connection error: {params.get('msg')} (id={params.get('id')})")

    def _log_watcher_loop(self):
        """TS3AudioBot logs 'User <nick> requested: !cmd' for every '!' message it gets, including
        private messages to the bot, which ServerQuery cannot see. Messages that also came through
        channel/server chat are skipped."""
        log_dir = next((d for d in self.log_dirs if os.path.isdir(d)), None)
        if not log_dir:
            print("[LOG-WATCHER] No logs directory found: private messages to the bot will not be handled.")
            return
        print(f"[LOG-WATCHER] Monitoring TS3AudioBot logs in {log_dir} for Private Messages...")
        current = fh = None
        partial = ""
        last_scan = 0.0
        first_file = True
        while not self._stopped.is_set():
            try:
                now = time.time()
                if fh is None or now - last_scan > 5.0:
                    last_scan = now
                    files = glob.glob(os.path.join(log_dir, "ts3audiobot_*.log"))
                    newest = max(files, key=os.path.getmtime) if files else None
                    if newest and newest != current:
                        if fh is not None:
                            fh.close()
                        fh = open(newest, "r", encoding="utf-8", errors="replace")
                        if first_file:
                            fh.seek(0, os.SEEK_END)  # skip history written before the bridge started
                        first_file = False
                        current, partial = newest, ""
                chunk = fh.readline() if fh is not None else ""
                if not chunk:
                    time.sleep(0.25)
                    continue
                partial += chunk
                if not partial.endswith("\n"):
                    continue  # the line is still being written
                line, partial = partial.rstrip("\r\n"), ""
                match = _LOG_REQUEST_RE.search(line)
                if match:
                    self._on_log_request(_strip_quotes(match.group(1)), _strip_quotes(match.group(2)))
            except Exception as exc:
                print(f"[LOG-WATCHER] {exc}")
                time.sleep(1.0)
        if fh is not None:
            fh.close()

    def _on_log_request(self, invoker, text):
        if not text.startswith(("!", "/")) or _is_bot_nick(invoker) or _is_bridge_nick(invoker):
            return
        time.sleep(0.35)  # give the chat connections time to register the same message
        key = normalize_cmd_key(invoker, text)
        with self.lock:
            marked = self._chat_marks.get(key)
        if marked is not None and time.time() - marked <= CHAT_DEDUP_WINDOW:
            return  # it was a channel/server message, already handled there
        wanted = invoker.strip().lower()
        for attempt in range(2):
            clients = self.query_clients() or {}
            match = next(((clid, c) for clid, c in clients.items() if c["nick"].strip().lower() == wanted), None)
            if match:
                clid, info = match
                print(f"[PM/LOG] Intercepted user '{invoker}': {text}")
                self.submit_command(text, invoker, info["cid"], "pm", clid)
                return
            time.sleep(0.2)
        print(f"[PM/LOG] Could not resolve client id for '{invoker}', command skipped.")

    # ----- lifecycle ------------------------------------------------------------
    def _check_auto_leave(self):
        now = time.time()
        with self.lock:
            leaving = [bot for bot in self.bots.values()
                       if not bot.is_main and bot.empty_since is not None
                       and now - bot.empty_since >= AUTO_LEAVE_SECONDS]
        for bot in leaving:
            print(f"[AUTO-LEAVE] Channel empty timeout reached. Disconnecting temporary bot {bot.name}...")
            self.cleanup_bot(bot.bot_id)

    def _check_playback(self):
        with self.lock:
            playing = [bot for bot in self.bots.values() if bot.current_item is not None]
        for bot in playing:
            if time.time() < bot.next_check_at:
                continue
            seq = bot.play_seq
            try:
                status = self.api.call("song", bot_id=bot.bot_id, timeout=2)
            except AudioBotUnavailable:
                bot.next_check_at = time.time() + 3  # API down: do not skip tracks
                continue
            except AudioBotError:
                status = None  # nothing is playing
            if isinstance(status, dict):
                position, length = _to_float(status.get("Position")), _to_float(status.get("Length"))
                if position > 0.5:
                    bot.seen_playing = True
                    bot.failed_starts = 0
                if status.get("Paused") or length <= 0:
                    delay = 5.0
                else:  # poll rarely in the middle of a track, often near its end
                    delay = min(10.0, max(1.0, length - position - 1.0))
                bot.next_check_at = time.time() + delay
                continue

            item = bot.current_item
            if item is None or bot.play_seq != seq:
                continue
            title = item.get("title")
            if bot.is_radio:
                print(f"[RADIO] Stream stopped on bot {bot.name}: {title}")
                self._stop_playback(bot, clear_queue=False)
                problem = "Радиопоток прервался" if bot.seen_playing else "Радиостанция не отвечает"
                self.send_channel_msg(f"⚠️ {problem}: {title}", cid=bot.cid)
                continue
            if not bot.seen_playing:  # stopped before any progress: broken stream
                bot.failed_starts += 1
                if bot.failed_starts >= MAX_FAILED_STARTS:
                    print(f"[QUEUE] {bot.failed_starts} tracks in a row failed on bot {bot.name}, stopping.")
                    bot.failed_starts = 0
                    self._stop_playback(bot)
                    self.send_channel_msg("⚠️ Треки не воспроизводятся (несколько подряд). "
                                          "Воспроизведение остановлено.", cid=bot.cid)
                    continue
            print(f"[QUEUE] Bot {bot.name} (ID {bot.bot_id}) finished track: {title}")
            outcome, _played = self._advance(bot, expected_seq=seq, announce=True)
            if outcome == "finished":
                self.send_channel_msg("⏹️ Очередь треков завершена.", cid=bot.cid)

    def playback_and_lifecycle_loop(self):
        last_sync = 0.0
        while not self._stopped.is_set():
            try:
                triggered = self._sync_wanted.wait(timeout=1.0)
                if triggered:
                    self._sync_wanted.clear()
                if triggered or time.time() - last_sync >= SYNC_INTERVAL:
                    last_sync = time.time()
                    self.sync_channels_and_bots()
                self._check_auto_leave()
                self._check_playback()
            except Exception:
                traceback.print_exc()
                time.sleep(1.0)

    # ----- main loop --------------------------------------------------------------
    def connect_events(self):
        print(f"[TS3] Connecting Event Stream to {self.host}:{self.port}...")
        conn = QueryConnection(self.host, self.port, self.user, self.password,
                               protocol=self.protocol, server_id=self.server_id)
        conn.open("YandexBridge")
        try:
            for command in (f"servernotifyregister event=textchannel id={conn.cid}",
                            "servernotifyregister event=textserver",
                            "servernotifyregister event=textprivate",
                            "servernotifyregister event=channel id=0",
                            "servernotifyregister event=server"):
                reply = conn.request(command)
                if not reply.ok:
                    raise QueryError(f"{command}: {reply.message} (error id={reply.error_id})")
        except Exception:
            conn.close()
            raise
        conn.settimeout(1.0)
        if self._stopped.is_set():
            conn.close()
            return
        old, self.event_conn = self.event_conn, conn
        self._default_cid = conn.cid
        if old is not None:
            old.close()
        print(f"[TS3] Connected and listening to channel events (default channel #{conn.cid}).")
        self.sync_channels_and_bots()

    def _drop_event_conn(self):
        conn, self.event_conn = self.event_conn, None
        if conn is not None:
            conn.close()

    def stop(self):
        """Stop all loops and close every ServerQuery connection."""
        self._stopped.set()
        for thread in self._threads:
            thread.join(timeout=5)
        self._drop_event_conn()
        self.cmd_client.shutdown()
        with self.lock:
            listeners = list(self.chan_listeners.values())
            self.chan_listeners.clear()
        for listener in listeners:
            listener.close()
        if self._stream_server is not None:
            self._stream_server.shutdown()
            self._stream_server.server_close()

    def run(self):
        self._stream_server = start_stream_server(STREAM_HOST, self.stream_port)
        self.init_ym()
        for target, name in ((self._command_worker, "command-worker"),
                             (self.playback_and_lifecycle_loop, "lifecycle"),
                             (self._log_watcher_loop, "log-watcher")):
            thread = threading.Thread(target=target, daemon=True, name=name)
            thread.start()
            self._threads.append(thread)

        backoff = 2.0
        last_ping = time.time()
        while not self._stopped.is_set():
            conn = self.event_conn
            if conn is None:
                try:
                    self.connect_events()
                    backoff, last_ping = 2.0, time.time()
                except QueryAuthError as exc:
                    print(f"[TS3] ServerQuery login rejected: {exc}. Check the serveradmin password "
                          f"(bridge_config.json, server/credentials.txt or TS3_QUERY_PASSWORD).")
                except Exception as exc:
                    hint = "" if self.password else " (the serveradmin password is not configured)"
                    print(f"[TS3] Event connection failed: {exc}{hint}")
                if self.event_conn is None:
                    self._stopped.wait(backoff)
                    backoff = min(backoff * 2, 60.0)
                continue
            try:
                line = conn.read_line()
            except socket.timeout:
                if time.time() - last_ping > 60:
                    last_ping = time.time()
                    if not self._send_on_event_conn("version"):  # keep-alive
                        self._drop_event_conn()
                continue
            except Exception as exc:
                if self._stopped.is_set():
                    break
                print(f"[BRIDGE] Event connection error: {exc}")
                line = None
            if line is None:
                if self._stopped.is_set():
                    break
                print("[BRIDGE] Event connection lost, reconnecting...")
                self._drop_event_conn()
                self._stopped.wait(2)
                continue
            try:
                self._handle_event_line(line)
            except Exception:
                traceback.print_exc()


# ---------------------------------------------------------------------------
# Diagnostics: python ym_bridge.py --check  (used by the installers and "vibespeak check")
# ---------------------------------------------------------------------------
EXIT_OK, EXIT_FAILED, EXIT_REJECTED, EXIT_UNREACHABLE, EXIT_REGION = 0, 1, 2, 3, 4


def query_server_version(cfg):
    """Log in to ServerQuery with cfg. -> (exit code, {"version", "platform", "protocol"} or error text)"""
    address = f"{cfg['host']}:{cfg['query_port']}"
    if not cfg["password"]:
        return EXIT_REJECTED, "ServerQuery: пароль serveradmin не задан"
    conn = QueryConnection(cfg["host"], cfg["query_port"], cfg["user"], cfg["password"],
                           protocol=cfg["query_protocol"], server_id=cfg["server_id"], timeout=8.0)
    for attempt in range(2):  # one retry: a busy server sometimes drops a fresh session
        try:
            conn.open(f"VibeSpeakCheck{random.randint(100, 999)}")  # unique: the last check may still be listed
            info = next((e for e in conn.request("version").entries() if "version" in e), {})
            return EXIT_OK, {"version": info.get("version", "?"), "platform": info.get("platform", ""),
                             "protocol": conn.protocol}
        except QueryAuthError as exc:
            return EXIT_REJECTED, f"ServerQuery {address}: вход отклонён — {exc}"
        except (ConnectionRefusedError, socket.gaierror) as exc:
            return EXIT_UNREACHABLE, f"ServerQuery {address}: нет соединения ({conn.protocol}) — {exc}"
        except Exception as exc:
            if attempt:
                return EXIT_UNREACHABLE, (f"ServerQuery {address}: нет соединения ({conn.protocol}) — "
                                          f"{exc or type(exc).__name__}")
            time.sleep(2)
        finally:
            conn.close()


def check_query(cfg):
    """Log in to ServerQuery with cfg. -> (exit code, message)"""
    code, info = query_server_version(cfg)
    if code != EXIT_OK:
        return code, info
    return EXIT_OK, (f"ServerQuery {cfg['host']}:{cfg['query_port']}: вход выполнен (TeamSpeak {info['version']} "
                     f"{info['platform']}, протокол {info['protocol']})").replace(" ,", ",")


def check_audiobot(cfg):
    try:
        bots = AudioBotApi(cfg["api_url"]).call("bot", "list", timeout=3)
    except AudioBotUnavailable:
        return EXIT_UNREACHABLE, f"TS3AudioBot Web API ({cfg['api_url']}): не отвечает — TS3AudioBot не запущен?"
    except AudioBotError as exc:
        return EXIT_FAILED, f"TS3AudioBot Web API: ошибка — {exc}"
    count = len(bots) if isinstance(bots, list) else "?"
    return EXIT_OK, f"TS3AudioBot Web API: отвечает (ботов: {count})"


def check_token():
    """Yandex Music access with the configured token (or anonymously). EXIT_REGION: blocked in this country."""
    if yandex_music is None:
        return EXIT_FAILED, "Яндекс.Музыка: библиотека yandex-music не установлена (pip install -r requirements.txt)"
    token = read_yandex_token()
    try:
        client = make_yandex_client(token, load_config(quiet=True).get("yandex_proxy"))
    except Exception as exc:
        name = type(exc).__name__
        if "451" in str(exc):
            return EXIT_REGION, "Яндекс.Музыка: " + yandex_error_text(exc)
        if token and (name in ("UnauthorizedError", "InvalidBearerError") or "401" in str(exc) or "403" in str(exc)):
            return EXIT_REJECTED, "Яндекс.Музыка: токен отклонён — получите новый"
        return EXIT_UNREACHABLE, f"Яндекс.Музыка: сервис недоступен ({str(exc)[:150] or name})"
    if not token:
        return EXIT_FAILED, "Яндекс.Музыка: доступна, но токен не задан — будут играть только 30-секундные отрывки"
    me = getattr(client, "me", None)
    account = getattr(me, "account", None)
    login = getattr(account, "login", None) or getattr(account, "display_name", None) or "?"
    plus = getattr(getattr(me, "plus", None), "has_plus", None)
    plus_text = {True: "есть", False: "нет"}.get(plus, "неизвестно")
    return EXIT_OK, f"Яндекс.Музыка: токен принят (аккаунт {login}, Яндекс Плюс: {plus_text})"


def create_admin_key(cfg):
    """New one-time privilege key for the "Server Admin" group. -> (exit code, key or error)"""
    conn = QueryConnection(cfg["host"], cfg["query_port"], cfg["user"], cfg["password"],
                           protocol=cfg["query_protocol"], server_id=cfg["server_id"], timeout=8.0)
    try:
        conn.open(f"VibeSpeakSetup{random.randint(100, 999)}")
        groups = conn.request("servergrouplist").entries()
        sgid = next((g.get("sgid") for g in groups if g.get("name") == "Server Admin" and g.get("type") == "1"), "6")
        reply = conn.request(f"privilegekeyadd tokentype=0 tokenid1={sgid} tokenid2=0 "
                             f"tokendescription={ts3_escape('VibeSpeak setup')}")
        if not reply.ok:  # servers before 3.0.13 call it tokenadd
            reply = conn.request(f"tokenadd tokentype=0 tokenid1={sgid} tokenid2=0")
        token = reply.value("token")
        if not reply.ok or not token:
            return EXIT_FAILED, f"не удалось создать ключ: {reply.message}"
        return EXIT_OK, token
    except QueryAuthError as exc:
        return EXIT_REJECTED, f"вход отклонён — {exc}"
    except Exception as exc:
        return EXIT_UNREACHABLE, f"нет соединения — {exc or type(exc).__name__}"
    finally:
        conn.close()


class _TeeStream:
    """Duplicates console output into a log file (rotated at 5 MB, one old copy is kept)."""

    def __init__(self, stream, path, max_bytes=5 * 1024 * 1024):
        self.stream = stream
        self.path = path
        self.max_bytes = max_bytes
        self.lock = threading.Lock()
        self.fh = None
        self._open()

    def _open(self):
        try:
            if os.path.exists(self.path) and os.path.getsize(self.path) > self.max_bytes:
                os.replace(self.path, self.path + ".1")
        except OSError:
            pass  # Windows: another program keeps the file open, keep appending
        self.fh = open(self.path, "a", encoding="utf-8", errors="replace")

    def write(self, text):
        with self.lock:
            if self.stream is not None:
                try:
                    self.stream.write(text)
                except (OSError, ValueError):
                    self.stream = None  # no console (hidden window, service)
            self.fh.write(text)
            if "\n" in text:
                self.fh.flush()
                if self.fh.tell() > self.max_bytes:
                    self.fh.close()
                    self._open()
        return len(text)

    def flush(self):
        with self.lock:
            self.fh.flush()
            if self.stream is not None:
                try:
                    self.stream.flush()
                except (OSError, ValueError):
                    self.stream = None


def run_checks(query=True, audiobot=True, token=True):
    """Print a diagnostic report; the exit code is the ServerQuery result (the part the bridge needs)."""
    cfg = load_config(quiet=True)
    marks = {EXIT_OK: "✅", EXIT_FAILED: "⚠️ ", EXIT_REJECTED: "❌", EXIT_UNREACHABLE: "❌", EXIT_REGION: "❌"}
    result = EXIT_OK
    if query:
        result, message = check_query(cfg)
        print(f"{marks[result]} {message}")
    if audiobot:
        code, message = check_audiobot(cfg)
        print(f"{marks[code]} {message}")
    if token:
        code, message = check_token()
        print(f"{marks[code] if code != EXIT_UNREACHABLE else '⚠️ '} {message}")
        if not query:
            result = code
    return result


def main(argv=None):
    parser = argparse.ArgumentParser(
        description="VibeSpeak: Yandex Music, radio and multi-bot bridge for TS3AudioBot.")
    parser.add_argument("--check", action="store_true",
                        help="check ServerQuery login, TS3AudioBot Web API and Yandex Music token, then exit")
    parser.add_argument("--check-query", action="store_true", help="check only the ServerQuery login")
    parser.add_argument("--check-token", action="store_true", help="check only the Yandex Music token")
    parser.add_argument("--server-version", action="store_true",
                        help="print the TeamSpeak server version (e.g. 3.13.7 or 6.0.0-beta14), then exit")
    parser.add_argument("--create-admin-key", action="store_true",
                        help="print a new one-time privilege key for the Server Admin group")
    parser.add_argument("--log-file", metavar="PATH", help="also write the log to PATH (rotated at 5 MB)")
    parser.add_argument("--version", action="version", version=f"VibeSpeak {__version__}")
    args = parser.parse_args(argv)
    try:
        sys.stdout.reconfigure(encoding="utf-8", errors="replace", line_buffering=True)
    except (AttributeError, ValueError):
        pass
    if args.check or args.check_query or args.check_token:
        return run_checks(query=args.check or args.check_query, audiobot=args.check,
                          token=args.check or args.check_token)
    if args.server_version:
        code, info = query_server_version(load_config(quiet=True))
        print(info["version"] if code == EXIT_OK else info)
        return code
    if args.create_admin_key:
        code, result = create_admin_key(load_config(quiet=True))
        print(result if code == EXIT_OK else f"Ключ привилегий: {result}")
        return code
    if args.log_file:
        os.makedirs(os.path.dirname(os.path.abspath(args.log_file)), exist_ok=True)
        sys.stdout = _TeeStream(sys.stdout, args.log_file)
        sys.stderr = sys.stdout

    cfg = load_config()
    print(f"[CONFIG] Starting VibeSpeak Bridge: Host={cfg['host']}, Port={cfg['query_port']}, "
          f"User={cfg['user']}, Voice={cfg['voice_address']}")
    if not cfg["password"]:
        print("[CONFIG] WARNING: serveradmin password is not set (bridge_config.json, "
              "server/credentials.txt or TS3_QUERY_PASSWORD).")
    print(f"[CONFIG] VibeSpeak {__version__}")
    bridge = TS3Bridge(cfg)
    try:
        bridge.run()
    except KeyboardInterrupt:
        bridge.stop()
        print("[BRIDGE] Stopped.")
    return EXIT_OK


if __name__ == "__main__":
    sys.exit(main())
