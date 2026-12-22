"""End-to-end tests: the real bridge against fake TeamSpeak, TS3AudioBot and Yandex Music."""
import os
import io
import shutil
import socket
import sys
import tempfile
import threading
import time
import unittest
import urllib.request
from types import SimpleNamespace
from unittest import mock

TESTS_DIR = os.path.dirname(os.path.abspath(__file__))
sys.path.insert(0, os.path.join(os.path.dirname(TESTS_DIR), "bot"))
sys.path.insert(0, TESTS_DIR)

import ym_bridge as yb  # noqa: E402
from fakes import FakeAudioBot, FakeTeamSpeak, FakeTrack, FakeYandex  # noqa: E402

FAST_TIMINGS = {
    "START_GRACE": 0.8,
    "SYNC_INTERVAL": 1.0,
    "AUTO_LEAVE_SECONDS": 1.0,
    "BOT_CONNECT_TIMEOUT": 5.0,
    "LIMIT_SYNC_INTERVAL": 0.5,
    "LISTENER_LINGER": 1.5,
}


def free_port():
    with socket.socket() as sock:
        sock.bind(("127.0.0.1", 0))
        return sock.getsockname()[1]


def wait_for(predicate, timeout=8.0, interval=0.05):
    deadline = time.time() + timeout
    while time.time() < deadline:
        result = predicate()
        if result:
            return result
        time.sleep(interval)
    return predicate()


class BridgeTestCase(unittest.TestCase):
    fragment = False

    def setUp(self):
        self.patches = [mock.patch.object(yb, name, value) for name, value in FAST_TIMINGS.items()]
        for patch in self.patches:
            patch.start()
        self.log_dir = tempfile.mkdtemp()
        self.ts = FakeTeamSpeak(fragment=self.fragment)
        self.ab = FakeAudioBot(self.ts, self.log_dir)
        self.ym = FakeYandex()
        for i in range(1, 6):
            self.ym.add(FakeTrack(i, f"Song {i}", artist=f"Artist {i}"))
        self.alice = self.ts.add_client("Alice", 1)
        cfg = {
            "host": "127.0.0.1", "query_port": self.ts.port, "query_protocol": "raw", "server_id": 1,
            "user": "serveradmin", "password": "secret", "voice_address": "127.0.0.1:9987",
            "stream_port": free_port(), "api_url": f"http://127.0.0.1:{self.ab.port}/api",
            "max_temp_bots": 3, "log_dirs": [self.log_dir],
        }
        self.bridge = yb.TS3Bridge(cfg)
        self.bridge.ym_client = self.ym
        # Playback tests use redirect mode; cache behaviour is tested explicitly below.
        self.bridge.track_cache.prepare = mock.Mock(return_value=None)
        threading.Thread(target=self.bridge.run, daemon=True).start()
        self.assertTrue(wait_for(lambda: self.bridge.event_conn is not None and self.bridge.bots[0].cid == 1),
                        "bridge did not connect")

    def tearDown(self):
        self.bridge.stop()
        self.ab.stop()
        self.ts.stop()
        for patch in self.patches:
            patch.stop()
        shutil.rmtree(self.log_dir, ignore_errors=True)

    # helpers
    def texts(self, cid):
        return self.ts.channel_texts(cid)

    def wait_text(self, cid, fragment, timeout=8.0):
        return wait_for(lambda: [t for t in self.texts(cid) if fragment in t], timeout)

    def temp_bot_id(self, cid):
        return wait_for(lambda: next((b.bot_id for b in list(self.bridge.bots.values())
                                      if not b.is_main and b.cid == cid), None))


class TrackCacheTest(unittest.TestCase):
    def test_download_is_atomic_and_reused(self):
        directory = tempfile.mkdtemp()
        try:
            cache = yb.TrackCache(directory)
            payload = b"ID3" + b"x" * 4096
            response = io.BytesIO(payload)
            response.headers = {"Content-Length": str(len(payload))}
            item = {"track_id": "42", "title": "Cached"}
            with mock.patch.object(yb.urllib.request, "urlopen", return_value=response) as urlopen:
                path = cache.prepare(item, "https://cdn.example/42.mp3")
                self.assertTrue(urlopen.called)
            self.assertTrue(path.startswith(directory))
            self.assertFalse(path.endswith(".part"))
            with open(path, "rb") as fh:
                self.assertEqual(fh.read(), payload)
            with mock.patch.object(yb.urllib.request, "urlopen") as urlopen:
                self.assertEqual(cache.prepare(item, "https://cdn.example/expired-link.mp3"), path)
                urlopen.assert_not_called()
            self.assertEqual([name for name in os.listdir(directory) if name.endswith(".part")], [])
        finally:
            shutil.rmtree(directory, ignore_errors=True)


class PlaybackTest(BridgeTestCase):
    def test_file_info_api_is_preferred_over_legacy_download_info(self):
        track = FakeTrack(30, "Modern")
        track.get_file_info = lambda **kwargs: SimpleNamespace(
            download_info=SimpleNamespace(url="https://cdn.example/30/file-info.mp3"))
        track.get_download_info = mock.Mock(side_effect=AssertionError("legacy API must not be used"))
        item = {"track": track, "track_id": "30", "title": "Modern"}
        self.assertEqual(self.bridge.get_track_direct_link(item), "https://cdn.example/30/file-info.mp3")
        self.assertFalse(item["preview"])
        track.get_download_info.assert_not_called()

    def test_play_api_failure_clears_state_and_tries_next_item(self):
        bot = self.bridge.bots[0]
        first = {"title": "Broken", "stream_url": "https://radio.example/broken", "source": "radio"}
        second = {"title": "Working", "stream_url": "https://radio.example/working", "source": "radio"}
        bot.queue.append(second)
        play_attempts = []

        def fail_first_play(*parts, **kwargs):
            if parts[0] == "play":
                play_attempts.append(parts[1])
                return len(play_attempts) > 1
            return True

        with mock.patch.object(self.bridge.api, "try_call", side_effect=fail_first_play):
            played = self.bridge.play_item(bot, first, announce=False)
        try:
            self.assertIs(played, second)
            self.assertEqual(len(play_attempts), 2)
            self.assertIs(bot.current_item, second)
            self.assertEqual(yb.StreamHandler.streams[0], second["stream_url"])
        finally:
            self.bridge._stop_playback(bot)

    def test_play_api_failure_does_not_claim_playback_started(self):
        bot = self.bridge.bots[0]
        item = {"title": "Broken", "stream_url": "https://radio.example/broken", "source": "radio"}
        with mock.patch.object(self.bridge.api, "try_call", return_value=False):
            self.assertIsNone(self.bridge.play_item(bot, item))
        self.assertIsNone(bot.current_item)
        self.assertNotIn(0, yb.StreamHandler.streams)
        self.assertFalse(any("▶ Играет" in text for text in self.texts(1)))

    def test_queue_add_waits_for_track_finish_transition(self):
        bot = self.bridge.bots[0]
        bot.current_item = {"title": "Ending", "source": "radio"}
        bot.next_check_at = time.time() + 60
        new_item = self.bridge._make_track_item(self.ym.catalog["1"])
        with mock.patch.object(self.bridge, "resolve_yandex", return_value=([new_item], None)):
            bot.play_lock.acquire()
            worker = threading.Thread(target=self.bridge.handle_msg,
                                      args=("!play Song 1", "Alice", 1), daemon=True)
            worker.start()
            try:
                time.sleep(0.15)
                self.assertTrue(worker.is_alive(), "queue update must be serialized with track completion")
            finally:
                bot.play_lock.release()
            worker.join(timeout=1)
        self.assertFalse(worker.is_alive())
        self.assertEqual(bot.queue, [new_item])
        bot.current_item = None

    def test_volume_rejects_garbage_and_clamps_negative_numbers(self):
        self.bridge.handle_msg("!vol abc50", "Alice", 1)
        self.assertTrue(self.wait_text(1, "Используйте: !vol"))
        self.assertFalse([w for w in self.ab.words(0) if w[0] == "volume"])
        self.bridge.handle_msg("!vol -20", "Alice", 1)
        self.assertTrue(self.wait_text(1, "Громкость установлена на 0%"))
        self.assertEqual(self.ab.bots[0]["volume"], 0)

    def test_pause_api_failure_is_reported(self):
        bot = self.bridge.bots[0]
        bot.current_item = {"title": "Track", "source": "radio"}
        bot.next_check_at = time.time() + 60
        with mock.patch.object(self.bridge.api, "try_call", return_value=False):
            self.bridge.handle_msg("!pause", "Alice", 1)
        self.assertTrue(self.wait_text(1, "Не удалось изменить состояние воспроизведения"))
        bot.current_item = None

    def test_play_replies_once_and_streams_through_redirect(self):
        self.ts.say(self.alice, "!play Song 1")
        self.assertTrue(self.wait_text(1, "▶ Играет Яндекс.Музыка: Artist 1 — Song 1 [02:00]"))
        plays = self.ab.plays(0)
        self.assertEqual(len(plays), 1)
        self.assertTrue(plays[0].startswith(f"http://127.0.0.1:{self.bridge.stream_port}/stream/0/"))
        self.assertTrue(wait_for(lambda: self.ab.redirects))
        self.assertEqual(self.ab.redirects[0], (0, "https://cdn.example/1/320.mp3"))
        self.assertEqual(self.ab.bots[0]["avatar"], "https://avatars.example/1/400x400")
        self.assertEqual(self.ts.nick(self.ab.bots[0]["clid"]), "🎵 Artist 1 — Song 1")
        time.sleep(1.0)  # the TS3AudioBot log line for the same message must not cause a 2nd run
        self.assertEqual(len(self.ab.plays(0)), 1)
        self.assertEqual(len([t for t in self.texts(1) if "Играет" in t]), 1)
        self.assertEqual(self.ts.private_texts(self.alice), [])

    def test_cached_yandex_track_is_served_from_local_disk(self):
        cached = os.path.join(self.log_dir, "track.mp3")
        payload = b"ID3" + b"x" * 4096
        with open(cached, "wb") as fh:
            fh.write(payload)
        self.bridge.track_cache.prepare = mock.Mock(return_value=cached)
        self.ts.say(self.alice, "!play Song 1")
        self.assertTrue(self.wait_text(1, "▶ Играет Яндекс.Музыка: Artist 1 — Song 1"))
        self.assertEqual(yb.StreamHandler.cached_files[0], cached)
        with urllib.request.urlopen(self.ab.plays(0)[0], timeout=2) as response:
            self.assertEqual(response.status, 200)
            self.assertEqual(response.headers.get_content_type(), "audio/mpeg")
            self.assertEqual(response.read(), payload)
        self.assertEqual(self.ab.redirects, [(0, None)])  # local 200, no external CDN redirect
        self.bridge._stop_playback(self.bridge.bots[0])
        self.assertNotIn(0, yb.StreamHandler.cached_files)

    def test_queue_advances_and_finishes(self):
        self.ts.say(self.alice, "!play Song 1")
        self.assertTrue(self.wait_text(1, "Song 1"))
        self.ts.say(self.alice, "!play Song 2")
        self.assertTrue(self.wait_text(1, "➕ Добавлено в очередь (#1): Artist 2 — Song 2"))
        self.assertTrue(self.wait_text(1, "▶ Играет Яндекс.Музыка: Artist 2 — Song 2", timeout=10))
        self.assertTrue(self.wait_text(1, "⏹️ Очередь треков завершена.", timeout=10))
        self.assertEqual(len(self.ab.plays(0)), 2)
        self.assertIsNone(self.bridge.bots[0].current_item)

    def test_album_reports_once_and_reuses_avatar(self):
        album = [FakeTrack(10 + i, f"Album track {i}") for i in range(3)]
        for track in album:
            track.cover_uri = "avatars.example/album/%%"
            self.ym.add(track)
        self.ym.albums["77"] = ("Best Of", album)
        self.ts.say(self.alice, "!play https://music.yandex.ru/album/77")
        msg = self.wait_text(1, "▶ Играет Яндекс.Музыка: Artist — Album track 0")
        self.assertTrue(msg)
        self.assertIn("В очереди ещё 2 трек(ов) (альбом \"Best Of\")", msg[0])
        self.assertTrue(wait_for(lambda: len(self.ab.plays(0)) == 2, timeout=10))
        avatar_sets = [w for w in self.ab.words(0) if w[:3] == ["bot", "avatar", "set"]]
        self.assertEqual(len(avatar_sets), 1)  # same cover: uploaded once

    def test_api_outage_does_not_skip_tracks(self):
        self.ts.say(self.alice, "!play Song 1")
        self.assertTrue(self.wait_text(1, "Song 1"))
        self.ts.say(self.alice, "!play Song 2")
        self.assertTrue(self.wait_text(1, "Добавлено в очередь"))
        self.ab.song_delay = 3.0  # every /song call now times out on the bridge side
        time.sleep(4.0)           # the fake track (2 s) has ended meanwhile
        self.assertEqual(len(self.ab.plays(0)), 1)
        self.ab.song_delay = 0.0
        self.assertTrue(wait_for(lambda: len(self.ab.plays(0)) == 2, timeout=10))

    def test_unplayable_tracks_are_skipped_with_one_message(self):
        self.ym.add(FakeTrack(20, "Broken", broken=True))
        self.ym.albums["5"] = ("Mixed", [self.ym.catalog["20"], self.ym.catalog["3"]])
        self.ts.say(self.alice, "!play music.yandex.ru/album/5")
        self.assertTrue(self.wait_text(1, "▶ Играет Яндекс.Музыка: Artist 3 — Song 3"))
        self.assertTrue(self.wait_text(1, "⚠️ Пропущено недоступных треков: 1."))

    def test_skip_loop_stop(self):
        self.ts.say(self.alice, "!play Song 1")
        self.assertTrue(self.wait_text(1, "Song 1"))
        self.ts.say(self.alice, "!play Song 2")
        self.assertTrue(self.wait_text(1, "Добавлено в очередь"))
        self.ts.say(self.alice, "!loop")
        self.assertTrue(self.wait_text(1, "🔁 Зацикливание включено"))
        self.ts.say(self.alice, "!skip")
        self.assertTrue(self.wait_text(1, "⏭️ Пропуск трека. Следующий: Artist 2 — Song 2"))
        self.assertFalse(self.bridge.bots[0].is_looping)
        self.ts.say(self.alice, "!stop")
        self.assertTrue(self.wait_text(1, "⏹️ Воспроизведение остановлено"))
        self.assertEqual(self.ab.words(0)[-1], ["bot", "avatar", "clear"])
        self.assertEqual(self.ts.nick(self.ab.bots[0]["clid"]), yb.MAIN_BOT_NAME)

    def test_track_nickname_is_truncated_and_rename_failure_does_not_stop_music(self):
        long_track = FakeTrack(55, "Very long song title that cannot fit into a TeamSpeak nickname")
        self.ym.add(long_track)
        with mock.patch.object(self.bridge.api, "try_call", wraps=self.bridge.api.try_call) as api:
            self.ts.say(self.alice, "!play Very long song")
            self.assertTrue(self.wait_text(1, "▶ Играет Яндекс.Музыка"))
            bot = self.bridge.bots[0]
            self.assertEqual(len(bot.current_nickname), yb.TS_MAX_NICKNAME_CHARS)
            self.assertTrue(bot.current_nickname.endswith("…"))
        self.assertEqual(len(self.ab.plays(0)), 1)

        original_try_call = self.bridge.api.try_call
        def fail_renames(*args, **kwargs):
            if args[:2] == ("bot", "name"):
                return False
            return original_try_call(*args, **kwargs)
        with mock.patch.object(self.bridge.api, "try_call", side_effect=fail_renames):
            self.ts.say(self.alice, "!stop")
        self.assertTrue(self.wait_text(1, "Воспроизведение остановлено"))

    def test_help_fits_message_limit(self):
        # The fake server rejects messages over 1024 escaped bytes (error 1541), like TeamSpeak 3.
        self.ts.say(self.alice, "!help")
        self.assertTrue(self.wait_text(1, "В чате канала"))
        received = "\n".join(self.texts(1))
        self.assertGreater(len(self.texts(1)), 1)
        for line in yb.COMMANDS_HELP_TEXT.split("\n"):
            self.assertIn(line, received)

    def test_unknown_commands_are_silent(self):
        bob = self.ts.add_client("Bob", 7)
        self.assertTrue(wait_for(lambda: 7 in self.bridge.chan_listeners))
        self.ts.say(bob, "!foo bar")
        self.ts.say(bob, "/")
        time.sleep(1.0)
        self.assertEqual(self.texts(7), [])
        self.ts.say(bob, "!queue")
        self.assertTrue(self.wait_text(7, "ℹ️ В вашем канале сейчас нет музыкального бота."))


class MultiBotTest(BridgeTestCase):
    def summon(self, nick="Bob", cid=5):
        user = self.ts.add_client(nick, cid)
        self.assertTrue(wait_for(lambda: cid in self.bridge.chan_listeners), "no listener")
        self.ts.say(user, "!play Song 3")
        self.assertTrue(self.wait_text(cid, "▶ Играет Яндекс.Музыка: Artist 3 — Song 3"))
        return user, self.temp_bot_id(cid)

    def test_auto_summon_in_other_channel(self):
        _bob, bot_id = self.summon()
        self.assertEqual(bot_id, 1)
        bot = self.bridge.bots[bot_id]
        self.assertEqual(self.ts.nick(bot.clid), "🎵 Artist 3 — Song 3")
        self.assertEqual(self.ts.clients[bot.clid]["cid"], 5)
        self.assertEqual(len(self.ab.plays(1)), 1)
        self.assertEqual(self.ab.words(None)[0], ["bot", "connect", "to", "127.0.0.1:9987"])
        silenced = {perm for dbid, perm, _v in self.ts.perm_log if dbid == bot.cldbid}
        self.assertEqual(silenced, {"b_client_channel_textmessage_send", "b_client_server_textmessage_send",
                                    "i_client_private_textmessage_power"})
        self.assertEqual(self.texts(1), [])  # nothing leaked into the default channel

    def test_kicked_temp_bot_is_cleaned_up(self):
        _bob, bot_id = self.summon()
        bot_clid = self.bridge.bots[bot_id].clid
        self.ts.move_client(bot_clid, 1, reasonid=4)  # channel kick
        self.assertTrue(wait_for(lambda: bot_id not in self.bridge.bots))
        self.assertTrue(wait_for(lambda: ["bot", "disconnect"] in self.ab.words(bot_id)))

    def test_drag_to_other_channel_rebinds(self):
        bob, bot_id = self.summon()
        carol = self.ts.add_client("Carol", 7)
        self.assertTrue(wait_for(lambda: 7 in self.bridge.chan_listeners))
        self.ts.move_client(self.bridge.bots[bot_id].clid, 7, reasonid=1, invoker=carol)
        self.assertTrue(wait_for(lambda: self.bridge.bots[bot_id].cid == 7))
        self.ts.say(carol, "!song")
        self.assertTrue(self.wait_text(7, "🎵 Сейчас играет: Artist 3 — Song 3"))
        self.assertIn(bot_id, self.bridge.bots)

    def test_auto_leave_when_channel_is_empty(self):
        bob, bot_id = self.summon()
        self.ts.remove_client(bob)
        self.assertTrue(wait_for(lambda: bot_id not in self.bridge.bots, timeout=6))
        self.assertTrue(wait_for(lambda: 5 not in self.bridge.chan_listeners, timeout=6))

    def test_bot_list_and_remove(self):
        bob, bot_id = self.summon()
        self.ts.say(bob, "!bot list")
        listing = self.wait_text(5, "🤖 АКТИВНЫЕ БОТЫ VIBESPEAK:")
        self.assertIn("Канал #5 «Channel 5»", listing[0])
        self.assertIn("[🎵 VibeSpeak] (Основной) — Канал #1", listing[0])
        self.ts.say(bob, "!bot remove")
        self.assertTrue(self.wait_text(5, "👋 Временный бот 🎵 VibeSpeak #2 покидает канал."))
        self.assertTrue(wait_for(lambda: bot_id not in self.bridge.bots))

    def test_two_channels_get_separate_bots(self):
        self.summon("Bob", 5)
        _carol, second = self.summon("Carol", 7)
        second_bot = self.bridge.bots[second]
        self.assertTrue(wait_for(lambda: self.ts.nick(second_bot.clid) == "🎵 Artist 3 — Song 3 #3"))


class HousekeepingTest(BridgeTestCase):
    def test_stale_listener_clients_are_kicked(self):
        stale = self.ts.add_client("YB_Chan9_4242", 1, ctype=1)
        bob = self.ts.add_client("Bob", 5)
        self.assertTrue(wait_for(lambda: stale not in self.ts.clients), "stale listener client was not removed")
        self.assertTrue(wait_for(lambda: 5 in self.bridge.chan_listeners), "no listener for Bob's channel")
        own = self.bridge.chan_listeners[5].clid
        time.sleep(2.5)  # several sync rounds: our own listener must survive them
        self.assertIn(own, self.ts.clients)
        self.assertTrue(self.bridge.chan_listeners[5].running)
        self.assertIn(bob, self.ts.clients)

    def test_listener_lingers_in_an_empty_channel(self):
        bob = self.ts.add_client("Bob", 5)
        self.assertTrue(wait_for(lambda: 5 in self.bridge.chan_listeners))
        listener = self.bridge.chan_listeners[5]
        self.ts.remove_client(bob)
        time.sleep(0.6)
        self.bridge.request_sync()
        time.sleep(0.4)
        self.assertIs(self.bridge.chan_listeners.get(5), listener)   # still there right after
        bob = self.ts.add_client("Bob", 5)                            # back again: the same listener
        time.sleep(0.5)
        self.assertIs(self.bridge.chan_listeners.get(5), listener)
        self.ts.remove_client(bob)
        self.assertTrue(wait_for(lambda: 5 not in self.bridge.chan_listeners, timeout=6))

    def test_excluded_channel_gets_no_listener(self):
        self.bridge.listen_exclude = {7}
        self.ts.add_client("Bob", 7)
        self.ts.add_client("Eve", 5)
        self.assertTrue(wait_for(lambda: 5 in self.bridge.chan_listeners))
        time.sleep(1.0)
        self.assertNotIn(7, self.bridge.chan_listeners)

    def test_slot_limits_follow_channel_name(self):
        with self.ts.lock:
            self.ts.channels.update({1: "Лобби [3]", 5: "Duo [2]", 7: "Room [4]"})
            self.ts.maxclients.update({1: 3, 7: 4})  # channel 5 has no limit at all
        # people: N; bridge listener: +1; music bots in the channel: +1 each (the main bot sits in #1)
        self.assertTrue(wait_for(lambda: self.ts.maxclients.get(7) == 5), self.ts.maxclients)
        self.assertTrue(wait_for(lambda: self.ts.maxclients.get(1) == 5), self.ts.maxclients)
        self.assertNotIn(5, self.ts.maxclients)


class PrivateMessageTest(BridgeTestCase):
    def test_private_message_to_bot_via_log(self):
        main_clid = self.ab.bots[0]["clid"]
        self.ts.say(self.alice, "!queue", targetmode=1, target=main_clid)
        reply = wait_for(lambda: self.ts.private_texts(self.alice))
        self.assertEqual(reply, ["Очередь воспроизведения пуста. Добавьте трек: !play <название>"])
        self.assertEqual(self.texts(1), [])
        sender = next(nick for target, nick, _t in self.ts.private_log if target == self.alice)
        self.assertEqual(sender, "YandexBridge")  # the user can answer in the same private chat

    def test_private_message_to_bridge(self):
        bridge_clid = self.bridge.event_conn.clid
        self.ts.say(self.alice, "/song", targetmode=1, target=bridge_clid)
        self.assertTrue(wait_for(lambda: self.ts.private_texts(self.alice)))
        self.assertIn("Сейчас ничего не играет", self.ts.private_texts(self.alice)[0])

    def test_server_chat_command_runs_once(self):
        self.ts.say(self.alice, "!loop", targetmode=3)
        self.assertTrue(self.wait_text(1, "🔁 Зацикливание включено"))
        time.sleep(1.0)
        self.assertEqual(len([t for t in self.texts(1) if "Зацикливание" in t]), 1)
        self.assertEqual(self.ts.private_texts(self.alice), [])


class ConnectionTest(unittest.TestCase):
    def setUp(self):
        self.ts = FakeTeamSpeak(fragment=True)

    def tearDown(self):
        self.ts.stop()

    def client(self, password="secret"):
        return yb.TS3QueryClient("127.0.0.1", self.ts.port, "serveradmin", password, protocol="raw")

    def test_utf8_split_across_packets(self):
        self.ts.add_client("🎵 VibeSpeak — Кино", 5)
        client = self.client()
        reply = client.execute("clientlist")
        self.assertIn("🎵 VibeSpeak — Кино", [e["client_nickname"] for e in reply.entries()])
        client.close()

    def test_close_logs_out(self):
        client = self.client()
        self.assertIsNotNone(client.execute("clientlist"))
        client.close()
        self.assertTrue(wait_for(lambda: any(line == "quit" for _clid, line in self.ts.command_log)))

    def test_wrong_password_is_reported_not_retried(self):
        client = self.client("wrong")
        self.assertIsNone(client.execute("clientlist"))
        logins = [line for _clid, line in self.ts.command_log if line.startswith("login")]
        self.assertEqual(len(logins), 1)

    def test_channel_message_after_reconnect(self):
        client = self.client()
        self.assertTrue(client.send_channel_text(7, "first"))
        for session in list(self.ts.sessions):  # the server drops the connection
            session.close()
        time.sleep(0.2)
        # a new session starts in the default channel: it has to move to channel 7 again
        self.assertTrue(client.send_channel_text(7, "second"))
        self.assertEqual(self.ts.channel_texts(7), ["first", "second"])
        self.assertEqual(self.ts.channel_texts(1), [])
        client.close()


class YandexErrorTextTest(unittest.TestCase):
    def test_region_block_is_explained(self):
        exc = RuntimeError("{'name': 'Unavailable For Legal Reasons', 'message': ''} (451): b'{...long json...}'")
        text = yb.yandex_error_text(exc, "Ошибка поиска трека")
        self.assertIn("ошибка 451", text)
        self.assertIn("yandex_proxy", text)

    def test_other_errors_are_short(self):
        self.assertLessEqual(len(yb.yandex_error_text(RuntimeError("x" * 1000), "Ошибка")), 160)


class DiagnosticsTest(unittest.TestCase):
    """python ym_bridge.py --check: used by the installers to validate what the user typed."""

    def setUp(self):
        self.ts = FakeTeamSpeak()
        self.log_dir = tempfile.mkdtemp()
        self.ab = FakeAudioBot(self.ts, self.log_dir)

    def tearDown(self):
        self.ab.stop()
        self.ts.stop()
        shutil.rmtree(self.log_dir, ignore_errors=True)

    def cfg(self, password="secret", port=None):
        return {"host": "127.0.0.1", "query_port": port or self.ts.port, "query_protocol": "raw",
                "server_id": 1, "user": "serveradmin", "password": password,
                "api_url": f"http://127.0.0.1:{self.ab.port}/api"}

    def test_query_ok(self):
        code, message = yb.check_query(self.cfg())
        self.assertEqual(code, yb.EXIT_OK, message)
        self.assertIn("TeamSpeak 3.13.7", message)

    def test_server_version(self):
        """The installers pick the TS3AudioBot build from it (TeamSpeak 6 needs nightly)."""
        code, info = yb.query_server_version(self.cfg())
        self.assertEqual(code, yb.EXIT_OK, info)
        self.assertEqual((info["version"], info["platform"], info["protocol"]), ("3.13.7", "Linux", "raw"))
        self.assertEqual(yb.query_server_version(self.cfg("wrong"))[0], yb.EXIT_REJECTED)

    def test_query_wrong_or_missing_password(self):
        self.assertEqual(yb.check_query(self.cfg("wrong"))[0], yb.EXIT_REJECTED)
        self.assertEqual(yb.check_query(self.cfg(""))[0], yb.EXIT_REJECTED)

    def test_query_unreachable(self):
        self.assertEqual(yb.check_query(self.cfg(port=free_port()))[0], yb.EXIT_UNREACHABLE)

    def test_create_admin_key(self):
        code, token = yb.create_admin_key(self.cfg())
        self.assertEqual((code, token), (yb.EXIT_OK, "FakeKey+123"))
        self.assertIn((0, "privilegekey:6", 0), self.ts.perm_log)
        self.assertEqual(yb.create_admin_key(self.cfg("wrong"))[0], yb.EXIT_REJECTED)

    def test_log_file_tee(self):
        path = os.path.join(self.log_dir, "sub", "bridge.log")
        os.makedirs(os.path.dirname(path))
        tee = yb._TeeStream(None, path, max_bytes=200)
        for i in range(30):
            tee.write(f"line {i} ✓\n")
        tee.flush()
        with open(path, encoding="utf-8") as fh:
            self.assertIn("line 29 ✓", fh.read())
        self.assertTrue(os.path.exists(path + ".1"))  # rotated

    def test_audiobot(self):
        code, message = yb.check_audiobot(self.cfg())
        self.assertEqual(code, yb.EXIT_OK)
        self.assertIn("ботов: 1", message)
        dead = dict(self.cfg(), api_url=f"http://127.0.0.1:{free_port()}/api")
        self.assertEqual(yb.check_audiobot(dead)[0], yb.EXIT_UNREACHABLE)

    def test_token(self):
        class UnauthorizedError(Exception):
            pass

        class Client:
            def __init__(self, token=None):
                self.token = token

            def init(self):
                if self.token not in ("good", None):  # anonymous access works, a wrong token does not
                    raise UnauthorizedError("Unauthorized")
                self.me = SimpleNamespace(account=SimpleNamespace(login="ivan"), plus=SimpleNamespace(has_plus=True))
                return self

        Client.__init__ = lambda self, token=None, request=None: setattr(self, "token", token)
        fake_module = SimpleNamespace(Client=Client)
        with mock.patch.object(yb, "yandex_music", fake_module), mock.patch.object(yb, "TOKEN_PATHS", ()):
            with mock.patch.dict(os.environ, {"YANDEX_MUSIC_TOKEN": "good"}):
                code, message = yb.check_token()
                self.assertEqual(code, yb.EXIT_OK)
                self.assertIn("ivan", message)
            with mock.patch.dict(os.environ, {"YANDEX_MUSIC_TOKEN": "bad"}):
                self.assertEqual(yb.check_token()[0], yb.EXIT_REJECTED)
            with mock.patch.dict(os.environ, {}, clear=True):
                self.assertEqual(yb.check_token()[0], yb.EXIT_FAILED)  # reachable, but no token

        def blocked(self):
            raise RuntimeError("{'name': 'Unavailable For Legal Reasons'} (451)")
        Client.init = blocked
        with mock.patch.object(yb, "yandex_music", fake_module), mock.patch.object(yb, "TOKEN_PATHS", ()):
            with mock.patch.dict(os.environ, {"YANDEX_MUSIC_TOKEN": "good"}):
                code, message = yb.check_token()
        self.assertEqual(code, yb.EXIT_REGION)
        self.assertIn("451", message)


if __name__ == "__main__":
    unittest.main()
