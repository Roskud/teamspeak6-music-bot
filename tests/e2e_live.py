#!/usr/bin/env python3
"""Live end-to-end check: a real TeamSpeak server with VibeSpeak installed.

A ServerQuery client plays the user: it writes commands in the channel, server and private
chat and checks the answers of the bridge, the real TS3AudioBot and real audio playback.

    python tests/e2e_live.py --password <serveradmin password> [--host 127.0.0.1] [--port 10011]

Exit code 0: every required check passed (optional ones only print warnings).
"""
import argparse
import json
import os
import sys
import time

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
for candidate in (os.path.join(ROOT, "bot"), "/opt/ts3audiobot"):
    if os.path.isfile(os.path.join(candidate, "ym_bridge.py")):
        sys.path.insert(0, candidate)
        break
import ym_bridge as yb  # noqa: E402

FAILURES = []


def report(ok, text, required=True):
    mark = "PASS" if ok else ("FAIL" if required else "WARN")
    print(f"[{mark}] {text}", flush=True)
    if not ok and required:
        FAILURES.append(text)
    return ok


class User:
    """A ServerQuery session acting as a TeamSpeak user."""

    def __init__(self, host, port, password, nick):
        self.conn = yb.QueryConnection(host, port, "serveradmin", password, timeout=10)
        self.conn.open(nick)
        for event in ("textserver", "textprivate"):
            self._register(f"event={event}")
        self.register_channel()
        self.conn.settimeout(0.3)
        self.inbox = []

    def _register(self, event):
        reply = self.conn.request(f"servernotifyregister {event}")
        if not reply.ok:
            print(f"[INFO] servernotifyregister {event}: {reply.message} (id={reply.error_id})", flush=True)

    def register_channel(self):
        self._register(f"event=textchannel id={self.conn.cid}")

    def command(self, text):
        self.conn.settimeout(10)
        try:
            return self.conn.request(text)
        finally:
            self.conn.settimeout(0.3)

    def say(self, text, mode=2, target=None):
        target_part = f" target={target}" if target is not None else ""
        self.conn.send(f"sendtextmessage targetmode={mode}{target_part} msg={yb.ts3_escape(text)}")

    def pump(self, seconds):
        deadline = time.time() + seconds
        while time.time() < deadline:
            try:
                line = self.conn.read_line()
            except OSError:  # socket.timeout
                continue
            if line is None:
                raise RuntimeError("connection closed")
            name, _, rest = line.partition(" ")
            if name == "notifytextmessage":
                params = yb.parse_query_params(rest)
                if params.get("invokerid") != str(self.conn.clid):
                    self.inbox.append(params)

    def wait_for(self, predicate, timeout):
        deadline = time.time() + timeout
        while time.time() < deadline:
            found = [m for m in self.inbox if predicate(m)]
            if found:
                return found
            self.pump(0.3)
        return []

    def clients(self):
        reply = self.command("clientlist")
        return {int(e["clid"]): e for e in reply.entries() if "clid" in e}


def song_status(api, bot_id=0):
    try:
        return api.call("song", bot_id=bot_id, timeout=3)
    except (yb.AudioBotError, yb.AudioBotUnavailable):
        return None


def main():
    try:  # Windows consoles may use a legacy code page
        sys.stdout.reconfigure(encoding="utf-8", errors="replace")
    except (AttributeError, ValueError):
        pass
    parser = argparse.ArgumentParser()
    parser.add_argument("--host", default="127.0.0.1")
    parser.add_argument("--port", type=int, default=10011)
    parser.add_argument("--password", required=True)
    parser.add_argument("--api", default="http://127.0.0.1:58913/api")
    args = parser.parse_args()
    api = yb.AudioBotApi(args.api)

    user = User(args.host, args.port, args.password, "e2e-user")
    default_cid = user.conn.cid
    text_of = lambda m: m.get("msg", "")  # noqa: E731

    # 1. Main bot on the server
    deadline = time.time() + 90
    main_bot = None
    while time.time() < deadline and main_bot is None:
        main_bot = next((clid for clid, c in user.clients().items()
                         if c.get("client_nickname") == yb.MAIN_BOT_NAME), None)
        if main_bot is None:
            time.sleep(1)
    if not report(main_bot is not None, "main bot '🎵 VibeSpeak' is connected to the server"):
        return 1

    # 2. Channel command, answered exactly once
    user.say("!bot list")
    replies = user.wait_for(lambda m: "АКТИВНЫЕ БОТЫ" in text_of(m), 15)
    user.pump(3)
    count = len([m for m in user.inbox if "АКТИВНЫЕ БОТЫ" in text_of(m)])
    report(bool(replies), "!bot list is answered in the channel")
    report(count == 1, f"exactly one answer to !bot list (got {count})")
    report(all(m.get("targetmode") == "2" for m in user.inbox), "no answer leaked into private chat")
    user.inbox.clear()

    # 3. Help text: every part must pass the server's message size limit
    user.say("!help")
    last_line = yb.COMMANDS_HELP_TEXT.split("\n")[-1]
    report(bool(user.wait_for(lambda m: last_line in text_of(m), 15)), "the whole !help text arrives")
    user.inbox.clear()

    # 4. Private message to the bot itself (goes through the TS3AudioBot log watcher)
    user.say("!song", mode=1, target=main_bot)
    replies = user.wait_for(lambda m: m.get("targetmode") == "1" and "ничего не играет" in text_of(m), 15)
    report(bool(replies), "private message to the bot is answered privately")
    user.inbox.clear()

    # 5. Unknown commands stay silent
    user.say("!definitely-not-a-command")
    user.pump(3)
    report(not user.inbox, "unknown command gets no answer")
    user.inbox.clear()

    # 6. Radio: real audio through ffmpeg (stations may be unreachable from CI: try several)
    playing = False
    for station in ("1", "4", "2", "7"):
        user.say(f"!radio {station}")
        if not user.wait_for(lambda m, station=station: f"Включено радио #{station}" in text_of(m), 15):
            report(False, f"!radio {station} is confirmed")
            continue
        for _ in range(20):
            status = song_status(api)
            if isinstance(status, dict) and float(status.get("Position", 0)) > 2:
                playing = True
                break
            time.sleep(1)
        user.inbox.clear()
        if playing:
            print(f"radio #{station} plays: {json.dumps(status, ensure_ascii=False)}")
            break
    report(playing, "radio audio really plays in TS3AudioBot")
    user.say("!stop")
    report(bool(user.wait_for(lambda m: "Воспроизведение остановлено" in text_of(m), 15)), "!stop works")
    user.inbox.clear()

    # 7. Yandex Music (optional: the API may be unavailable from the CI region)
    user.say("!play Кино Группа крови")
    replies = user.wait_for(lambda m: text_of(m).startswith(("▶", "❌", "⚠️", "➕")), 30)
    answer = text_of(replies[0]) if replies else "no answer"
    report(answer.startswith("▶"), f"Yandex Music search and playback: {answer.splitlines()[0]}", required=False)
    user.say("!stop")
    user.pump(2)
    user.inbox.clear()

    # 8. Temporary bot in another channel (server chat command), then auto-leave
    created = user.command("channelcreate channel_name=VibeSpeak\\sE2E channel_flag_permanent=1")
    room = int(created.value("cid", 0)) if created.ok else 0
    if not created.ok:
        print(f"[INFO] channelcreate: {created.message} (id={created.error_id})", flush=True)
    if report(room > 0, "test channel created"):
        user.command(f"clientmove clid={user.conn.clid} cid={room}")
        user.conn.cid = room
        user.register_channel()
        user.say("!bot add", mode=3)
        arrived = user.wait_for(lambda m: "прибыл в канал" in text_of(m), 30)
        report(bool(arrived), "!bot add brings a temporary bot into the channel")
        temp = [c for c in user.clients().values() if c.get("client_nickname", "").startswith("🎵 VibeSpeak #")]
        report(any(int(c["cid"]) == room for c in temp), "temporary bot sits in the test channel")
        # only a query client is in the room: it counts as empty, the bot leaves after ~20 s
        deadline = time.time() + 60
        gone = False
        while time.time() < deadline and not gone:
            time.sleep(2)
            gone = not any(c.get("client_nickname", "").startswith("🎵 VibeSpeak #") for c in user.clients().values())
        report(gone, "temporary bot leaves the empty channel automatically")
        user.command(f"clientmove clid={user.conn.clid} cid={default_cid}")
        user.command(f"channeldelete cid={room} force=1")

    print()
    if FAILURES:
        print(f"{len(FAILURES)} check(s) failed:")
        for failure in FAILURES:
            print(f"  - {failure}")
        return 1
    print("All required live checks passed.")
    return 0


if __name__ == "__main__":
    sys.exit(main())
