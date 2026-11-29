#!/usr/bin/env python3
"""ServerQuery chat probe: how a TeamSpeak server delivers text messages between query clients.

Diagnostic only (always exits 0): prints every step and every raw line the clients receive.
It found the TeamSpeak 6 SSH shell prompt and echo that QueryConnection now handles.

    python tests/query_probe.py --password <serveradmin password> [--port 10011|10022]
"""
import argparse
import os
import socket
import sys
import time

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
for candidate in (os.path.join(ROOT, "bot"), "/opt/ts3audiobot"):
    if os.path.isfile(os.path.join(candidate, "ym_bridge.py")):
        sys.path.insert(0, candidate)
        break
import ym_bridge as yb  # noqa: E402

START = time.time()


def log(text):
    print(f"[{time.time() - START:6.2f}] {text}", flush=True)


class Probe:
    def __init__(self, args, nick):
        self.nick = nick
        self.conn = yb.QueryConnection(args.host, args.port, "serveradmin", args.password, timeout=8)
        time.sleep(1.5)  # login, use, clientupdate and whoami count against the flood limit
        self.conn.open(nick)
        log(f"{nick}: clid={self.conn.clid} cid={self.conn.cid} protocol={self.conn.protocol}")

    def cmd(self, text):
        """Send a command, print its reply and every notification that arrives meanwhile."""
        time.sleep(0.4)  # TeamSpeak 3 flood protection: at most 10 commands in 3 seconds
        self.conn.send(text)
        self.conn.settimeout(8)
        lines = []
        try:
            while True:
                line = self.conn.read_line()
                if line is None:
                    log(f"{self.nick}: connection closed")
                    return None, lines
                if not line:
                    continue
                if line.startswith("error "):
                    log(f"{self.nick} > {text[:90]}  =>  {line}")
                    for data in lines:
                        log(f"{self.nick}     | {data[:200]}")
                    return yb.parse_query_params(line.partition(" ")[2]), lines
                lines.append(line)
        except socket.timeout:
            log(f"{self.nick} > {text[:90]}  =>  TIMEOUT")
            return None, lines

    def drain(self, seconds):
        """Print everything that arrives within `seconds`."""
        self.conn.settimeout(0.2)
        got = []
        deadline = time.time() + seconds
        while time.time() < deadline:
            try:
                line = self.conn.read_line()
            except socket.timeout:
                continue
            if line is None:
                log(f"{self.nick}: connection closed")
                break
            if line:
                got.append(line)
                log(f"{self.nick} <= {line[:200]}")
        return got

    def register(self, *events):
        for event in events:
            self.cmd(f"servernotifyregister {event}")


def ssh_modes(args):
    """Raw bytes of the SSH shell with and without a pseudo-terminal (TeamSpeak 6 line editor)."""
    import paramiko
    for mode in ("pty-default", "pty-wide", "no-pty"):
        client = paramiko.SSHClient()
        client.set_missing_host_key_policy(paramiko.AutoAddPolicy())
        try:
            client.connect(args.host, port=args.port, username="serveradmin", password=args.password,
                           timeout=8, look_for_keys=False, allow_agent=False)
            if mode == "pty-default":
                chan = client.invoke_shell()
            elif mode == "pty-wide":
                chan = client.invoke_shell(width=8192, height=24)
            else:
                chan = client.get_transport().open_session()
                chan.invoke_shell()
            chan.settimeout(0.3)

            def read(seconds):
                data = b""
                deadline = time.time() + seconds
                while time.time() < deadline:
                    try:
                        chunk = chan.recv(65536)
                    except socket.timeout:
                        continue
                    if not chunk:
                        break
                    data += chunk
                return data

            log(f"ssh {mode}: greeting {read(1.5)[:400]!r}")
            long_msg = "x" * 120
            for command in ("use sid=1", "version", f"sendtextmessage targetmode=3 msg={long_msg}", "whoami"):
                chan.sendall((command + "\n").encode())
                log(f"ssh {mode}: {command[:40]} -> {read(1.0)[:600]!r}")
        except Exception as exc:
            log(f"ssh {mode}: {type(exc).__name__}: {exc}")
        finally:
            client.close()


def received(lines, marker):
    return sum(1 for line in lines if line.startswith("notifytextmessage") and marker in line)


def main():
    parser = argparse.ArgumentParser()
    parser.add_argument("--host", default="127.0.0.1")
    parser.add_argument("--port", type=int, default=10011)
    parser.add_argument("--password", required=True)
    parser.add_argument("--tag", default="probe")
    args = parser.parse_args()
    tag = args.tag

    a = Probe(args, f"{tag}A")
    b = Probe(args, f"{tag}B")
    a.cmd("version")
    a.cmd("channellist")
    a.cmd("clientlist")
    for p in (a, b):
        p.register(f"event=textchannel id={p.conn.cid}", "event=textserver", "event=textprivate")
    a.drain(1)
    b.drain(1)

    summary = []

    def check(name, sender, receivers, mode, marker, target=None):
        target_part = f" target={target}" if target is not None else ""
        sender.cmd(f"sendtextmessage targetmode={mode}{target_part} msg={yb.ts3_escape(marker)}")
        for r in receivers:
            n = received(r.drain(1.5), marker)
            summary.append(f"{name}: {r.nick} got {n}")

    check("1 channel A->B", a, [b], 2, f"{tag}-chan-1")
    check("2 channel B->A", b, [a], 2, f"{tag}-chan-2")
    check("3 channel A->B again", a, [b], 2, f"{tag}-chan-3")
    check("4 server A->B", a, [b], 3, f"{tag}-server-4")
    check("5 private A->B", a, [b], 1, f"{tag}-private-5", target=b.conn.clid)

    time.sleep(3)
    for i in range(5):  # burst
        a.conn.send(f"sendtextmessage targetmode=2 msg={tag}-burst-{i}")
    n = received(b.drain(2.5), f"{tag}-burst-")
    a.drain(0.5)
    summary.append(f"6 burst of 5 channel messages A->B: B got {n}")

    b.register("event=channel id=0", "event=server")
    check("7 channel A->B after B registers channel id=0 + server", a, [b], 2, f"{tag}-chan-7")

    for p in (a, b):
        p.cmd(f"clientmove clid={p.conn.clid} cid={p.conn.cid}")
        p.register(f"event=textchannel id={p.conn.cid}")
    check("8 channel A->B after explicit clientmove + re-register", a, [b], 2, f"{tag}-chan-8")

    # channel creation, as tests/e2e_live.py does it
    for props in (f"channel_name={tag}\\sPlain", f"channel_name={tag}\\sPermanent channel_flag_permanent=1",
                  f"channel_name={tag}\\sSemi channel_flag_semi_permanent=1"):
        reply, data = a.cmd(f"channelcreate {props}")
        cid = next((yb.parse_query_params(line).get("cid") for line in data if "cid=" in line), None)
        summary.append(f"9 channelcreate {props}: {reply and reply.get('msg')} cid={cid}")
        if cid:
            for p in (a, b):
                p.cmd(f"clientmove clid={p.conn.clid} cid={cid}")
                p.register(f"event=textchannel id={cid}")
            check(f"10 channel A->B inside new channel #{cid}", a, [b], 2, f"{tag}-room-{cid}")
            for p in (a, b):
                p.cmd(f"clientmove clid={p.conn.clid} cid={a.conn.cid}")
            a.cmd(f"channeldelete cid={cid} force=1")

    c = Probe(args, f"{tag}C")
    c.register(f"event=textchannel id={c.conn.cid}")
    check("11 channel A->B,C with a fresh client C", a, [b, c], 2, f"{tag}-chan-11")

    if a.conn.protocol == "ssh":
        ssh_modes(args)

    print("\n==== summary ====")
    for line in summary:
        print(line)
    for p in (a, b, c):
        p.conn.close()
    return 0


if __name__ == "__main__":
    try:
        sys.exit(main())
    except Exception as exc:  # diagnostic: never fail the job
        import traceback
        traceback.print_exc()
        print(f"probe aborted: {exc}")
        sys.exit(0)
