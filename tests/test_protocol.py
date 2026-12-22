"""Unit tests for the protocol helpers and configuration parsing of ym_bridge.py."""
import json
import os
import sys
import tempfile
import unittest
from unittest import mock

sys.path.insert(0, os.path.join(os.path.dirname(os.path.dirname(os.path.abspath(__file__))), "bot"))

import ym_bridge as yb  # noqa: E402


class EscapingTest(unittest.TestCase):
    SAMPLES = [
        "plain",
        "with space / slash | pipe",
        "back\\slash \\s literal",
        "line1\nline2\ttab",
        "🎵 VibeSpeak #2 — Король и Шут",
        "\\\\s\\p\\/",
    ]

    def test_roundtrip(self):
        for text in self.SAMPLES:
            self.assertEqual(yb.ts3_unescape(yb.ts3_escape(text)), text)

    def test_escaped_backslash_before_letter(self):
        # "\\" followed by "s" is a backslash and the letter s, not a space.
        self.assertEqual(yb.ts3_unescape("a\\\\sb"), "a\\sb")
        self.assertEqual(yb.ts3_unescape("C:\\\\new\\\\path"), "C:\\new\\path")

    def test_carriage_return_is_dropped(self):
        self.assertEqual(yb.ts3_escape("a\r\nb"), "a\\nb")


class ParsingTest(unittest.TestCase):
    def test_params(self):
        params = yb.parse_query_params("targetmode=2 msg=!play\\sКино invokerid=5 invokername=Bob\\sB flag")
        self.assertEqual(params["msg"], "!play Кино")
        self.assertEqual(params["invokername"], "Bob B")
        self.assertEqual(params["flag"], "")

    def test_list(self):
        entries = yb.parse_query_list("clid=1 cid=1 client_nickname=a|clid=2 cid=5 client_nickname=b\\sc")
        self.assertEqual([e["clid"] for e in entries], ["1", "2"])
        self.assertEqual(entries[1]["client_nickname"], "b c")

    def test_normalize_key(self):
        self.assertEqual(yb.normalize_cmd_key("Bob", "/play  Кино"), yb.normalize_cmd_key("bob ", "!PLAY кино"))
        self.assertEqual(yb.normalize_cmd_key("a", "!q\nsecond line"), "a:!q")


class Ts6SshShellTest(unittest.TestCase):
    """TeamSpeak 6 SSH query: prompt and echo of a line editor (lines recorded from a real server)."""
    PROMPT = "serveradmin@9987(1):online> "

    def test_notification_with_prompt(self):
        line = self.PROMPT + "notifytextmessage targetmode=2 msg=hi invokerid=1 invokername=A invokeruid=serveradmin"
        self.assertEqual(yb.clean_ssh_line(line), line[len(self.PROMPT):])

    def test_echo_of_own_command_is_dropped(self):
        sent = ("version", "clientmove clid=2 cid=1")
        self.assertEqual(yb.clean_ssh_line(self.PROMPT + "version\x1b[29G\x1b[Jversion\x1b[36G", sent), "")
        self.assertEqual(yb.clean_ssh_line("clientmove clid=2 cid=1\x1b[29G\x1b[Jclientmove clid=2 cid=1\x1b[52G",
                                           sent), "")

    def test_wrapped_echo_of_long_command_is_dropped(self):
        sent = ("sendtextmessage targetmode=1 target=2 msg=ts6-private-5",)
        first = (self.PROMPT + "sendtextmessage targetmode=1 target=2 msg=ts6-priva\x1b[29G\x1b[J"
                 "sendtextmessage targetmode=1 target=2 msg=ts6-privat")
        redraw = "\x1b[1G\x1b[1A\x1b[29G\x1b[Jsendtextmessage targetmode=1 target=2 msg=ts6-private"
        self.assertEqual(yb.clean_ssh_line(first, sent), "")
        self.assertEqual(yb.clean_ssh_line(redraw, sent), "")

    def test_server_output_is_kept(self):
        for line in ("version=6.0.0-beta14 build=1794844729 platform=Linux", "error id=0 msg=ok", "cid=2",
                     "notifytextmessage targetmode=2 msg=version invokerid=1 invokername=A invokeruid=x",
                     "clid=2 cid=1 client_database_id=1 client_nickname=ts6B client_type=1"):
            self.assertEqual(yb.clean_ssh_line(line, ("version",)), line)

    def test_request_and_events_over_ts6_shell(self):
        import socket
        ours, theirs = socket.socketpair()
        conn = yb.QueryConnection("127.0.0.1", 10022, "serveradmin", "x", protocol="ssh")
        conn.sock = ours
        try:
            theirs.sendall((self.PROMPT + "version\x1b[29G\x1b[Jversion\x1b[36G\n"
                            "version=6.0.0-beta14 build=1794844729 platform=Linux\n"
                            "error id=0 msg=ok\n" + self.PROMPT +
                            "notifytextmessage targetmode=2 msg=!play invokerid=5 invokername=U invokeruid=u\n"
                            ).encode())
            reply = conn.request("version")
            self.assertTrue(reply.ok)
            self.assertEqual(reply.value("version"), "6.0.0-beta14")
            self.assertEqual(len(reply.entries()), 1)
            self.assertTrue(conn.read_line().startswith("notifytextmessage targetmode=2 msg=!play"))
        finally:
            ours.close()
            theirs.close()


class QueryClientTest(unittest.TestCase):
    def test_non_idempotent_command_is_not_retried_after_connection_error(self):
        client = yb.TS3QueryClient("127.0.0.1", 10011, "serveradmin", "secret")
        broken = mock.Mock()
        broken.request.side_effect = OSError("connection lost after send")
        client.conn = broken

        def reconnect():
            client.conn = broken
            return broken

        with mock.patch.object(client, "connect", side_effect=reconnect) as connect:
            self.assertIsNone(client.execute("sendtextmessage targetmode=1 target=2 msg=hello",
                                             idempotent=False))
        self.assertEqual(broken.request.call_count, 1)
        connect.assert_not_called()


class SplitTest(unittest.TestCase):
    def assert_fits(self, chunks):
        for chunk in chunks:
            self.assertLessEqual(yb.ts3_text_length(chunk), yb.TS_MAX_MESSAGE_BYTES)
            self.assertTrue(chunk.strip())

    def test_short_message_unchanged(self):
        self.assertEqual(yb.split_ts3_message("hello"), ["hello"])

    def test_help_text_fits_teamspeak_limit(self):
        chunks = yb.split_ts3_message(yb.COMMANDS_HELP_TEXT)
        self.assertGreater(len(chunks), 1)
        self.assert_fits(chunks)
        rebuilt = "\n".join(chunks)
        for line in yb.COMMANDS_HELP_TEXT.split("\n"):
            self.assertIn(line, rebuilt)

    def test_cyrillic_counts_bytes_not_characters(self):
        text = "Ж" * 700  # 700 characters, 1400 bytes
        chunks = yb.split_ts3_message(text)
        self.assertEqual("".join(chunks), text)
        self.assert_fits(chunks)

    def test_long_lines_and_paragraphs(self):
        text = "\n\n".join(["абв где " * 60, "x" * 3000, "short"])
        chunks = yb.split_ts3_message(text)
        self.assert_fits(chunks)
        self.assertEqual("".join(chunks).replace("\n", ""), text.replace("\n", ""))


class ConfigParsingTest(unittest.TestCase):
    def test_password_formats(self):
        self.assertEqual(yb.parse_serveradmin_password("Логин: serveradmin\nПароль:   Abc123+\n"), "Abc123+")
        self.assertEqual(yb.parse_serveradmin_password('loginname= "serveradmin", password= "x/Y z"'), "x/Y z")
        self.assertEqual(yb.parse_serveradmin_password("Password = qwe"), "qwe")
        # an empty template value must not swallow the next line
        self.assertEqual(yb.parse_serveradmin_password("Пароль:\nAPI Key=abc\n"), "")

    def test_credentials_template(self):
        root = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
        with open(os.path.join(root, "server", "credentials.example.txt"), encoding="utf-8") as fh:
            template = fh.read()
        self.assertEqual(yb.parse_serveradmin_password(template), "")
        self.assertEqual(yb.parse_serveradmin_password(template.replace("\npassword=\n", "\npassword=Abc1\n")), "Abc1")
        pasted = template + '\n  loginname= "serveradmin", password= "Zx9+Q"\n'
        self.assertEqual(yb.parse_serveradmin_password(pasted), "Zx9+Q")

    def test_token_formats(self):
        token = "y0_AgAAAAB-test_123"
        self.assertEqual(yb.parse_yandex_token(token), token)
        self.assertEqual(yb.parse_yandex_token(f"https://music.yandex.ru/#access_token={token}&token_type=bearer"), token)
        self.assertEqual(yb.parse_yandex_token(f"OAuth {token}"), token)
        self.assertEqual(yb.parse_yandex_token(f'token = "{token}"'), token)
        # the part of the address after "#access_token=" pasted as is
        self.assertEqual(yb.parse_yandex_token(f"{token}&token_type=bearer&expires_in=26910314&cid=abc123"), token)
        self.assertIsNone(yb.parse_yandex_token("# comment"))
        self.assertIsNone(yb.parse_yandex_token("   "))

    def test_host_port(self):
        self.assertEqual(yb.split_host_port("1.2.3.4:9988"), ("1.2.3.4", 9988))
        self.assertEqual(yb.split_host_port("[::1]:9987"), ("::1", 9987))
        self.assertEqual(yb.split_host_port("::1"), ("::1", None))
        self.assertEqual(yb.split_host_port("ts.example.com"), ("ts.example.com", None))
        self.assertEqual(yb.join_host_port("::1", 9987), "[::1]:9987")
        self.assertEqual(yb.join_host_port("ts.example.com", 9987), "ts.example.com:9987")

    def test_load_config_from_json(self):
        with tempfile.TemporaryDirectory() as tmp:
            path = os.path.join(tmp, "bridge_config.json")
            with open(path, "w", encoding="utf-8-sig") as fh:  # BOM like Windows Notepad
                json.dump({"host": "10.0.0.5", "voice_port": 9988, "query_port": 10022,
                           "query_password": "pw", "max_temp_bots": 5}, fh)
            with mock.patch.object(yb, "CONFIG_PATHS", (path,)), \
                    mock.patch.object(yb, "BOT_TOML_PATHS", ()), \
                    mock.patch.dict(os.environ, {}, clear=True):
                cfg = yb.load_config()
        self.assertEqual(cfg["host"], "10.0.0.5")
        self.assertEqual(cfg["voice_address"], "10.0.0.5:9988")
        self.assertEqual(cfg["query_port"], 10022)
        self.assertEqual(yb.resolve_query_protocol(cfg["query_protocol"], cfg["query_port"]), "ssh")
        self.assertEqual(cfg["password"], "pw")
        self.assertEqual(cfg["max_temp_bots"], 5)

    def test_load_config_from_bot_toml_and_env(self):
        with tempfile.TemporaryDirectory() as tmp:
            toml = os.path.join(tmp, "bot.toml")
            with open(toml, "w", encoding="utf-8") as fh:
                fh.write('[connect]\naddress = "192.168.1.10:9990"\n')
            env = {"TS3_QUERY_PASSWORD": "envpw"}
            with mock.patch.object(yb, "CONFIG_PATHS", ()), \
                    mock.patch.object(yb, "BOT_TOML_PATHS", (toml,)), \
                    mock.patch.dict(os.environ, env, clear=True):
                cfg = yb.load_config()
        self.assertEqual(cfg["host"], "192.168.1.10")
        self.assertEqual(cfg["voice_address"], "192.168.1.10:9990")
        self.assertEqual(cfg["query_port"], 10011)
        self.assertEqual(cfg["password"], "envpw")


class CommandTableTest(unittest.TestCase):
    def test_aliases_are_unique(self):
        seen = {}
        for cmd, aliases in yb.COMMAND_ALIASES.items():
            for alias in aliases:
                self.assertNotIn(alias, seen, f"{alias} used by {seen.get(alias)} and {cmd}")
                seen[alias] = cmd

    def test_summon_commands_exist(self):
        self.assertTrue(yb.SUMMON_COMMANDS <= set(yb.COMMAND_ALIASES))
        self.assertEqual(yb.ALIAS_TO_COMMAND["играй"], "play")
        self.assertEqual(yb.ALIAS_TO_COMMAND["лофи"], "lofi")

    def test_radio_help_lists_all_stations(self):
        for num, (name, _url, _desc) in yb.RADIO_STATIONS.items():
            self.assertIn(f"!radio {num} — {name}", yb.RADIO_HELP_TEXT)

    def test_api_paths_match_web_interface(self):
        path = yb.AudioBotApi.build_path("bot", "use", 0, ("play", "http://127.0.0.1:58925/stream/0/1.mp3"))
        self.assertEqual(path, "/bot/use/0/(/play/http%3A%2F%2F127.0.0.1%3A58925%2Fstream%2F0%2F1.mp3)")
        self.assertEqual(yb.AudioBotApi.build_path("bot", "connect", "to", "127.0.0.1:9987"),
                         "/bot/connect/to/127.0.0.1%3A9987")
        self.assertEqual(yb.AudioBotApi.build_path("bot", "name", "🎵 VibeSpeak #2"),
                         "/bot/name/%F0%9F%8E%B5%20VibeSpeak%20%232")


if __name__ == "__main__":
    unittest.main()
