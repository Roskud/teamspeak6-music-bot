"""Test doubles: a tiny TeamSpeak ServerQuery server, the TS3AudioBot Web API and Yandex Music.

They implement only what ym_bridge.py uses, but follow the real wire formats:
"\\n\\r" line endings, ServerQuery escaping, the 1024-byte text message limit,
TS3AudioBot API paths and its "User <nick> requested: !cmd" log lines.
"""
import http.client
import http.server
import json
import os
import socketserver
import threading
import time
import urllib.parse
from types import SimpleNamespace

_ESC = {"\\": "\\\\", "/": "\\/", " ": "\\s", "|": "\\p", "\n": "\\n", "\t": "\\t"}
_UNESC = {"\\": "\\", "/": "/", "s": " ", "p": "|", "n": "\n", "t": "\t", "r": "\r"}


def esc(text):
    return "".join(_ESC.get(ch, ch) for ch in str(text))


def unesc(text):
    out, i = [], 0
    while i < len(text):
        if text[i] == "\\" and i + 1 < len(text):
            out.append(_UNESC.get(text[i + 1], text[i + 1]))
            i += 2
        else:
            out.append(text[i])
            i += 1
    return "".join(out)


def parse(rest):
    params, positional = {}, []
    for token in rest.split(" "):
        if not token:
            continue
        if "=" in token:
            key, _, value = token.partition("=")
            params[key] = unesc(value)
        else:
            positional.append(unesc(token))
    return params, positional


class FakeTeamSpeak:
    """ServerQuery server with voice clients that tests can move around and make talk."""

    def __init__(self, password="secret", default_cid=1, channels=(1, 5, 7), fragment=False):
        self.password = password
        self.default_cid = default_cid
        self.channels = {cid: f"Channel {cid}" for cid in channels}
        self.maxclients = {}              # cid -> slot limit (-1: unlimited)
        self.fragment = fragment          # send byte by byte: exercises split UTF-8 sequences
        self.lock = threading.RLock()
        self.clients = {}                 # clid -> {nick, cid, type, dbid, session}
        self.sessions = set()
        self.channel_log = []             # (cid, sender nick, text) sent by query clients
        self.private_log = []             # (target clid, sender nick, text)
        self.perm_log = []                # (cldbid, permsid, value)
        self.command_log = []             # (session clid, raw line)
        self.voice_hooks = []             # callables(mode, cid, target, sender_clid, text)
        self._next_clid = 1
        self._next_dbid = 100
        ts = self

        class Handler(socketserver.BaseRequestHandler):
            def handle(self):
                _Session(ts, self.request).run()

        self.server = socketserver.ThreadingTCPServer(("127.0.0.1", 0), Handler)
        self.server.daemon_threads = True
        self.port = self.server.server_address[1]
        threading.Thread(target=self.server.serve_forever, daemon=True).start()

    def stop(self):
        self.server.shutdown()
        self.server.server_close()
        for session in list(self.sessions):
            session.close()

    # ----- world manipulation used by tests and FakeAudioBot ------------------
    def add_client(self, nick, cid=None, ctype=0, session=None):
        with self.lock:
            clid = self._next_clid
            self._next_clid += 1
            self._next_dbid += 1
            cid = cid or self.default_cid
            self.clients[clid] = {"nick": nick, "cid": cid, "type": ctype, "dbid": self._next_dbid,
                                  "session": session}
        if ctype == 0:
            self._notify("server", f"notifycliententerview cfid=0 ctid={cid} reasonid=0 clid={clid} "
                                   f"client_nickname={esc(nick)} client_type=0")
        return clid

    def remove_client(self, clid, reasonid=8):
        with self.lock:
            info = self.clients.pop(clid, None)
        if info and info["type"] == 0:
            self._notify("server", f"notifyclientleftview cfid={info['cid']} ctid=0 reasonid={reasonid} clid={clid}")

    def move_client(self, clid, cid, reasonid=1, invoker=0):
        with self.lock:
            info = self.clients.get(clid)
            if info is None:
                return 512
            if cid not in self.channels:
                return 768
            if info["cid"] == cid:
                return 770
            info["cid"] = cid
            invoker_name = self.clients.get(invoker, {}).get("nick", "admin")
        self._notify("channel", f"notifyclientmoved ctid={cid} reasonid={reasonid} invokerid={invoker} "
                                f"invokername={esc(invoker_name)} invokeruid=x clid={clid}")
        return 0

    def rename(self, clid, nick):
        with self.lock:
            if any(c["nick"] == nick for k, c in self.clients.items() if k != clid):
                return False
            self.clients[clid]["nick"] = nick
            return True

    def say(self, clid, text, targetmode=2, target=None):
        """A voice client (human) writes in chat: channel (2), server (3) or private (1)."""
        with self.lock:
            sender = self.clients[clid]
            cid = sender["cid"]
            sessions = list(self.sessions)
        line = (f"notifytextmessage targetmode={targetmode} msg={esc(text)} invokerid={clid} "
                f"invokername={esc(sender['nick'])} invokeruid=uid{clid}")
        if targetmode == 1:
            line = line.replace(" msg=", f" target={target} msg=", 1)
        for session in sessions:
            if session.receives(targetmode, cid, target, "text"):
                session.send_line(line)
        for hook in self.voice_hooks:
            hook(targetmode, cid, target, clid, text)

    def nick(self, clid):
        with self.lock:
            return self.clients.get(clid, {}).get("nick")

    def channel_texts(self, cid):
        with self.lock:
            return [text for c, _nick, text in self.channel_log if c == cid]

    def private_texts(self, clid):
        with self.lock:
            return [text for c, _nick, text in self.private_log if c == clid]

    def _notify(self, event, line):
        with self.lock:
            sessions = list(self.sessions)
        for session in sessions:
            if event in session.registered:
                session.send_line(line)


class _Session:
    def __init__(self, ts, sock):
        self.ts = ts
        self.sock = sock
        self.send_lock = threading.Lock()
        self.logged_in = False
        self.clid = None
        self.registered = set()
        self.closed = False

    # ----- delivery -------------------------------------------------------------
    def receives(self, targetmode, cid, target, _kind):
        with self.ts.lock:
            me = self.ts.clients.get(self.clid)
        if me is None:
            return False
        if targetmode == 2:
            return "textchannel" in self.registered and me["cid"] == cid
        if targetmode == 3:
            return "textserver" in self.registered
        return "textprivate" in self.registered and target == self.clid

    def send_raw(self, data):
        with self.send_lock:
            if self.closed:
                return
            try:
                if self.ts.fragment:
                    for i in range(len(data)):
                        self.sock.sendall(data[i:i + 1])
                else:
                    self.sock.sendall(data)
            except OSError:
                self.closed = True

    def send_line(self, line):
        self.send_raw((line + "\n\r").encode("utf-8"))

    def ok(self):
        self.send_line("error id=0 msg=ok")

    def err(self, error_id, message):
        self.send_line(f"error id={error_id} msg={esc(message)}")

    def close(self):
        self.closed = True
        try:
            self.sock.close()
        except OSError:
            pass

    # ----- protocol -------------------------------------------------------------
    def run(self):
        with self.ts.lock:
            self.ts.sessions.add(self)
        self.send_raw(b'TS3\n\rWelcome to the TeamSpeak 3 ServerQuery interface, type "help" for a list of '
                      b'commands and "help <command>" for information on a specific command.\n\r')
        buf = b""
        try:
            while not self.closed:
                data = self.sock.recv(4096)
                if not data:
                    break
                buf += data
                while b"\n" in buf:
                    raw, _, buf = buf.partition(b"\n")
                    line = raw.decode("utf-8").strip()
                    if line:
                        self.handle(line)
        except OSError:
            pass
        finally:
            with self.ts.lock:
                self.ts.sessions.discard(self)
                if self.clid is not None:
                    self.ts.clients.pop(self.clid, None)

    def handle(self, line):
        ts = self.ts
        with ts.lock:
            ts.command_log.append((self.clid, line))
        name, _, rest = line.partition(" ")
        params, positional = parse(rest)
        if name == "login":
            user, password = (positional + ["", ""])[:2]
            if user == "serveradmin" and password == ts.password:
                self.logged_in = True
                return self.ok()
            return self.err(520, "invalid loginname or password")
        if name == "quit":
            self.ok()
            return self.close()
        if name == "version":
            self.send_line("version=3.13.7 build=1 platform=Linux")
            return self.ok()
        if not self.logged_in:
            return self.err(518, "not logged in")
        if name == "use":
            if self.clid is None:
                self.clid = ts.add_client(f"serveradmin from 127.0.0.1:{id(self) % 65535}", ctype=1, session=self)
            return self.ok()
        if self.clid is None:
            return self.err(1024, "invalid serverID")
        with ts.lock:
            me = ts.clients[self.clid]
        if name == "clientupdate":
            if "client_nickname" in params and not ts.rename(self.clid, params["client_nickname"]):
                return self.err(513, "nickname is already in use")
            return self.ok()
        if name == "whoami":
            self.send_line(f"virtualserver_status=online virtualserver_id=1 virtualserver_port=9987 "
                           f"client_id={self.clid} client_channel_id={me['cid']} client_nickname={esc(me['nick'])} "
                           f"client_database_id=1 client_login_name=serveradmin "
                           f"client_unique_identifier=serveradmin client_origin_server_id=0")
            return self.ok()
        if name == "servernotifyregister":
            self.registered.add(params.get("event", ""))
            return self.ok()
        if name == "clientlist":
            with ts.lock:
                entries = [f"clid={clid} cid={c['cid']} client_database_id={c['dbid']} "
                           f"client_nickname={esc(c['nick'])} client_type={c['type']}"
                           for clid, c in sorted(ts.clients.items())]
            self.send_line("|".join(entries))
            return self.ok()
        if name == "clientinfo":
            with ts.lock:
                c = ts.clients.get(int(params.get("clid", 0)))
            if c is None:
                return self.err(512, "invalid clientID")
            self.send_line(f"cid={c['cid']} client_nickname={esc(c['nick'])} client_type={c['type']}")
            return self.ok()
        if name == "channellist":
            limits = "-limits" in positional
            self.send_line("|".join(f"cid={cid} pid=0 channel_order=0 channel_name={esc(n)}"
                                    + (f" channel_maxclients={ts.maxclients.get(cid, -1)}" if limits else "")
                                    for cid, n in sorted(ts.channels.items())))
            return self.ok()
        if name == "channeledit":
            cid = int(params.get("cid", 0))
            if cid not in ts.channels:
                return self.err(768, "invalid channelID")
            if "channel_maxclients" in params:
                with ts.lock:
                    ts.maxclients[cid] = int(params["channel_maxclients"])
            return self.ok()
        if name == "clientkick":
            target = int(params.get("clid", 0))
            with ts.lock:
                if target not in ts.clients:
                    return self.err(512, "invalid clientID")
                victim = ts.clients[target].get("session")
            ts.remove_client(target, reasonid=5)
            if victim is not None:
                victim.clid = None
                victim.close()
            return self.ok()
        if name == "clientmove":
            target = int(params.get("clid", 0))
            code = ts.move_client(target, int(params.get("cid", 0)),
                                  reasonid=0 if target == self.clid else 1, invoker=self.clid)
            messages = {512: "invalid clientID", 768: "invalid channelID", 770: "already member of channel"}
            return self.ok() if code == 0 else self.err(code, messages[code])
        if name == "servergrouplist":
            self.send_line("sgid=1 name=Guest\\sServer\\sQuery type=2|sgid=6 name=Server\\sAdmin type=1|"
                           "sgid=8 name=Guest type=1")
            return self.ok()
        if name == "privilegekeyadd":
            with ts.lock:
                ts.perm_log.append((0, f"privilegekey:{params.get('tokenid1')}", 0))
            self.send_line("token=FakeKey+123")
            return self.ok()
        if name == "clientaddperm":
            with ts.lock:
                ts.perm_log.append((int(params["cldbid"]), params["permsid"], int(params["permvalue"])))
            return self.ok()
        if name == "sendtextmessage":
            text = params.get("msg", "")
            if len(esc(text).encode("utf-8")) > 1024:
                return self.err(1541, "parameter invalid size")
            mode = int(params.get("targetmode", 2))
            if mode == 2:
                with ts.lock:
                    ts.channel_log.append((me["cid"], me["nick"], text))
                    sessions = list(ts.sessions)
                line = (f"notifytextmessage targetmode=2 msg={esc(text)} invokerid={self.clid} "
                        f"invokername={esc(me['nick'])} invokeruid=serveradmin")
                for session in sessions:
                    if session is not self and session.receives(2, me["cid"], None, "text"):
                        session.send_line(line)
                return self.ok()
            if mode == 1:
                target = int(params.get("target", 0))
                with ts.lock:
                    if target not in ts.clients:
                        return self.err(512, "invalid clientID")
                    ts.private_log.append((target, me["nick"], text))
                return self.ok()
            return self.ok()
        return self.err(256, "command not found")


class FakeAudioBot:
    """TS3AudioBot Web API. Bot 0 ("🎵 VibeSpeak") sits in the default channel."""

    def __init__(self, ts, log_dir, connect_delay=0.3, track_length=2.0):
        self.ts = ts
        self.log_path = os.path.join(log_dir, "ts3audiobot_2026-01-01_00_00_00.log")
        open(self.log_path, "a", encoding="utf-8").close()
        self.connect_delay = connect_delay
        self.track_length = track_length
        self.song_delay = 0.0        # > bridge timeout: simulates an unreachable API
        self.lock = threading.RLock()
        self.calls = []              # (bot id or None, words)
        self.redirects = []          # (bot id, Location of the bridge stream URL)
        self.bots = {0: self._new_bot(ts.add_client("🎵 VibeSpeak", ts.default_cid))}
        ts.voice_hooks.append(self._on_voice_message)
        api = self

        class Handler(http.server.BaseHTTPRequestHandler):
            def do_GET(self):
                api._handle(self)

            def log_message(self, *args):
                pass

        self.server = http.server.ThreadingHTTPServer(("127.0.0.1", 0), Handler)
        self.server.daemon_threads = True
        self.port = self.server.server_address[1]
        threading.Thread(target=self.server.serve_forever, daemon=True).start()

    @staticmethod
    def _new_bot(clid):
        return {"clid": clid, "playing": None, "paused_at": None, "paused_total": 0.0, "volume": 50.0, "avatar": None}

    def stop(self):
        self.server.shutdown()
        self.server.server_close()

    def words(self, bot_id=None):
        with self.lock:
            return [w for b, w in self.calls if bot_id is None or b == bot_id]

    def plays(self, bot_id=None):
        return [w[1] for w in self.words(bot_id) if w[0] == "play"]

    def bot_by_clid(self, clid):
        with self.lock:
            return next((bid for bid, b in self.bots.items() if b["clid"] == clid), None)

    # ----- TS3AudioBot behaviour ---------------------------------------------------
    def _on_voice_message(self, mode, cid, target, sender_clid, text):
        """Like TS3AudioBot: log every '!' message any bot client receives."""
        if not text.lstrip().startswith("!"):
            return
        with self.lock:
            receivers = []
            for bid, bot in self.bots.items():
                bot_cid = self.ts.clients.get(bot["clid"], {}).get("cid")
                if (mode == 2 and bot_cid == cid) or mode == 3 or (mode == 1 and target == bot["clid"]):
                    receivers.append(bid)
        nick = self.ts.nick(sender_clid)
        for bid in receivers:
            self.log_line(f"2026-01-01 00:00:00.0000| INFO|{bid}|Bot User {nick} requested: {text.lstrip()}")

    def log_line(self, text):
        with open(self.log_path, "a", encoding="utf-8") as fh:
            fh.write(text + "\n")

    def _elapsed(self, bot):
        playing = bot["playing"]
        end = bot["paused_at"] or time.time()
        return end - playing["started"] - bot["paused_total"]

    def _handle(self, request):
        path = request.path
        if path.startswith("/api"):
            path = path[4:]
        bot_id = None
        if path.startswith("/bot/use/"):
            rest = path[len("/bot/use/"):]
            bot_id_str, _, inner = rest.partition("/")
            bot_id = int(bot_id_str)
            path = inner[1:-1] if inner.startswith("(") and inner.endswith(")") else inner
        words = [urllib.parse.unquote(part) for part in path.split("/") if part]
        with self.lock:
            self.calls.append((bot_id, words))
        status, body = self._dispatch(bot_id, words)
        payload = json.dumps(body).encode("utf-8") if body is not None else b""
        try:
            request.send_response(status)
            request.send_header("Content-Type", "application/json")
            request.send_header("Content-Length", str(len(payload)))
            request.end_headers()
            request.wfile.write(payload)
        except (BrokenPipeError, ConnectionResetError):
            pass  # the bridge gave up waiting (simulated outage)

    @staticmethod
    def _error(message):
        return 422, {"ErrorCode": 0, "ErrorMessage": message, "ErrorName": "CommandError"}

    def _dispatch(self, bot_id, words):
        if words[:3] == ["bot", "connect", "to"] and bot_id is None:
            with self.lock:
                new_id = max(self.bots) + 1
                self.bots[new_id] = self._new_bot(None)
            timer = threading.Timer(self.connect_delay, self._finish_connect, args=(new_id,))
            timer.daemon = True
            timer.start()
            return 200, {"Id": new_id, "Name": None, "Server": words[3], "Status": 1}
        if words[:2] == ["bot", "list"] and bot_id is None:
            with self.lock:
                return 200, [{"Id": bid, "Name": None, "Server": "127.0.0.1", "Status": 2} for bid in self.bots]
        with self.lock:
            bot = self.bots.get(bot_id)
        if bot is None:
            return self._error("bot does not exist")
        if words[:2] == ["bot", "name"]:
            if bot["clid"] is None:
                return self._error("not connected")
            return (204, None) if self.ts.rename(bot["clid"], words[2]) else self._error("nickname in use")
        if words[:2] == ["bot", "disconnect"]:
            with self.lock:
                self.bots.pop(bot_id, None)
            if bot["clid"] is not None:
                self.ts.remove_client(bot["clid"], reasonid=8)
            return 204, None
        if words[:2] == ["bot", "avatar"]:
            bot["avatar"] = words[3] if words[2] == "set" else None
            return 204, None
        if words[0] == "play":
            self._check_redirect(bot_id, words[1])
            with self.lock:
                bot.update(playing={"url": words[1], "started": time.time(), "length": self.track_length},
                           paused_at=None, paused_total=0.0)
            return 204, None
        if words[0] == "song":
            time.sleep(self.song_delay)
            with self.lock:
                if bot["playing"] is None or self._elapsed(bot) >= bot["playing"]["length"]:
                    bot["playing"] = None
                    return self._error("There is nothing on right now...")
                return 200, {"Title": "x", "AudioType": "media", "Link": bot["playing"]["url"],
                             "Position": self._elapsed(bot), "Length": bot["playing"]["length"],
                             "Paused": bot["paused_at"] is not None}
        if words[0] == "stop":
            bot["playing"] = None
            return 204, None
        if words[0] == "pause":
            with self.lock:
                if bot["paused_at"] is None:
                    bot["paused_at"] = time.time()
                else:
                    bot["paused_total"] += time.time() - bot["paused_at"]
                    bot["paused_at"] = None
            return 204, None
        if words[0] == "volume":
            if len(words) > 1:
                bot["volume"] = float(words[1])
                return 204, None
            return 200, {"Value": bot["volume"]}
        return self._error("unknown command")

    def _finish_connect(self, bot_id):
        clid = self.ts.add_client("VibeSpeak", self.ts.default_cid)
        with self.lock:
            if bot_id in self.bots:
                self.bots[bot_id]["clid"] = clid
                return
        self.ts.remove_client(clid)

    def _check_redirect(self, bot_id, url):
        parsed = urllib.parse.urlsplit(url)
        conn = http.client.HTTPConnection(parsed.hostname, parsed.port, timeout=2)
        try:
            conn.request("GET", parsed.path)
            response = conn.getresponse()
            location = response.getheader("Location") if response.status == 302 else None
        except OSError:
            location = None
        finally:
            conn.close()
        with self.lock:
            self.redirects.append((bot_id, location))


class FakeTrack:
    def __init__(self, track_id, title, artist="Artist", duration_ms=120000, available=True,
                 broken=False, preview=False):
        self.id = str(track_id)
        self.title = title
        self.artists = [SimpleNamespace(name=artist)]
        self.duration_ms = duration_ms
        self.available = available
        self.cover_uri = f"avatars.example/{track_id}/%%"
        self.broken = broken
        self.preview = preview

    def get_download_info(self):
        if self.broken:
            raise RuntimeError("download info unavailable")
        return [FakeDownloadInfo(self, 192, self.preview), FakeDownloadInfo(self, 320, self.preview)]


class FakeDownloadInfo:
    def __init__(self, track, bitrate, preview):
        self.track = track
        self.bitrate_in_kbps = bitrate
        self.preview = preview
        self.codec = "mp3"

    def get_direct_link(self):
        return f"https://cdn.example/{self.track.id}/{self.bitrate_in_kbps}.mp3"


class FakeYandex:
    def __init__(self):
        self.catalog = {}
        self.albums = {}
        self.playlists = {}
        self.searches = []

    def add(self, track):
        self.catalog[track.id] = track
        return track

    def tracks(self, ids):
        return [self.catalog[str(i).split(":")[0]] for i in ids if str(i).split(":")[0] in self.catalog]

    def albums_with_tracks(self, album_id):
        title, tracks = self.albums[str(album_id)]
        return SimpleNamespace(title=title, volumes=[tracks])

    def artists_tracks(self, artist_id, page=0, page_size=20):
        return SimpleNamespace(tracks=list(self.catalog.values())[:page_size])

    def users_playlists(self, kind, user_id=None):
        title, ids = self.playlists[(str(user_id), int(kind))]
        return SimpleNamespace(title=title, tracks=[SimpleNamespace(id=i, track=None) for i in ids])

    def playlist(self, uuid):
        title, ids = self.playlists[uuid]
        return SimpleNamespace(title=title, tracks=[SimpleNamespace(id=i, track=self.catalog[i]) for i in ids])

    def search(self, text):
        self.searches.append(text)
        found = [t for t in self.catalog.values() if text.lower() in t.title.lower()]
        best = SimpleNamespace(type="track", result=found[0]) if found else None
        return SimpleNamespace(best=best, tracks=SimpleNamespace(results=found))
