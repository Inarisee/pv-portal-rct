"""
End-to-end test of the logger with a simulated inverter (local, without a real inverter).

  python tests/e2e_test.py            # after changes to app/; exit code 0 = all OK

Starts app/rct_sniffer.py with a test DB in tests/.work/ (ports 18899/18087) and checks:
approval list (unknown serial number is disconnected, nothing stored), connection survives a locked DB,
connection limit and deadline for the serial number on 8899, login with PIN (wrong PIN, lockout per
serial number, a new PIN invalidates old logins, changing the PIN), security headers, removed endpoints,
broken requests, cleanup of finished sessions, connection statistics (link_stats),
gentle driver (300 s package in batches, house consumption in its own cycle, live power only when not fresh, logger
queries one by one, archive at most daily), batched writing
(live values immediately in memory, DB per cycle, timestamps of reception, retry after a DB lock).
"""
import asyncio
import datetime as dt
import io
import json
import logging
import os
import shutil
import socket
import sqlite3
import struct
import subprocess
import sys
import time
import urllib.error
import urllib.request
import zipfile

HERE = os.path.dirname(os.path.abspath(__file__))
APP = os.path.join(HERE, "..", "app")
WORK = os.path.join(HERE, ".work")  # in the project folder, ignored by git, emptied before every run

# Only one run at a time: two runs share WORK and the ports 18087/18899. The second would empty the WORK of the first
# and talk to its server (misleading errors, e.g. "wrong PIN"). The lock is a bound port instead of a lock file:
# the system releases it at every exit, also after a crash or abort.
LOCK_PORT = 18086
_run_lock = socket.socket(socket.AF_INET, socket.SOCK_STREAM)
if hasattr(socket, "SO_EXCLUSIVEADDRUSE"):  # Windows: otherwise a second process could bind the same port
    _run_lock.setsockopt(socket.SOL_SOCKET, socket.SO_EXCLUSIVEADDRUSE, 1)
try:
    _run_lock.bind(("127.0.0.1", LOCK_PORT))
except OSError:
    sys.exit(f"ABORT: an e2e test is already running (port {LOCK_PORT} in use). Start again after it has finished.")
for _port in (18087, 18899):  # leftover test server (e.g. after a run was killed)
    try:
        socket.create_connection(("127.0.0.1", _port), timeout=0.5).close()
    except OSError:
        continue
    sys.exit(f"ABORT: port {_port} is already in use (old test server rct_sniffer.py?). Stop it first.")
shutil.rmtree(WORK, ignore_errors=True)
os.makedirs(WORK)
DB = os.path.join(WORK, "rct.sqlite")
ALLOWED = os.path.join(WORK, "allowed_serials.txt")
sys.path.insert(0, APP)
import rct_inverter  # noqa: E402
from rct_inverter import Collector, Driver, LinkStats, ensure_schema, hash_pin, load_profile  # noqa: E402
from rct_oids import ARCHIVE as ARCHIVE_OIDS, DASHBOARD, HISTORY  # noqa: E402
from rct_sniffer import FrameParser, build_frame  # noqa: E402
from rct_oids import decode_float, decode_timeseries  # noqa: E402

rct_inverter.ALLOWED_FILE = ALLOWED  # unit tests in this process: without an approval list nobody would be accepted

GOOD, NEVER, EVIL = "TEST00000001", "TEST00000003", "EVIL00000002"
SECOND = "TEST0000000005"  # 14 characters, second account in the same browser
PIN, PIN_NEVER, PIN_SECOND = "135790", "246802", "975318"


def write_allowed(pin_good):
    with open(ALLOWED, "w") as f:
        f.write(f"# Test\n{GOOD} {hash_pin(GOOD, pin_good)}  # Test-WR\n{NEVER} {hash_pin(NEVER, PIN_NEVER)}\n"
                f"TEST00000004\n{SECOND} {hash_pin(SECOND, PIN_SECOND)}\n")


write_allowed(PIN)
env = dict(os.environ, DB_PATH=DB, LISTEN_PORT="18899", WEB_PORT="18087", AUTO_RELOAD="0", LOG_LEVEL="INFO",
           PYTHONIOENCODING="utf-8", MAX_CONNECTIONS="3", SERIAL_TIMEOUT="3",
           WEB_MAX_CONNECTIONS="4", WEB_REQUEST_TIMEOUT="2", FLUSH_INTERVAL="1",
           LOGIN_FAIL_DELAY="0.1")
# Output to a file, not a pipe: that would only be read at the end, would fill up (Windows: a few KB),
# and the server would hang at the next log entry.
SERVER_LOG = os.path.join(WORK, "server.log")
server_log = open(SERVER_LOG, "w", encoding="utf-8")
proc = subprocess.Popen([sys.executable, "rct_sniffer.py"], cwd=APP, env=env, stdout=server_log,
                        stderr=subprocess.STDOUT)

ok = True


def check(name, cond, extra=""):
    global ok
    ok &= bool(cond)
    print(("OK   " if cond else "FAIL ") + name, extra)


def http(path, data=None, cookie=None):
    """-> (status, body, set-cookie, headers)"""
    req = urllib.request.Request("http://127.0.0.1:18087" + path, data=data,
                                 headers={"Content-Type": "application/json", **({"Cookie": cookie} if cookie else {})})
    try:
        with urllib.request.urlopen(req, timeout=10) as r:
            return r.status, r.read().decode(), r.headers.get("Set-Cookie"), r.headers
    except urllib.error.HTTPError as e:
        return e.code, e.read().decode(), None, e.headers


def login(serial, pin=None, cookie=None):
    body = {"serial": serial} if pin is None else {"serial": serial, "pin": pin}
    st, text, ck, _ = http("/api/login", json.dumps(body).encode(), cookie=cookie)
    return st, text, (ck.split(";")[0] if ck else None)


def account_tests(pin):
    """Several inverters in one cookie: switching only between logged-in ones, each entry checked separately and able to log out."""
    post = lambda path, ck, **data: http(path, json.dumps(data).encode(), cookie=ck)  # noqa: E731
    me = lambda ck: http("/api/me", cookie=ck)  # noqa: E731
    active = lambda ck: json.loads(me(ck)[1]).get("serial") if me(ck)[0] == 200 else me(ck)[0]  # noqa: E731
    con = sqlite3.connect(DB, timeout=10)  # second inverter that has connected before, with its own value
    con.execute("INSERT INTO inverters(serial, description) VALUES(?, 'Second')", (SECOND,))
    con.execute("INSERT INTO latest(serial, key, value, ts) VALUES(?, 'pv_a_power', 77, '2026-12-19T12:00:00+00:00')", (SECOND,))
    con.commit()
    con.close()
    only = login(GOOD, pin)[2]
    check("switch to an inverter not logged in: 403", post("/api/switch", only, serial=SECOND)[0] == 403)
    check("switch without login: 401", post("/api/switch", None, serial=GOOD)[0] == 401)
    check("wrong PIN when adding: 403, no new cookie", login(SECOND, "000000", only)[::2] == (403, None))
    both = login(SECOND, PIN_SECOND, only)[2]
    check("account added: the new one is active, both listed", active(both) == SECOND
          and [a["serial"] for a in json.loads(me(both)[1])["accounts"]] == sorted([GOOD, SECOND]), me(both)[1])
    check("without the second cookie no access to the second account", active(only) == GOOD
          and SECOND not in me(only)[1])
    value = lambda ck: json.loads(http("/api/latest", cookie=ck)[1])["pv_a_power"]["value"]  # noqa: E731
    back = post("/api/switch", both, serial=GOOD)
    first = back[2].split(";")[0]
    check("switch returns the values of the chosen inverter", back[0] == 200 and (value(both), value(first)) == (77, 1234))
    check("serial number in the URL has no effect", "77" not in
          str(json.loads(http(f"/api/latest?serial={SECOND}", cookie=first)[1])["pv_a_power"]["value"]))
    r = http("/api/battery", cookie=first)
    check("battery ageing only with login", r[0] == 200 and isinstance(json.loads(r[1]), list)
          and http("/api/battery")[0] == 401, r[:2])
    r = http("/api/battery/usage", cookie=first)
    check("battery usage only with login", r[0] == 200 and isinstance(json.loads(r[1]), list)
          and http("/api/battery/usage")[0] == 401, r[:2])
    check("response names the inverter (X-RCT-Serial), not without login",
          http("/api/latest", cookie=first)[3].get("X-RCT-Serial") == GOOD
          and http("/api/latest")[3].get("X-RCT-Serial") is None)
    e1, e2 = first.split("=", 1)[1].split("~")
    p1, p2 = e1.split("."), e2.split(".")
    swapped = ".".join([SECOND] + p1[1:])
    check("entry with swapped serial number invalid", active(f"rct_session={swapped}") == 401)
    check("forged entry next to a valid one: only the valid one counts", active(f"rct_session={swapped}~{e1}") == GOOD
          and len(json.loads(me(f"rct_session={swapped}~{e1}")[1])["accounts"]) == 1)
    check("signature of the other account does not match", active(f"rct_session={'.'.join(p1[:3] + [p2[3]])}") == 401)
    check("broken cookie: 401 instead of an error", all(active(f"rct_session={c}") == 401 for c in ("~~~", "a.b.c.d", ".1..", "~" * 500)))
    r = post("/api/pin", first, serial=SECOND, old=pin, new="Falscher-WR-1")
    check("changing the PIN for an inactive inverter: 409", r[0] == 409 and login(GOOD, pin)[0] == 200)
    r = post("/api/pin", post("/api/switch", first, serial=SECOND)[2].split(";")[0], serial=SECOND, old=PIN_SECOND, new="Zweite-PIN-1")
    changed = r[2].split(";")[0]
    check("PIN change: both accounts stay in this browser", r[0] == 200 and active(changed) == SECOND
          and len(json.loads(me(changed)[1])["accounts"]) == 2)
    check("PIN change: elsewhere only this account drops out", active(both) == GOOD
          and len(json.loads(me(both)[1])["accounts"]) == 1)
    again = login(SECOND, "Zweite-PIN-1", changed)[2]
    check("logging in again replaces the entry, the old one is logged out", again.count("~") == 1
          and active(f"rct_session={changed.split('=', 1)[1].split('~')[0]}") == 401)
    out = http("/api/logout", b"{}", cookie=again)[2].split(";")[0]
    check("logout affects only the active account", active(out) == GOOD and active(again) == GOOD and "~" not in out)
    check("logging out an unknown account changes nothing", active(post("/api/logout", out, serial=SECOND)[2].split(";")[0]) == GOOD)
    both = login(SECOND, "Zweite-PIN-1", out)[2]
    r = post("/api/logout", both, all=True)
    check("log out all: both entries invalid, cookie deleted", active(both) == 401 and "Max-Age=0" in r[2])
    check("logout without a cookie deletes none", http("/api/logout", b"{}")[2] is None)
    req = urllib.request.Request("http://127.0.0.1:18087/api/login", headers={"Content-Type": "text/plain"},
                                 data=json.dumps({"serial": GOOD, "pin": pin}).encode())
    try:
        code = urllib.request.urlopen(req, timeout=10).status
    except urllib.error.HTTPError as e:
        code = e.code
    check("login only as JSON (no foreign form)", code == 415, code)


async def fake_inverter(serial, seconds, lock_db_at=None):
    """Answers READ inverter_sn with `serial` and keeps sending PV power. -> (responses, disconnected?)"""
    r, w = await asyncio.open_connection("127.0.0.1", 18899)
    parser, sent, closed, t0 = FrameParser(), 0, False, time.monotonic()
    locker = None
    while time.monotonic() - t0 < seconds:
        if lock_db_at and locker is None and time.monotonic() - t0 > lock_db_at:
            locker = sqlite3.connect(DB, timeout=1, isolation_level=None)
            locker.execute("BEGIN IMMEDIATE")  # holds the write lock (like a long compaction)
        if locker and time.monotonic() - t0 > lock_db_at + 7:
            locker.execute("COMMIT")
            locker.close()
            locker = False
        try:
            data = await asyncio.wait_for(r.read(4096), 0.5)
        except asyncio.TimeoutError:
            data = None
        if data == b"":
            closed = True
            break
        out = b""
        for f in parser.feed(data or b""):
            if f.get("cmd") == 0x01 and f.get("oid") == 0x7924ABD9:
                out += build_frame(0x05, 0x7924ABD9, serial.encode() + b"\x00")
        out += build_frame(0x05, 0xDB11855B, struct.pack(">f", 1234.0))
        try:
            w.write(out)
            await w.drain()
            sent += 1
        except ConnectionError:
            closed = True
            break
    w.close()
    return sent, closed


def access_cli_tests():
    """rct_access: manage the approval list by command (enter hash, replace, remove, other lines unchanged)."""
    import rct_access
    path = os.path.join(WORK, "allowed_cli.txt")
    check("rct_access: new list with header and entry", not rct_access.add_entry(path, "test00000009", "Secret-42", "roof south")
          and open(path, encoding="utf-8").read() == rct_access.HEADER + f"TEST00000009  {hash_pin('TEST00000009', 'Secret-42')}  # roof south\n")
    with open(path, "a", encoding="utf-8") as f:
        f.write("# own comment\nTEST00000010\n")
    replaced = rct_access.add_entry(path, "TEST00000009", "New-PIN-7")
    lines = open(path, encoding="utf-8").read().splitlines()
    check("rct_access: existing entry replaced, comment, other lines and order stay",
          replaced and lines[2:] == [f"TEST00000009  {hash_pin('TEST00000009', 'New-PIN-7')}  # roof south",
                                     "# own comment", "TEST00000010"], lines)
    saved, cache = rct_inverter.ALLOWED_FILE, rct_inverter._access_cache
    rct_inverter.ALLOWED_FILE = path
    try:
        check("rct_access: logger reads the entry, new PIN matches",
              rct_inverter.check_pin("TEST00000009", "New-PIN-7", rct_inverter.access_list()["TEST00000009"])
              and rct_inverter.access_list()["TEST00000010"] == "")
    finally:
        rct_inverter.ALLOWED_FILE, rct_inverter._access_cache = saved, cache
    check("rct_access: list without hashes", rct_access.entries(path) == [("TEST00000009", True, "roof south"), ("TEST00000010", False, "")])
    bad = []
    for serial, pin in (("TEST00000009", "short"), ("TEST00000009", "with space"), ("TEST00000009", "with#hash"),
                        ("TEST00000009", "x" * 65), ("too-short", "Secret-42")):
        try:
            rct_access.add_entry(path, serial, pin)
            bad.append((serial, pin))
        except rct_access.UsageError:
            pass
    check("rct_access: invalid PIN or serial number rejected, list unchanged",
          not bad and open(path, encoding="utf-8").read().splitlines()[2:] == lines[2:], bad)
    check("rct_access: remove", rct_access.remove_entry(path, "test00000010") and not rct_access.remove_entry(path, "TEST00000010")
          and [s for s, _, _ in rct_access.entries(path)] == ["TEST00000009"])
    # called as in the container: PIN via stdin (no terminal), file via DB_PATH
    os.makedirs(os.path.join(WORK, "cli"), exist_ok=True)  # in the container: /data
    cli_env = dict(os.environ, DB_PATH=os.path.join(WORK, "cli", "rct.sqlite"), PYTHONIOENCODING="utf-8")
    r = subprocess.run([sys.executable, "-m", "rct_access", "add", "TEST00000011", "by", "command"], cwd=APP, input="Secret-99\n",
                       capture_output=True, text=True, encoding="utf-8", env=cli_env)
    cli = os.path.join(WORK, "cli", "allowed_serials.txt")
    check("rct_access: command enters the hash (PIN via stdin)", r.returncode == 0 and os.path.exists(cli)
          and f"TEST00000011  {hash_pin('TEST00000011', 'Secret-99')}  # by command" in open(cli, encoding="utf-8").read(),
          r.stdout + r.stderr)
    r = subprocess.run([sys.executable, "-m", "rct_access", "add", "TEST00000011"], cwd=APP, input="short\n",
                       capture_output=True, text=True, encoding="utf-8", env=cli_env)
    check("rct_access: command with too short PIN: exit code 2, error message", r.returncode == 2 and "PIN" in r.stderr, r.stderr)


def closed_within(sock, seconds):
    """True if the logger closes the connection within `seconds` (incoming queries are read)."""
    sock.settimeout(0.5)
    end = time.monotonic() + seconds
    while time.monotonic() < end:
        try:
            if sock.recv(4096) == b"":
                return True
        except socket.timeout:
            continue
        except ConnectionError:
            return True
    return False


def decode_tests():
    nan, inf = struct.pack(">f", float("nan")), struct.pack(">f", float("inf"))
    check("NaN/Inf from the inverter -> no value (otherwise invalid JSON)", decode_float(nan) is None
          and decode_float(inf) is None and decode_float(struct.pack(">f", 1.5)) == 1.5)
    check("broken counter (above 10 GWh) -> no value, a large real reading stays",
          decode_float(struct.pack(">f", 3e12)) is None and decode_float(struct.pack(">f", -3e12)) is None
          and decode_float(struct.pack(">f", -5e8)) == -5e8)
    check("NaN in the history -> None", decode_timeseries(b"\0" * 4 + struct.pack(">I", 1) + nan) == [(1, None)])


def parser_tests():
    """FrameParser: fragmented = in one piece, oversized frames discarded, no quadratic run time."""
    import random
    from rct_sniffer import START, ESCAPE, LONG_CMDS
    rnd = random.Random(1)

    def frame():
        cmd = rnd.choice([0x01, 0x05, 0x06] + sorted(LONG_CMDS))
        n = rnd.randint(0, 600 if cmd in LONG_CMDS else 240)
        return build_frame(cmd, rnd.getrandbits(32), bytes(rnd.choice([START, ESCAPE, 7, 0]) for _ in range(n)))
    stream = b"".join(frame() + bytes(rnd.randint(0, 255) for _ in range(rnd.randint(0, 3))) for _ in range(200))
    whole = FrameParser().feed(stream)
    p, parts, i = FrameParser(), [], 0
    while i < len(stream):
        n = rnd.randint(1, 40)
        parts += p.feed(stream[i:i + n])
        i += n
    check("parser: fragmented same as in one piece", parts == whole and len(whole) >= 200, len(whole))
    big = build_frame(sorted(LONG_CMDS)[0], 1, b"\0" * 20000)
    check("parser: oversized frame discarded, next one recognised",
          [f.get("oid") for f in FrameParser().feed(big + build_frame(0x01, 2))] == [2])
    p, t = FrameParser(), time.perf_counter()
    p.feed(bytes([START, sorted(LONG_CMDS)[0], 0x3F, 0x00]))
    for _ in range(15000):
        p.feed(b"\1")
    check("parser: 15000 single bytes fast (no quadratic run time)", time.perf_counter() - t < 1,
          f"{time.perf_counter() - t:.2f} s")


def link_tests():
    """LinkStats: response, push, lost, late, overlap, CRC error."""
    ls = LinkStats()
    ls.TIMEOUT = {"read": 0.05, "logger": 0.05}
    ls.subscribed = {"DB11855B"}
    resp = lambda oid, crc=True: {"cmd": 0x05, "oid": oid, "data": b"\x00\x00\x00\x00", "crc_ok": crc}  # noqa: E731
    ls.request("minute", [0x11111111, 0x22222222])
    ls.request("minute", [0x22222222])           # still pending -> overlap
    ls.frame(resp(0x11111111))                    # answered
    ls.frame(resp(0xDB11855B))                    # Push
    ls.frame(resp(0x33333333, crc=False))         # CRC error
    ls.frame({"error": "truncated"})
    time.sleep(0.1)
    ls.expire()                                   # 0x22222222 lost
    ls.frame(resp(0x22222222))                    # arrives after all -> late
    r = ls.report()
    check("LinkStats counts correctly",
          (r["sent"], r["answered"], r["lost"], r["late"], r["overlap"], r["pushes"], r["crc"], r["broken"])
          == (3, 1, 1, 1, 1, 1, 1, 1), r)
    check("LinkStats resets after the report", ls.report()["sent"] == 0)
    for oid in range(5000):
        ls.frame(resp(oid))
    r = ls.report()
    check("LinkStats: invented OIDs do not fill the memory", len(ls.last_rx) == ls.MAX_OIDS
          and r["pushes"] + r["other"] == 5000 and len(r["detail"]) < 20000, (len(ls.last_rx), r["pushes"], r["other"]))


def robustness_tests():
    """Edge cases: end of day shortly after midnight, sessions after a hard abort, approval list, serial number, sending."""
    import types
    import rct_sniffer
    import rct_store
    import rct_web
    path = os.path.join(WORK, "robust_test.sqlite")
    db = rct_sniffer.DB(path)
    con = db.con
    con.execute("INSERT INTO inverters(serial, last_seen) VALUES(?, '2026-07-02T12:00:00')", (GOOD,))
    for started in ("2026-07-02T10:00:00", "2026-07-02T13:00:00"):
        db.new_session("x", "server", None, started, GOOD)
    db.new_session("x", "server", None, "2026-07-02T09:00:00")
    db.close_orphans()
    got = [r[0][11:] for r in con.execute("SELECT ended FROM sessions ORDER BY id")]
    check("sessions ended after a hard abort", got == ["12:00:00", "13:00:00", "09:00:00"], got)

    tz = rct_store.LOCAL_TZ
    for day, hour, value in ((1, 23, 1000.0), (2, 12, 2000.0)):
        ts = dt.datetime(2026, 7, day, hour, tzinfo=tz).astimezone(dt.timezone.utc).isoformat(timespec="milliseconds")
        con.execute("INSERT INTO samples VALUES(?, 'load_total', ?, ?)", (GOOD, ts, value))

    # total counter broken (no values): the daily counter applies
    for hour, value in ((9, -500.0), (18, -3000.0)):
        ts = dt.datetime(2026, 7, 2, hour, tzinfo=tz).astimezone(dt.timezone.utc).isoformat(timespec="milliseconds")
        con.execute("INSERT INTO samples VALUES(?, 'grid_feed_day', ?, ?)", (GOOD, ts, value))
    got = rct_store.daily_from_samples(con, GOOD, dt.date(2026, 7, 2), dt.date(2026, 7, 2))["grid_feed_total"]
    check("without a total counter the daily counter applies", got == {dt.date(2026, 7, 2): (3.0, False)}, got)

    def days_at(minute):
        class Clock(dt.datetime):
            @classmethod
            def now(cls, tz=None):
                return cls(2026, 7, 3, 0, minute, tzinfo=tz)
        rct_store.dt = types.SimpleNamespace(datetime=Clock, date=dt.date, time=dt.time, timedelta=dt.timedelta, timezone=dt.timezone)
        try:
            rct_store.compact(path)
        finally:
            rct_store.dt = dt
        return [r[0] for r in con.execute("SELECT start FROM energy WHERE period='day' AND key='load_total' ORDER BY 1")]
    got = days_at(1), days_at(11)
    check("previous day compacted only 10 min after midnight (last values still in memory)",
          got == (["2026-07-01"], ["2026-07-01", "2026-07-02"]), got)

    saved, cache = rct_inverter.ALLOWED_FILE, rct_inverter._access_cache
    rct_inverter.ALLOWED_FILE = os.path.join(WORK, "allowed_bom.txt")
    with open(rct_inverter.ALLOWED_FILE, "wb") as f:
        f.write(b"\xef\xbb\xbf" + GOOD.encode() + b" x\n" + NEVER.encode() + b"  # Stra\xdfe\n")
    got = rct_inverter.access_list()
    c = Collector(con, None, "1.2.3.4:5", open_session=lambda s: 1, conn=1)
    c.handle([{"cmd": 5, "oid": 0x7924ABD9, "data": GOOD.lower().encode(), "crc_ok": True}])
    rct_inverter.ALLOWED_FILE, rct_inverter._access_cache = saved, cache
    check("approval list with BOM and foreign encoding readable", got == {GOOD: "x", NEVER: ""}, got)
    check("serial number in lower case: the same inverter", c.serial == GOOD
          and con.execute("SELECT COUNT(*) FROM inverters").fetchone()[0] == 1, c.serial)

    # truncated hash (list is being written): do not delete the self-chosen PIN
    old, dropped = (rct_inverter.access_list, rct_web._drop_own_pin, dict(rct_web._own_pins)), []
    full = hash_pin(GOOD, PIN, 1)
    rct_web._drop_own_pin, rct_web._own_pins = dropped.append, {GOOD: ("old", "own", "")}
    try:
        rct_inverter.access_list = lambda: {GOOD: full[:-5]}
        half = rct_web._pin_hash(GOOD), list(dropped)
        rct_inverter.access_list = lambda: {GOOD: full}
        check("own PIN: only a complete new hash discards it", half == (full[:-5], [])
              and rct_web._pin_hash(GOOD) == full and dropped == [GOOD], (half, dropped))
    finally:
        rct_inverter.access_list, rct_web._drop_own_pin, rct_web._own_pins = old
    con.close()


async def slow_reader_test():
    """If the peer does not read the response, the connection is aborted after SEND_TIMEOUT."""
    import types
    import rct_web
    aborted = []

    class Writer:
        transport = types.SimpleNamespace(abort=lambda: aborted.append(1))

        def close(self):
            pass

        async def wait_closed(self):
            await asyncio.sleep(60)
    saved, rct_web.SEND_TIMEOUT = rct_web.SEND_TIMEOUT, 0.05
    try:
        await rct_web._close(Writer())
    finally:
        rct_web.SEND_TIMEOUT = saved
    check("response not read: aborted", aborted == [1])


async def driver_tests():
    """Driver: 300 s package without unused and fresh values, logger queries one by one, archive at most daily."""
    class Writer:
        def __init__(self):
            self.writes = []

        def write(self, data):
            self.writes.append(FrameParser().feed(data))

        async def drain(self):
            pass

    con = sqlite3.connect(":memory:", isolation_level=None)
    con.execute("CREATE TABLE sessions(id INTEGER PRIMARY KEY, serial TEXT)")
    ensure_schema(con)
    col = Collector(con, 1, "test")
    col.serial = "TEST"
    w = Writer()
    drv = Driver(w, load_profile(os.path.join(APP, "subscription.json")), build_frame, col)
    drv.REPLY_TIMEOUT, drv.LOGGER_PAUSE, drv.RETRY_PAUSE, drv.LOGGER_TRIES = 0.05, 0, 0, 1
    used = [o for o in drv.p["batch"][1] if f"{o:08X}" in DASHBOARD]
    col.link.last_rx[f"{used[0]:08X}"] = time.monotonic()  # just arrived by itself
    await drv._batch(0)
    sent = [f["oid"] for x in w.writes for f in x]
    check("300 s package: only used values that are not fresh", len(sent) == len(used) - 1 and used[0] not in sent
          and len(used) < len(drv.p["batch"][1]), f"{len(sent)} of {len(drv.p['batch'][1])}")
    chunk = drv.p["batch"][2]
    check("300 s package in batches", len(w.writes) > 1 and all(len(x) <= chunk for x in w.writes),
          [len(x) for x in w.writes])
    w.writes.clear()
    await drv._load(0)
    check("house consumption in its own cycle, not in the heartbeat", [f["oid"] for f in w.writes[0]] == [0x1AC87AA0]
          and drv.p["load"][0] < drv.p["heartbeat"][0] and 0x1AC87AA0 not in drv.p["heartbeat"][1])
    w.writes.clear()
    live = drv.p["live"][1]
    check("live power values in the profile, all in the dashboard", live and all(f"{o:08X}" in DASHBOARD for o in live))
    col.link.last_rx[f"{live[0]:08X}"] = time.monotonic()  # just arrived from the inverter
    await drv._heartbeat(0)
    sent = [f["oid"] for f in w.writes[0]]
    check("heartbeat reads only live power values that are not fresh", live[0] not in sent
          and all(o in sent for o in live[1:]) and 0x7924ABD9 in sent, [f"{o:08X}" for o in sent])
    w.writes.clear()
    await drv._history(0)
    check("history: logger queries one by one (one per send)", len(w.writes) == len(HISTORY)
          and all(len(x) == 1 and x[0]["cmd"] == 0x02 for x in w.writes), [len(x) for x in w.writes])
    w.writes.clear()
    col.fetch_done("archive")
    await drv._archive()
    check("archive skipped after a run on the same day (also after reconnect)", not w.writes)
    yesterday = (dt.datetime.now(rct_inverter.LOCAL_TZ) - dt.timedelta(days=1)).astimezone(dt.timezone.utc)
    con.execute("UPDATE fetch_state SET last_ok=? WHERE serial='TEST' AND task='archive'",
                (yesterday.isoformat(timespec="milliseconds"),))
    await drv._backfill(5)  # hourly check: archive from the previous day -> due, only archive (no history)
    oids = {f"{x[0]['oid']:08X}" for x in w.writes}
    check("archive due on the next local day (hourly check), without history",
          oids and oids <= set(ARCHIVE_OIDS), sorted(oids))


async def gap_tests():
    """Unanswered logger queries: retry a limited number of times, remember the rest as a gap and fetch it later a limited number of times."""
    day = 86400
    now = rct_inverter.wr_now_raw()
    end = now - now % day - 1  # yesterday 23:59:59
    data = [(end - i * day, float(i + 1)) for i in range(50)]
    oid = next(o for o, v in ARCHIVE_OIDS.items() if v == ("day", "grid_feed"))

    def setup():
        con = sqlite3.connect(":memory:", isolation_level=None)
        con.execute("CREATE TABLE sessions(id INTEGER PRIMARY KEY, serial TEXT)")
        ensure_schema(con)
        col = Collector(con, 1, "test")
        col.serial = "TEST"

        class WR:  # answers in pages (10 values before t); drop(n) = True: the n-th query of the OID stays unanswered
            asked, drop, late = [], staticmethod(lambda n: False), None

            def write(self, raw):
                for f in FrameParser().feed(raw):
                    o, t = f"{f['oid']:08X}", int.from_bytes(f["data"], "big")
                    if o != oid:
                        page = []
                    else:
                        self.asked.append(t)
                        if self.drop(len(self.asked)):
                            continue
                        page = [(x, v) for x, v in data if x < t][:10]
                    reply = [{"cmd": 0x06, "oid": f["oid"], "crc_ok": True, "data": struct.pack(">I", t)
                              + b"".join(struct.pack(">If", *e) for e in page)}]
                    if self.late and o == oid and len(self.asked) == 2:  # 2nd query: first the old response, then the real one
                        col.handle(self.late)
                        asyncio.get_running_loop().call_later(0.05, col.handle, reply)
                        continue
                    self.late = self.late if self.late is None else reply
                    col.handle(reply)

            async def drain(self):
                pass

        wr = WR()
        wr.asked = []
        drv = Driver(wr, load_profile(os.path.join(APP, "subscription.json")), build_frame, col)
        drv.REPLY_TIMEOUT, drv.LOGGER_PAUSE, drv.RETRY_PAUSE, drv.GAP_INTERVAL = 0.2, 0, 0, 0
        count = lambda: con.execute("SELECT count(*) FROM archive WHERE key='grid_feed' AND period='day'").fetchone()[0]  # noqa: E731
        gap = lambda: con.execute("SELECT from_raw, tries FROM gaps WHERE oid=?", (oid,)).fetchone()  # noqa: E731
        return con, col, wr, drv, count, gap

    con, col, wr, drv, count, gap = setup()
    wr.drop = lambda n: n in (2, 3)
    await drv._archive()
    check("logger query: 2 failures are retried at once, no gap", count() == 50 and gap() is None,
          (count(), gap()))

    con, col, wr, drv, count, gap = setup()
    wr.late = []
    got, rest = await drv._read_back(oid, end + 1, 400)
    check("late duplicate response does not end the backfill", (got, rest, count()) == (50, None, 50),
          (got, rest, count()))

    con, col, wr, drv, count, gap = setup()
    stale = [{"cmd": 0x06, "oid": int(oid, 16), "crc_ok": True,  # response to the 1st page (values from end + 1 - ...)
              "data": struct.pack(">I", end + 1) + b"".join(struct.pack(">If", *e) for e in data[:10])}]
    wr.drop = lambda n: n in (2, 3, 4)  # 2nd page: all three attempts without response ...
    write = wr.write

    def write_stale(raw):
        write(raw)
        if len(wr.asked) == 4:  # ... only in the last one the response to the 1st page arrives again
            col.handle(stale)
    wr.write = write_stale
    got, rest = await drv._read_back(oid, end + 1, 400)
    check("only a late response in the last attempt: page counts as unanswered (gap instead of \"done\")",
          (got, rest) == (10, data[9][0] - 1), (got, rest))

    con, col, wr, drv, count, gap = setup()
    writes = []
    write = wr.write
    wr.write = lambda raw: (writes.append(raw), write(raw))
    col.serial, drv.SERIAL_WAIT = None, 0.5
    await drv._backfill(0)
    await drv._archive()
    check("without a serial number neither history nor archive queried", not writes, len(writes))

    con, col, wr, drv, count, gap = setup()
    wr.drop = lambda n: n > 2  # no response from the 3rd page on
    await drv._archive()
    check("gap remembered after 3 attempts", count() == 20 and len(wr.asked) == 5 and gap() == (data[19][0] - 1, 0),
          (count(), len(wr.asked), gap()))
    drv.GAP_INTERVAL = 3000
    await drv._fetch_gaps()
    n = len(wr.asked)
    await drv._fetch_gaps()
    check("gap: second attempt only after GAP_INTERVAL", n == 8 and len(wr.asked) == n and gap()[1] == 1, (n, gap()))
    drv.GAP_INTERVAL = 0
    for _ in range(10):
        await drv._fetch_gaps()
    check("gap: given up after 5 attempts", len(wr.asked) == 5 + 5 * 3 and gap()[1] == 5, (len(wr.asked), gap()))
    col.gaps_detect()
    await drv._fetch_gaps()
    check("a gap given up is not detected again", len(wr.asked) == 20 and gap()[1] == 5, (len(wr.asked), gap()))
    con.execute("DELETE FROM fetch_state")  # next day: archive due again, the inverter still does not answer
    await drv._archive()
    await drv._fetch_gaps()
    check("a gap given up stays given up while the inverter returns nothing (no new attempts per day)",
          len(wr.asked) == 20 + 3 and gap()[1] == 5, (len(wr.asked), gap()))
    col.gap_add(oid, gap()[0], None, answered=True)
    check("once the inverter returns values again, a new gap gets new attempts", gap()[1] == 0, gap())

    con, col, wr, drv, count, gap = setup()  # old data without a remembered gap
    col._write([("arch", "day", "grid_feed", data[:20]), ("arch", "day", "pv_a", data)])
    col.gaps_detect()
    found = {r[0] for r in con.execute("SELECT oid FROM gaps WHERE from_raw IS NOT NULL")}
    await drv._fetch_gaps()
    got = dict(con.execute("SELECT ts_raw, value FROM archive WHERE key='grid_feed'").fetchall())
    day_oids = {o for o, v in ARCHIVE_OIDS.items() if v[0] == "day" and v[1] != "pv_a"}
    check("old gap detected and fetched", found == day_oids and got == dict(data) and gap()[0] is None,
          (len(found), len(got), gap()))
    n = len(wr.asked)
    col.gaps_detect()
    await drv._fetch_gaps()
    check("a finished gap is not queried again", len(wr.asked) == n, len(wr.asked))


def archive_write_tests():
    """Archive: entries older than the most recent stored one are never overwritten, new ones and the most recent are."""
    con = sqlite3.connect(":memory:", isolation_level=None)
    con.execute("CREATE TABLE sessions(id INTEGER PRIMARY KEY, serial TEXT)")
    ensure_schema(con)
    col = Collector(con, 1, "test")
    col.serial = "TEST"
    day = 86400
    col._write([("arch", "day", "pv_a", [(10 * day, 1000.0), (11 * day, 2000.0)])])
    col._write([("arch", "day", "pv_a", [(10 * day, 9999.0), (11 * day, 2500.0), (12 * day, 3000.0)])])
    got = dict(con.execute("SELECT ts_raw, value FROM archive WHERE serial='TEST' AND key='pv_a'").fetchall())
    check("archive: old day not overwritten, most recent and new taken over",
          got == {10 * day: 1000.0, 11 * day: 2500.0, 12 * day: 3000.0}, got)

    # a planted entry in the future (e.g. 2100) must not become the "most recent state"
    now = rct_inverter.wr_now_raw()
    today = now - now % day + day - 1  # today 23:59:59 like a real daily entry
    oid = next(o for o, (p, k) in ARCHIVE_OIDS.items() if (p, k) == ("day", "pv_b"))
    resp = lambda entries: [{"cmd": 0x06, "oid": int(oid, 16), "crc_ok": True,  # noqa: E731
                             "data": struct.pack(">I", now) + b"".join(struct.pack(">If", t, v) for t, v in entries)}]
    col.handle(resp([(today - day, 500.0), (4102444799, 1e9)]))  # 4102444799 = 2099-12-31 23:59:59
    col.handle(resp([(today - day, 600.0)]))
    got = dict(con.execute("SELECT ts_raw, value FROM archive WHERE serial='TEST' AND key='pv_b'").fetchall())
    check("archive: timestamp in the future discarded, most recent day keeps growing",
          got == {today - day: 600.0} and col.replies[oid][1] == 1, got)
    col.handle(resp([(today, 700.0), (today + 100, 800.0)]))  # today; not the end of a day = no archive entry
    got = dict(con.execute("SELECT ts_raw, value FROM archive WHERE serial='TEST' AND key='pv_b'").fetchall())
    check("archive: today's entry accepted, time other than the end of a day discarded",
          got == {today - day: 600.0, today: 700.0}, got)


def unexpected_reply_tests():
    """Port 8899: logger responses only to own queries, limited in number and time; write error = no response."""
    con = sqlite3.connect(":memory:", isolation_level=None)
    con.execute("CREATE TABLE sessions(id INTEGER PRIMARY KEY, serial TEXT)")
    ensure_schema(con)
    col = Collector(con, 1, "test")
    col.serial = "TEST"
    oid = next(iter(HISTORY))
    now = rct_inverter.wr_now_raw()
    resp = lambda entries: [{"cmd": 0x06, "oid": int(oid, 16), "crc_ok": True,  # noqa: E731
                             "data": struct.pack(">I", now) + b"".join(struct.pack(">If", t, 1.0) for t in entries)}]
    count = lambda: con.execute("SELECT count(*) FROM history").fetchone()[0]  # noqa: E731
    col.handle(resp([now - 300]))
    check("logger response without driver (proxy) accepted", count() == 1, count())
    Driver(None, load_profile(os.path.join(APP, "subscription.json")), build_frame, col)
    col.handle(resp([now - 600]))
    check("unrequested logger response discarded and not counted", count() == 1 and col.replies[oid][0] == 1, count())
    col.expect(oid)
    for i in range(rct_inverter.LOGGER_REPLIES + 5):
        col.handle(resp([now - 900 - i]))
    check("only LOGGER_REPLIES responses per query", count() == 1 + rct_inverter.LOGGER_REPLIES, count())
    n = count()
    col.expect(oid)
    col.handle(resp([now - 5000 - i for i in range(1000)] + [now - 100 * 86400]))
    check("at most LOGGER_REPLY_MAX values per response", count() == n + rct_inverter.LOGGER_REPLY_MAX, count())
    n = count()
    col.handle(resp([now - 100 * 86400, now - 86400]))
    check("history older than the backfill range discarded", count() == n + 1, count())
    col.expect(oid)
    col.expected[oid][1] -= rct_inverter.LOGGER_REPLY_WINDOW + 1
    col.handle(resp([now - 1200]))
    check("logger response long after the query discarded", count() == n + 1, count())
    col.expect(oid)
    before, write = col.replies[oid], col._write

    def locked(_):
        raise sqlite3.OperationalError("database is locked")
    col._write = locked
    col.handle(resp([now - 1500]))
    check("a response not stored does not count (driver asks again)", col.replies[oid] == before, col.replies[oid])
    col._write = write
    col.handle(resp([now - 1500]))
    check("retry after a write error stored", count() == n + 2 and col.replies[oid][0] == before[0] + 1, count())


def pending_reply_tests():
    """Logger responses before the serial number (MODE=proxy): counted as a response only after being stored."""
    con = sqlite3.connect(":memory:", isolation_level=None)
    con.execute("CREATE TABLE sessions(id INTEGER PRIMARY KEY, serial TEXT)")
    ensure_schema(con)
    col = Collector(con, 1, "test")
    oid, now = next(iter(HISTORY)), rct_inverter.wr_now_raw()
    col.handle([{"cmd": 0x06, "oid": int(oid, 16), "crc_ok": True,
                 "data": struct.pack(">I", now) + struct.pack(">If", now - 300, 1.0)}])
    check("logger response before the serial number not counted yet", oid not in col.replies and col.pending_replies,
          col.replies)
    col.serial = "TEST"
    col.handle([])
    stored = con.execute("SELECT count(*) FROM history").fetchone()[0]
    check("... counted after being stored", stored == 1 and col.replies.get(oid, (0,))[0] == 1 and not col.pending_replies,
          (stored, col.replies))


def reload_tests():
    """Auto reload: code that cannot be imported (not only syntax errors) does not trigger a restart."""
    import rct_reload
    base = os.path.join(WORK, "reload")
    for name, files in (("ok", {"rct_a.py": "X = 1\n"}),
                        ("bad", {"rct_a.py": "X = 1\n", "rct_b.py": "import rct_a\nY = not_defined\n"}),
                        ("missing", {"rct_b.py": "import rct_a\n"})):
        os.makedirs(os.path.join(base, name))
        for fn, text in files.items():
            with open(os.path.join(base, name, fn), "w", encoding="utf-8") as f:
                f.write(text)
    bad, missing = (rct_reload._import_errors(os.path.join(base, n)) for n in ("bad", "missing"))
    check("reload: import errors detected (NameError, missing module), without syntax errors",
          not rct_reload._syntax_errors(os.path.join(base, "bad")) and "NameError" in "".join(bad)
          and "rct_a" in "".join(missing) and rct_reload._import_errors(os.path.join(base, "ok")) == [], (bad, missing))
    check("reload: the real code can be imported", rct_reload._import_errors(APP) == [],
          rct_reload._import_errors(APP))


def retention_tests():
    """Cleanup: power values DETAIL_DAYS, counters COUNTER_DAYS (only after compaction), link_stats LINK_DAYS."""
    import rct_store
    path = os.path.join(WORK, "retention_test.sqlite")
    con = sqlite3.connect(path, isolation_level=None)
    con.execute("CREATE TABLE sessions(id INTEGER PRIMARY KEY, started TEXT, ended TEXT, peer TEXT, serial TEXT)")
    ensure_schema(con)
    rct_store.ensure_schema(con)
    con.execute("INSERT INTO inverters(serial) VALUES(?)", (GOOD,))
    today = dt.datetime.now(rct_inverter.LOCAL_TZ).date()
    noon = lambda ago: dt.datetime.combine(today - dt.timedelta(days=ago), dt.time(12), rct_inverter.LOCAL_TZ) \
        .astimezone(dt.timezone.utc).isoformat(timespec="milliseconds")  # noqa: E731
    C, L, D = rct_inverter.COUNTER_DAYS, rct_inverter.LINK_DAYS, rct_inverter.DETAIL_DAYS
    for ago in range(C + 5):
        con.execute("INSERT INTO samples VALUES(?,'load_total',?,?)", (GOOD, noon(ago), 1e6 - ago * 2000.0))
    for ago in (1, C + 10, D - 1, D + 1):
        con.execute("INSERT INTO samples VALUES(?,'grid_power',?,1)", (GOOD, noon(ago)))
    con.execute("INSERT INTO samples VALUES(?,'ac_power',?,1)", (GOOD, noon(1)))  # no longer recorded
    for ago in (1, L - 1, L + 1):
        con.execute("INSERT INTO link_stats(serial, ts) VALUES(?,?)", (GOOD, noon(ago)))
    days = lambda: con.execute("SELECT start, value FROM energy WHERE period='day' AND key='load_total' ORDER BY 1").fetchall()  # noqa: E731
    rct_store.compact(path)
    n = {k: c for k, c in con.execute("SELECT key, count(*) FROM samples GROUP BY key")}
    first = days()
    check("retention: counters shorter, power values long, legacy keys gone", n == {"load_total": C + 1, "grid_power": 3}, n)
    check("retention: connection statistics LINK_DAYS", con.execute("SELECT count(*) FROM link_stats").fetchone()[0] == 2)
    check("all days compacted before the counters are deleted", len(first) == C + 4 and all(v == 2.0 for _, v in first[1:]), len(first))
    rct_store.compact(path)
    check("second run does not change the daily values", days() == first)
    con.close()


def compact_lock_tests():
    """If the logger writes while compaction reads the archive, compaction must not fail with "database is locked"."""
    import rct_store
    path = os.path.join(WORK, "compact_lock_test.sqlite")
    con = sqlite3.connect(path, isolation_level=None, timeout=0)
    con.execute("PRAGMA journal_mode=WAL")
    con.execute("CREATE TABLE sessions(id INTEGER PRIMARY KEY, started TEXT, ended TEXT, peer TEXT, serial TEXT)")
    ensure_schema(con)
    rct_store.ensure_schema(con)
    con.execute("INSERT INTO inverters(serial) VALUES(?)", (GOOD,))
    con.execute("INSERT INTO energy VALUES(?,'day','2026-01-10','pv_a_total',1,1,1)", (GOOD,))
    for day in (10, 11):
        end = int(dt.datetime(2026, 1, day, 23, 59, 59, tzinfo=dt.timezone.utc).timestamp())
        con.execute("INSERT INTO archive VALUES(?,'day','pv_a',?,'',5000)", (GOOD, end))
    original, tried = rct_store.archive_complete_days, []

    def read_then_foreign_write(*args):
        result = original(*args)
        try:
            con.execute("INSERT INTO fetch_state VALUES(?,'test','')", (GOOD,))
            tried.append("written")
        except sqlite3.OperationalError:
            tried.append("locked")  # in operation the logger waits briefly here
        return result
    rct_store.archive_complete_days = read_then_foreign_write
    try:
        rct_store.compact(path)
        error = None
    except sqlite3.OperationalError as e:
        error = e
    finally:
        rct_store.archive_complete_days = original
    value = con.execute("SELECT value FROM energy WHERE period='day'").fetchone()[0]
    check("compaction despite the logger writing at the same time", error is None and tried and value == 5, (error, tried, value))
    con.close()


def battery_tests():
    """Battery ageing: one value per local day of reception, invalid values discarded, inverters separate."""
    import rct_store
    local_tz, rct_store.LOCAL_TZ = rct_store.LOCAL_TZ, dt.timezone(dt.timedelta(hours=2))  # independent of the tzdata of the computer
    path = os.path.join(WORK, "battery_test.sqlite")
    con = sqlite3.connect(path, isolation_level=None)
    con.execute("CREATE TABLE sessions(id INTEGER PRIMARY KEY, started TEXT, ended TEXT, peer TEXT, serial TEXT)")
    ensure_schema(con)
    con.execute("INSERT INTO inverters(serial) VALUES(?)", (GOOD,))

    def run(soh, cycles, soh_ts, cycles_ts=None):
        for oid, key, value, ts in (("381B8BF9", "battery_soh", soh, soh_ts),
                                    ("C0DF2978", "battery_cycles", cycles, cycles_ts or soh_ts)):
            con.execute("INSERT OR REPLACE INTO latest(serial, oid, key, ts, value) VALUES(?,?,?,?,?)",
                        (GOOD, oid, key, ts, value))
        rct_store.compact(path)
        return rct_store.battery_days(con, GOOD)
    con.execute("DELETE FROM latest")
    rct_store.compact(path)
    check("battery: no values, no row", rct_store.battery_days(con, GOOD) == [])
    run(0.99, 67, "2026-07-01T08:00:00.000+00:00")
    got = run(0.98, 68, "2026-07-01T21:30:00.000+00:00")
    check("battery: the last value of the day applies", got == [["2026-07-01", 0.98, 68]], got)
    got = run(0.97, 69, "2026-07-01T22:30:00.000+00:00")  # 00:30 local time
    check("battery: day by local time of reception", got[1:] == [["2026-07-02", 0.97, 69]], got)
    check("battery: inverter offline = gap, nothing carried forward", run(0.97, 69, "2026-07-01T22:30:00.000+00:00") == got)
    check("battery: invalid SoH discarded", all(run(v, 70, "2026-07-03T10:00:00.000+00:00") == got for v in (0, 1.5, None)))
    got = run(0.96, 69, "2026-07-04T10:00:00.000+00:00", "2026-07-02T10:00:00.000+00:00")
    check("battery: cycles of another day not taken over", got[-1] == ["2026-07-04", 0.96, None], got)
    check("battery: another inverter sees nothing", rct_store.battery_days(con, "OTHER0000001") == [])
    con.close()
    rct_store.LOCAL_TZ = local_tz


def soc_usage_tests():
    """Battery usage: phase from charge peak to the next charge peak (across midnight), days without charging, calibration,
    gaps, open phase, upgrading old databases, inverters separate; plus delivered kWh from phase and counters."""
    import rct_store
    path = os.path.join(WORK, "soc_usage_test.sqlite")
    con = sqlite3.connect(path, isolation_level=None)
    con.execute("CREATE TABLE sessions(id INTEGER PRIMARY KEY, started TEXT, ended TEXT, peer TEXT, serial TEXT)")
    # database of an old version: soc_days without phase columns, day without history (already deleted)
    con.execute("CREATE TABLE soc_days(serial TEXT, day TEXT, soc_min REAL, soc_max REAL, n INT, PRIMARY KEY(serial, day))")
    con.execute("INSERT INTO soc_days VALUES(?, '2026-05-20', 0.07, 0.97, 288)", (GOOD,))
    ensure_schema(con)
    rct_store.ensure_schema(con)
    check("battery usage: phase columns added to an old database", {"peak", "trough", "wh", "cover"}
          <= {r[1] for r in con.execute("PRAGMA table_info(soc_days)")})
    con.executemany("INSERT INTO inverters(serial) VALUES(?)", ((GOOD,), ("OTHER0000001",), ("GAP000000001",)))

    def curve(serial, points):
        """SoC linear between (local time, SoC) every 5 min, plus the battery power of a 10 kWh battery
        (+ = discharging)."""
        rows = []
        for (a, va), (b, vb) in zip(points, points[1:]):
            ta, tb = dt.datetime.fromisoformat(a), dt.datetime.fromisoformat(b)
            steps = int((tb - ta) / dt.timedelta(minutes=5))
            for i in range(1, steps + 1):
                t = ta + dt.timedelta(minutes=5 * i)
                v, prev = va + (vb - va) * i / steps, va + (vb - va) * (i - 1) / steps
                utc = (t - dt.timedelta(hours=2)).strftime("%Y-%m-%dT%H:%M:%S+00:00")
                rows += [(serial, "soc", utc, t.strftime("%Y-%m-%dT%H:%M:%S"), round(v, 6)),
                         (serial, "battery", utc, t.strftime("%Y-%m-%dT%H:%M:%S"), round((prev - v) * 10000 * 12, 3))]
        con.execute("BEGIN")  # one transaction: in autocommit every row costs an fsync (Windows ~5 ms per row)
        con.executemany("INSERT OR REPLACE INTO history VALUES(?,?,?,?,?)", rows)
        con.execute("COMMIT")

    curve(GOOD, [("2026-05-31T23:55", 0.07), ("2026-06-01T10:00", 0.07),
                 ("2026-06-01T15:00", 0.97), ("2026-06-02T08:00", 0.07),  # Mon: completely full, completely empty overnight
                 ("2026-06-02T15:00", 0.52), ("2026-06-03T08:00", 0.07),  # Tue: half
                 ("2026-06-03T15:00", 0.97), ("2026-06-04T08:00", 0.52),  # Wed: summer, lower half unused
                 ("2026-06-04T15:00", 0.97), ("2026-06-05T06:00", 0.30),  # Thu: discharges until Sat morning
                 ("2026-06-06T06:00", 0.10),                              # Fri: does not charge (peak = rest at midnight)
                 ("2026-06-06T14:00", 0.40), ("2026-06-07T08:00", 0.07),  # Sat
                 ("2026-06-07T15:00", 0.99), ("2026-06-08T08:00", 0.07),  # Sun: calibration charge
                 ("2026-06-08T15:00", 0.60), ("2026-06-09T06:00", 0.30),  # Mon
                 ("2026-06-09T15:00", 0.70), ("2026-06-09T23:55", 0.50)])  # Tue: phase still running
    curve("OTHER0000001", [("2026-05-31T23:55", 0.5), ("2026-06-01T15:00", 0.6), ("2026-06-02T06:00", 0.5),
                           ("2026-06-02T15:00", 0.6)])
    rct_store.record_soc_days(con, GOOD, dt.date(2026, 6, 9))
    phases = {p[0]: (p[1], p[2], p[5]) for p in rct_store.soc_phases(con, GOOD)}
    check("battery usage: phase across midnight, day without charging = 0, calibration, open phase", phases == {
        "2026-05-20": ("teil", None, None),
        "2026-06-01": ("ok", 1.0, 9.0), "2026-06-02": ("ok", 0.5, 4.5), "2026-06-03": ("ok", 0.5, 4.5),
        "2026-06-04": ("ok", round(0.87 / 0.9, 4), 8.7), "2026-06-05": ("ok", 0.0, None),
        "2026-06-06": ("ok", round(0.33 / 0.9, 4), 3.3), "2026-06-07": ("kal", None, 9.2),
        "2026-06-08": ("ok", round(0.3 / 0.9, 4), 3.0), "2026-06-09": ("offen", round(0.2 / 0.9, 4), 2.0)}, phases)
    peak_ts = dict(con.execute("SELECT day, peak_ts FROM soc_days WHERE serial=? AND day >= '2026-06-01'", (GOOD,)))
    check("battery usage: time of the charge peak (last one at the highest value, without charging = peak at midnight)",
          (peak_ts["2026-06-01"], peak_ts["2026-06-05"], peak_ts["2026-06-09"])
          == ("2026-06-01T15:00:00", "2026-06-05T00:00:00", "2026-06-09T15:00:00"), peak_ts)
    con.execute("ALTER TABLE soc_days DROP COLUMN peak_ts")
    rct_store.ensure_schema(con)
    check("battery usage: peak_ts filled in from the history in an old database", peak_ts == dict(con.execute(
        "SELECT day, peak_ts FROM soc_days WHERE serial=? AND day >= '2026-06-01'", (GOOD,))) and con.execute(
        "SELECT peak_ts FROM soc_days WHERE serial=? AND day='2026-05-20'", (GOOD,)).fetchone() == (None,))
    weeks = rct_store.soc_weeks(con, GOOD)
    w = {x[0]: x for x in weeks}["2026-06-01"]
    check("battery usage: week = mean of the valid phases, calibration counted",
          w[1] == round((1 + 0.5 + 0.5 + 0.87 / 0.9 + 0 + 0.33 / 0.9) / 6, 4) and w[4:6] == [6, 1], w)
    check("battery usage: days Mon..Sun with usage, kWh of the phase and kind", [d[1:] for d in w[7]] == [
        [9.0, "ok"], [4.5, "ok"], [4.5, "ok"], [8.7, "ok"], [None, "ok"], [3.3, "ok"], [9.2, "kal"]], w[7])
    check("battery usage: most recent day open",
          {x[0]: x for x in weeks}["2026-06-08"][7][:3] == [[round(0.3 / 0.9, 4), 3.0, "ok"], [round(0.2 / 0.9, 4), 2.0, "offen"],
                                                           [None, None, None]], weeks[-1])
    check("battery usage: other inverter separate", [p[:3] for p in rct_store.soc_phases(con, "OTHER0000001")] == [] and
          rct_store.record_soc_days(con, "OTHER0000001", dt.date(2026, 6, 2)) is None and
          [p[:3] for p in rct_store.soc_phases(con, "OTHER0000001")] == [
           ("2026-06-01", "ok", round(0.1 / 0.9, 4)), ("2026-06-02", "offen", 0.0)] and len(rct_store.soc_phases(con, GOOD)) == 10)
    curve(GOOD, [("2026-06-09T23:55", 0.50), ("2026-06-10T08:00", 0.20), ("2026-06-10T15:00", 0.80)])
    rct_store.record_soc_days(con, GOOD, dt.date(2026, 6, 9))  # 10 June still running: already charging, but does not close
    check("battery usage: open phase provisional until charging on the current day", rct_store.soc_phases(con, GOOD)[-1][:3]
          == ("2026-06-09", "offen", round(0.5 / 0.9, 4)) and rct_store.soc_phases(con, GOOD)[-1][5] == 5.0,
          rct_store.soc_phases(con, GOOD)[-1])
    rct_store.record_soc_days(con, GOOD, dt.date(2026, 6, 10))
    check("battery usage: phase closes with the next charge peak", rct_store.soc_phases(con, GOOD)[-2][:3]
          == ("2026-06-09", "ok", round(0.5 / 0.9, 4)), rct_store.soc_phases(con, GOOD)[-2:])

    gap = "GAP000000001"  # gap of 7 h in the night after Monday
    curve(gap, [("2026-05-31T23:55", 0.07), ("2026-06-01T08:00", 0.07), ("2026-06-01T15:00", 0.97),
                ("2026-06-02T08:00", 0.07), ("2026-06-02T15:00", 0.97), ("2026-06-03T08:00", 0.07),
                ("2026-06-03T15:00", 0.97), ("2026-06-03T23:55", 0.70)])
    con.execute("DELETE FROM history WHERE serial=? AND ts_local >= '2026-06-01T20' AND ts_local < '2026-06-02T03'", (gap,))
    rct_store.record_soc_days(con, gap, dt.date(2026, 6, 3))
    check("battery usage: phase with a gap does not count", [p[1:3] for p in rct_store.soc_phases(con, gap)] == [
        ("teil", None), ("ok", 1.0), ("offen", round(0.27 / 0.9, 4))], rct_store.soc_phases(con, gap))
    con.execute("DELETE FROM history WHERE serial=? AND ts_local >= '2026-06-02T18' AND ts_local < '2026-06-03'", (gap,))
    rct_store.record_soc_days(con, gap, dt.date(2026, 6, 3))
    check("battery usage: fewer values do not replace a phase", con.execute(
        "SELECT cover, round(wh) FROM soc_days WHERE serial=? AND day='2026-06-02'", (gap,)).fetchone() == (1.0, 9000), gap)
    # charge peak on 3 June moves later (same height later): the phase of 2 June now has fewer values but is still replaced
    con.execute("INSERT OR REPLACE INTO history VALUES(?, 'soc', '2026-06-03T14:00:00+00:00', '2026-06-03T16:00:00', 0.97)",
                (gap,))
    rct_store.record_soc_days(con, gap, dt.date(2026, 6, 3))
    ts = con.execute("SELECT day, peak_ts, end_ts, cover FROM soc_days WHERE serial=? ORDER BY day", (gap,)).fetchall()
    check("battery usage: a moved charge peak replaces the phase before despite fewer values, end = next start",
          [r[1:3] for r in ts] == [("2026-06-01T15:00:00", "2026-06-02T15:00:00"),
                                   ("2026-06-02T15:00:00", "2026-06-03T16:00:00"), ("2026-06-03T16:00:00", None)]
          and ts[1][3] < 1.0, ts)
    con.execute("UPDATE soc_days SET peak_ts=NULL, end_ts=NULL WHERE serial=?", (gap,))
    con.execute("ALTER TABLE soc_days DROP COLUMN end_ts")
    rct_store.ensure_schema(con)
    check("battery usage: end_ts filled in in an old database (open phase without end)", ts == con.execute(
        "SELECT day, peak_ts, end_ts, cover FROM soc_days WHERE serial=? ORDER BY day", (gap,)).fetchall(), ts)
    check("battery usage: daily values", [round(rct_store.soc_use(*x), 3) for x in ((0.52, 0.97), (0.07, 0.25),
          (0.97, 0.97), (0.0, 1.0))] == [0.5, 0.2, 0.0, 1.0])

    def counter(day, used, stored=None, serial=GOOD):  # counter reading in latest, received on the local day `day` at 11 p.m.
        for key, value in (("battery_used", used), ("battery_stored", stored)):
            if value is not None:
                con.execute("INSERT OR REPLACE INTO latest(serial, oid, key, unit, ts, value) VALUES(?,?,?,?,?,?)",
                            (serial, key, key, "Wh", f"{day}T21:00:00+00:00", value))
        rct_store.record_battery_energy(con, serial)
    counter("2026-05-31", 100000, 120000)
    counter("2026-06-03", 104000)
    counter("2026-06-07", 117600)  # Sun: week from 1 June = 17.6 kWh
    counter("2026-06-10", 120000)  # current week up to the last reading
    counter("2026-06-21", 125000)  # Sun
    counter("2026-06-22", 125600)  # Mon: day = 0.6 kWh
    counter("2026-06-28", 124000)  # Sun, counter decreased: no value
    counter("2026-07-12", 130000)  # previous reading 8 days before the Monday (gap): no value
    counter("2026-06-01", 5000, serial="OTHER0000001")
    weeks = {w[0]: w[6] for w in rct_store.soc_weeks(con, GOOD)}
    check("battery delivered: weeks from counter deltas", weeks.get("2026-06-01") == 17.6 and weeks.get("2026-06-08") == 2.4
          and weeks.get("2026-06-15") == 5.0 and weeks.get("2026-06-22") is None and "2026-07-06" not in weeks
          and "2026-05-25" not in weeks, weeks)
    check("battery delivered: charged stored too, empty on days without reception", con.execute(
        "SELECT stored, used FROM battery_energy_days WHERE serial=? AND day IN ('2026-05-31', '2026-06-03') ORDER BY day",
        (GOOD,)).fetchall() == [(120000, 100000), (None, 104000)])
    check("battery delivered: other inverter separate", rct_store.soc_weeks(con, "OTHER0000001")[0][6] is None)

    recompute = "RECOMPUTE001"  # 31 July incomplete, 1-4 August each 12 h discharging 500 W and 12 h charging 400 W; counters from 4 August
    for d, n in (("2026-07-31", 100), *((f"2026-08-0{i}", 288) for i in range(1, 5))):
        t0 = dt.datetime.fromisoformat(d)
        con.execute("BEGIN")
        con.executemany("INSERT INTO history VALUES(?,?,?,?,?)", [
            (recompute, "battery", (t0 + dt.timedelta(minutes=5 * i - 120)).strftime("%Y-%m-%dT%H:%M:%S+00:00"),
             (t0 + dt.timedelta(minutes=5 * i)).strftime("%Y-%m-%dT%H:%M:%S"), 500.0 if i < 144 else -400.0)
            for i in range(n)])
        con.execute("COMMIT")
    counter("2026-08-04", 50000, 60000, serial=recompute)
    rows = con.execute("SELECT day, round(stored), round(used) FROM battery_energy_days WHERE serial=? ORDER BY day",
                       (recompute,)).fetchall()
    check("battery delivered: readings before the first counter from the history, back to the incomplete day",
          rows == [("2026-07-31", 40800, 26000), ("2026-08-01", 45600, 32000), ("2026-08-02", 50400, 38000),
                   ("2026-08-03", 55200, 44000), ("2026-08-04", 60000, 50000)], rows)
    rct_store.record_battery_energy(con, recompute)
    check("battery delivered: recomputed week", {w[0]: w[6] for w in rct_store.soc_weeks(con, recompute)}
          == {"2026-08-03": 12.0} and len(con.execute("SELECT * FROM battery_energy_days WHERE serial=?", (recompute,)).fetchall()) == 5)
    con.close()


def buffer_tests():
    """Batched writing: live values readable at once, DB only on flush, timestamps of reception."""
    con = sqlite3.connect(":memory:", isolation_level=None)
    con.execute("CREATE TABLE sessions(id INTEGER PRIMARY KEY, serial TEXT)")
    ensure_schema(con)
    buf = rct_inverter.BUFFER
    col = Collector(con, 1, "test")
    col._set_serial(GOOD)
    pv = lambda v: [{"cmd": 0x05, "oid": 0xDB11855B, "data": struct.pack(">f", v), "crc_ok": True}]  # noqa: E731
    col.handle(pv(100.0))
    received = buf.live(GOOD)["pv_a_power"]["ts"]
    time.sleep(0.05)
    col.handle(pv(200.0))
    rows = lambda t: con.execute(f"SELECT COUNT(*) FROM {t} WHERE serial=?", (GOOD,)).fetchone()[0]  # noqa: E731
    check("live value in memory at once, DB still untouched",
          buf.live(GOOD)["pv_a_power"]["value"] == 200.0 and rows("latest") == 0 and rows("samples") == 0)
    broken = sqlite3.connect(":memory:", isolation_level=None)  # without tables -> sqlite3.Error (like a locked DB)
    check("flush on DB error: nothing lost", buf.flush(broken) == 0 and buf.latest and buf.samples)
    n = buf.flush(con)
    latest = con.execute("SELECT value FROM latest WHERE serial=? AND key='pv_a_power'", (GOOD,)).fetchone()
    sample = con.execute("SELECT ts, value FROM samples WHERE serial=? AND key='pv_a_power'", (GOOD,)).fetchall()
    check("flush writes the newest live value and a minute value with the time of reception",
          n >= 2 and latest == (200.0,) and sample == [(received, 100.0)], (n, latest, sample))
    broken_counter = [{"cmd": 0x05, "oid": 0x44D4C533, "data": struct.pack(">f", 3e12), "crc_ok": True}]
    with_log = []
    handler = logging.Handler()
    handler.emit = lambda rec: with_log.append(rec.getMessage())
    logging.getLogger("rct.inv").addHandler(handler)
    col.handle(broken_counter)
    col.handle(broken_counter)
    logging.getLogger("rct.inv").removeHandler(handler)
    check("broken total counter: neither live nor minute value, logged once",
          "grid_feed_total" not in buf.live(GOOD) and not buf.latest and not buf.samples
          and sum("implausible value for grid_feed_total" in m for m in with_log) == 1, with_log)
    check("buffer empty after flush", buf.flush(con) == 0 and not buf.latest and not buf.samples)


def series_pending_tests():
    """/api/series also reads minute values that are not in the DB yet (balance without FLUSH_INTERVAL delay)."""
    import rct_web
    path = os.path.join(WORK, "series_test.sqlite")
    con = sqlite3.connect(path, isolation_level=None)
    con.execute("CREATE TABLE sessions(id INTEGER PRIMARY KEY, serial TEXT)")
    ensure_schema(con)
    buf = rct_inverter.BUFFER
    buf.samples, buf.latest, buf.seen = [], {}, {}  # discard leftovers of earlier tests
    t0 = dt.datetime(2026, 12, 14, 10, 0, tzinfo=dt.timezone.utc)
    iso = lambda m: (t0 + dt.timedelta(minutes=m)).isoformat(timespec="milliseconds")  # noqa: E731
    ms = lambda m: round((t0 + dt.timedelta(minutes=m)).timestamp() * 1000)  # noqa: E731
    con.execute("INSERT INTO samples(serial, key, ts, value) VALUES(?,?,?,?)", (GOOD, "battery_power", iso(0), 1.0))
    buf.add(GOOD, [("sample", "battery_power", 1.0, iso(0)),   # already in the DB (commit happened between the readers)
                   ("sample", "battery_power", 2.0, iso(1)),   # only in memory
                   ("sample", "battery_power", 9.0, iso(30)),  # outside the time window
                   ("sample", "pv_a_power", 3.0, iso(1))])
    buf.add("TEST00000099", [("sample", "battery_power", 7.0, iso(1))])  # other inverter
    rct_web._db_path = path
    out = rct_web.series(GOOD, ["battery_power"], t0, t0 + dt.timedelta(minutes=10))
    check("series: minute values from memory added, without duplicates, only own inverter and time window",
          out == {"battery_power": [[ms(0), 1.0], [ms(1), 2.0]]}, out)
    buf.in_flight, buf.samples = buf.samples, []  # like in the middle of flush(): taken, not written yet
    out = rct_web.series(GOOD, ["battery_power"], t0, t0 + dt.timedelta(minutes=10))
    check("series: also values flush() is writing right now", out["battery_power"][-1] == [ms(1), 2.0], out)
    # days with history: minute value at the day boundaries (local time), 5-minute history, memory; another inverter does not count
    def utc(*a):
        return dt.datetime(*a, tzinfo=rct_web.LOCAL_TZ).astimezone(dt.timezone.utc)
    for serial, t in ((GOOD, utc(2026, 12, 2, 0, 0)), (GOOD, utc(2026, 12, 4, 23, 59, 59)), ("TEST00000099", utc(2026, 12, 6, 12))):
        con.execute("INSERT INTO samples(serial, key, ts, value) VALUES(?,?,?,?)",
                    (serial, "grid_power", t.isoformat(timespec="milliseconds"), 1.0))
    con.execute("INSERT INTO history(serial, key, ts_utc, value) VALUES(?,?,?,?)",
                (GOOD, "grid_load", utc(2026, 12, 8, 12).isoformat(timespec="seconds"), 1.0))
    buf.in_flight, buf.samples = [], []
    buf.add(GOOD, [("sample", "grid_power", 1.0, utc(2026, 12, 10, 0, 5).isoformat(timespec="milliseconds"))])
    out = rct_web.series_days(GOOD, dt.date(2026, 12, 1), dt.date(2026, 12, 11))
    check("series_days: days with minute values, 5-minute history or values in memory, only own inverter",
          out == ["2026-12-02", "2026-12-04", "2026-12-08", "2026-12-10"], out)
    buf.in_flight, buf.samples, buf.seen = [], [], {}
    con.close()


def samples_migration_tests():
    """Old samples table (with rowid and index) is converted once; deleting uses the primary key."""
    import rct_store
    path = os.path.join(WORK, "migration_test.sqlite")
    con = sqlite3.connect(path, isolation_level=None)
    con.execute("CREATE TABLE samples(serial TEXT, key TEXT, ts TEXT, value REAL)")
    con.execute("CREATE INDEX idx_samples_kv ON samples(serial, key, ts, value)")
    rows = [(GOOD, k, f"2026-01-{d:02d}T10:00:00.000+00:00", float(d)) for k in ("soc", "pv_a_power") for d in range(1, 11)]
    rows.append((GOOD, "soc", "2026-01-11T10:00:00.000+00:00", None))
    con.execute("CREATE TABLE history(serial TEXT, key TEXT, ts_utc TEXT, ts_local TEXT, value REAL, PRIMARY KEY(serial, key, ts_utc))")
    hist = [(GOOD, "soc", f"2026-02-0{d}T10:00:00+00:00", f"2026-02-0{d}T11:00:00", float(d)) for d in (3, 1, 2)]
    con.executemany("INSERT INTO history VALUES(?,?,?,?,?)", hist)
    con.executemany("INSERT INTO samples VALUES(?,?,?,?)", reversed(rows))
    ensure_schema(con)
    ensure_schema(con)  # second start: nothing left to do
    sql = con.execute("SELECT sql FROM sqlite_master WHERE name='samples'").fetchone()[0]
    rest = con.execute("SELECT name FROM sqlite_master WHERE name IN ('samples_new', 'idx_samples_kv')").fetchall()
    check("samples converted to WITHOUT ROWID, old index gone", "WITHOUT ROWID" in sql and not rest, (sql, rest))
    sql = con.execute("SELECT sql FROM sqlite_master WHERE name='history'").fetchone()[0]
    got = con.execute("SELECT serial, key, ts_utc, ts_local, value FROM history").fetchall()
    check("5-minute history converted, all values unchanged", "WITHOUT ROWID" in sql and got == sorted(hist), (sql, got))
    con.execute("DELETE FROM history")
    got = con.execute("SELECT serial, key, ts, value FROM samples ORDER BY serial, key, ts").fetchall()
    check("conversion: all minute values unchanged", got == sorted(rows, key=lambda r: r[:3]), len(got))
    batch, rct_store.DELETE_BATCH = rct_store.DELETE_BATCH, 3  # several batches
    try:
        n = rct_store._delete_older(con, "samples", "ts", "2026-01-05T00:00:00+00:00")
    finally:
        rct_store.DELETE_BATCH = batch
    left = con.execute("SELECT COUNT(*), MIN(ts) FROM samples").fetchone()
    check("old minute values deleted in batches", n == 8 and left == (13, "2026-01-05T10:00:00.000+00:00"), (n, left))
    # all tables with their own key: both inverters and all measurements covered, boundary kept exactly
    old, edge = "2026-01-04T23:59:59+00:00", "2026-01-05T00:00:00+00:00"
    for s in (GOOD, "TEST00000099"):
        for t in (old, edge):
            con.executemany("INSERT INTO history VALUES(?,?,?,?,1)", [(s, k, t, t[:19]) for k in ("soc", "pv_a")])
            con.execute("INSERT INTO link_stats(serial, ts) VALUES(?,?)", (s, t))
    n = [rct_store._delete_older(con, t, c, edge) for t, c in (("history", "ts_utc"), ("link_stats", "ts"))]
    left = [con.execute(f"SELECT COUNT(*), MIN({c}) FROM {t}").fetchone() for t, c in (("history", "ts_utc"), ("link_stats", "ts"))]
    check("deleting per inverter and measurement: history and connection statistics", n == [4, 2] and left == [(4, edge), (2, edge)], (n, left))
    check("oldest minute value per inverter", rct_store._first_sample(con, GOOD) == "2026-01-05T10:00:00.000+00:00"
          and rct_store._first_sample(con, "TEST00000099") is None)
    plans = []
    con.set_trace_callback(plans.append)
    rct_store._delete_older(con, "samples", "ts", edge)
    con.set_trace_callback(None)
    check("nothing due: only read, no write lock", plans and not [q for q in plans if q.startswith("DELETE")], plans)
    detail = [r[3] for q in plans for r in con.execute("EXPLAIN QUERY PLAN " + q)]
    check("cleanup looks up the key directly (no full table scan)",
          not [d for d in detail if d.startswith("SCAN samples") or "(serial,key)" in d], detail)
    con.close()


def export_tests():
    """Download: values, precedence, notes and format of the three CSV files (own DB in memory)."""
    import calendar
    import rct_inverter
    import rct_store
    con = sqlite3.connect(":memory:")
    con.executescript(rct_inverter.SCHEMA)
    rct_store.ensure_schema(con)

    def tables():
        z = zipfile.ZipFile(io.BytesIO(rct_store.export_zip(con, GOOD, dt.date(2026, 1, 3))))
        raw = {n[:-4]: z.read(n).decode("utf-8") for n in z.namelist()}
        return raw, {n: {r.split(",")[0]: r.split(",")[1:] for r in t.splitlines()[1:]} for n, t in raw.items()}
    raw, t = tables()
    check("export without data: file names, only headers", sorted(raw) == ["Days", "Months", "Years"]
          and all(not v for v in t.values()) and raw["Days"].startswith("\ufeffDay,PV total"), raw)

    def arch(serial, period, end, *wh):
        for key, v in zip(("pv_a", "pv_b", "load", "grid_feed", "grid_load"), wh):
            ts = calendar.timegm(time.strptime(end + " 23:59:59", "%Y-%m-%d %H:%M:%S"))
            con.execute("INSERT INTO archive VALUES(?,?,?,?,?,?)", (serial, period, key, ts, end, v))
    arch(GOOD, "day", "2025-12-30", 5000, 1000, 8000, -2000, 4000)
    arch(GOOD, "day", "2026-01-01", 1000, 1000, 4000, -500, 3000)
    arch(GOOD, "month", "2025-12-01", 9000, 1000, 8000, -2000, 4000)  # monthly counter higher than the sum of the days
    arch("OTHER0000001", "day", "2026-01-01", 99000, 99000, 99000, 99000, 99000)
    con.execute("INSERT INTO fetch_state VALUES(?, 'archive', '2026-01-02T10:00:00+00:00')", (GOOD,))
    for day, value in (("2026-01-01", 7.0), ("2026-01-02", 2.0), ("2026-01-03", 1.0)):
        for key in rct_store.EXPORT_KEYS:
            con.execute("INSERT INTO energy VALUES(?,?,?,?,?,1,0)", (GOOD, "day", day, key, value))
    raw, t = tables()
    check("export day: archive value, absolute value, shares, decimal point", t["Days"]["2025-12-30"]
          == ["6.000", "5.000", "1.000", "8.000", "2.000", "4.000", "4.000", "50.0", "66.7", ""], t["Days"])
    check("export day: gap, archive precedence, own values, current day",
          list(t["Days"]) == ["2025-12-30", "2025-12-31", "2026-01-01", "2026-01-02", "2026-01-03"]
          and t["Days"]["2025-12-31"] == [""] * 9 + ["no data"] and t["Days"]["2026-01-01"][0] == "2.000"
          and t["Days"]["2026-01-02"][0] == "4.000" and t["Days"]["2026-01-03"][-1] == "current day", t["Days"])
    check("export month: archive or sum of the days including the current day", t["Months"]["2025-12"][0] == "10.000"
          and t["Months"]["2025-12"][-1] == "1 day incomplete or without data"
          and t["Months"]["2026-01"][0] == "8.000" and t["Months"]["2026-01"][-1] == "current month", t["Months"])
    check("export year: sum of the months", t["Years"]["2025"][0] == "10.000" and t["Years"]["2026"][0] == "8.000"
          and t["Years"]["2026"][-1] == "current year", t["Years"])
    con.close()


async def main():
    parser_tests()
    decode_tests()
    link_tests()
    buffer_tests()
    series_pending_tests()
    samples_migration_tests()
    export_tests()
    archive_write_tests()
    unexpected_reply_tests()
    pending_reply_tests()
    reload_tests()
    retention_tests()
    battery_tests()
    soc_usage_tests()
    compact_lock_tests()
    robustness_tests()
    access_cli_tests()
    await slow_reader_test()
    await driver_tests()
    await gap_tests()
    for _ in range(50):
        try:
            if http("/health")[0] == 200:
                break
        except Exception:
            pass
        await asyncio.sleep(0.2)
    st, body, _, headers = http("/health")
    check("health 200", st == 200, body)
    check("data not on the browser's disk (no-store), page revalidated (no-cache)",
          http("/api/me")[3]["Cache-Control"] == "no-store" and http("/")[3]["Cache-Control"] == "no-cache")

    # --- 8899: inverter
    sent, closed = await fake_inverter(GOOD, 14, lock_db_at=3)
    check("approved inverter stays connected despite a DB lock", not closed, f"({sent} packets)")
    con = sqlite3.connect(DB)
    check("inverter in inverters", con.execute(f"SELECT COUNT(*) FROM inverters WHERE serial='{GOOD}'").fetchone()[0] == 1)
    v = con.execute(f"SELECT value FROM latest WHERE serial='{GOOD}' AND key='pv_a_power'").fetchone()
    check("value stored", v and v[0] == 1234.0, v)
    sent, closed = await fake_inverter(EVIL, 6)
    check("unknown inverter is disconnected", closed)
    check("unknown inverter not stored",
          con.execute(f"SELECT COUNT(*) FROM inverters WHERE serial='{EVIL}'").fetchone()[0] == 0)
    for _ in range(30):  # the end of the session writes the statistics (Windows sometimes notices only at the next connection)
        link = con.execute(f"SELECT sent, answered, lost, pushes, detail FROM link_stats WHERE serial='{GOOD}'").fetchone()
        if link:
            break
        time.sleep(0.1)
    check("connection statistics stored (requests, responses, lost, pushes)",
          link and link[0] > 0 and link[1] >= 1 and link[2] >= 1 and link[3] >= 1 and '"info"' in link[4], link)
    socket.create_connection(("127.0.0.1", 18899)).close()  # closes at once -> security.log
    time.sleep(0.5)
    idle = [socket.create_connection(("127.0.0.1", 18899)) for _ in range(3)]
    extra = socket.create_connection(("127.0.0.1", 18899))
    check("4th connection above MAX_CONNECTIONS=3 closed at once", closed_within(extra, 1.5))
    check("silent connection closed after SERIAL_TIMEOUT=3 s", closed_within(idle[0], 6))
    for s in idle + [extra]:
        s.close()
    time.sleep(0.3)
    n = con.execute(f"SELECT COUNT(*) FROM sessions WHERE serial IS NULL OR serial='{EVIL}'").fetchone()[0]
    check("connections without an approved serial number: no row in sessions", n == 0, n)

    # for the security log, before the other failed attempts (throttling counts per IP, not per X-Forwarded-For)
    req = urllib.request.Request("http://127.0.0.1:18087/api/login", data=b'{"serial":"XFF0001","pin":"000000"}',
                                 headers={"Content-Type": "application/json", "X-Forwarded-For": "A" * 100 + ", 203.0.113.9"})
    try:
        urllib.request.urlopen(req, timeout=10)
    except urllib.error.HTTPError:
        pass

    # --- 8087: login with PIN
    st, text, cookie = login(GOOD, PIN)
    check("login with correct PIN: 200", st == 200 and cookie, text)
    in_db = con.execute("SELECT COUNT(*) FROM settings WHERE key='cookie_secret'").fetchone()[0]
    check("cookie key as a file, not in the DB (backups)",
          os.path.getsize(os.path.join(WORK, "cookie_secret")) >= 64 and in_db == 0, in_db)
    st, body, _, headers = http("/api/latest", cookie=cookie)
    check("latest returns pv_a_power", st == 200 and "pv_a_power" in body)
    for url in ("/api/series?keys=soc&from=9999-12-31", "/api/energy/daily?to=0001-01-02", "/api/series/days?to=0001-01-02"):
        check(f"date out of range -> 400: {url}", http(url, cookie=cookie)[0] == 400)
    st1, t1, _ = login(GOOD, "000000")
    st2, t2, _ = login(EVIL, "000000")
    st3, t3, _ = login(GOOD)
    check("wrong PIN: 403", st1 == 403, t1)
    check("unknown serial number: same message as wrong PIN", st2 == 403 and t1 == t2)
    check("without PIN: 403", st3 == 403)
    check("inverter without PIN in the list: no login", login("TEST00000004", "123456")[0] == 403)
    st, text, _ = login(NEVER, PIN_NEVER)
    check("correct PIN, inverter never connected: own message", st == 403 and "has not connected yet" in text, text)
    for _ in range(5):
        login(NEVER, "999999")
    st, text, _ = login(NEVER, PIN_NEVER)
    check("locked after 5 failed attempts, also with the correct PIN", st == 429, text)
    # concurrent failed attempts (4 each = WEB_MAX_CONNECTIONS): must not overtake the lockout
    loop = asyncio.get_running_loop()
    codes = []
    for _ in range(2):
        codes += await asyncio.gather(*(loop.run_in_executor(None, lambda: login("TEST00000009", "999999")[0])
                                        for _ in range(4)))
    check("parallel failed attempts: at most 5 checked, the rest locked", codes.count(403) <= 5 and 429 in codes, codes)
    st, body, *_ = http("/api/series/days", cookie=cookie)
    check("/api/series/days returns a list", st == 200 and isinstance(json.loads(body), list), body)
    check("/api/export only when logged in", http("/api/export")[0] == 401)
    req = urllib.request.Request("http://127.0.0.1:18087/api/export", headers={"Cookie": cookie})
    with urllib.request.urlopen(req, timeout=10) as r:
        names = zipfile.ZipFile(io.BytesIO(r.read())).namelist()
        check("/api/export returns a ZIP with three CSV files", r.headers["Content-Type"] == "application/zip"
              and names == ["Years.csv", "Months.csv", "Days.csv"], names)
    check("/api/series/days only when logged in", http("/api/series/days")[0] == 401)
    for p in ("/api/history", "/api/samples", "/api/inverters", "/report", "/api/overview"):
        check(f"{p} removed (404)", http(p, cookie=cookie)[0] == 404)
    st, _, _, headers = http("/")
    check("security headers set", "frame-ancestors 'none'" in (headers.get("Content-Security-Policy") or "")
          and headers.get("X-Content-Type-Options") == "nosniff")
    time.sleep(0.05)
    write_allowed("864200")  # new PIN
    check("new PIN invalidates the old login", http("/api/latest", cookie=cookie)[0] == 401)
    st, _, cookie = login(GOOD, "864200")
    check("login with the new PIN: 200", st == 200)
    # --- changing the PIN (POST /api/pin)
    other = login(GOOD, "864200")[2]

    def change_pin(old, new, ck):
        return http("/api/pin", json.dumps({"old": old, "new": new}).encode(), cookie=ck)
    check("changing the PIN without login: 401", change_pin("864200", "111111", None)[0] == 401)
    check("changing the PIN with a wrong current PIN: 403", change_pin("000000", "111111", cookie)[0] == 403)
    check("new PIN too short: 400", change_pin("864200", "12345", cookie)[0] == 400)
    st, text, ck, _ = change_pin("864200", "Neue-PIN-7", cookie)
    check("changing the PIN: 200 with a new cookie", st == 200 and ck, text)
    cookie = ck.split(";")[0] if ck else None
    check("own session stays logged in after the PIN change", http("/api/latest", cookie=cookie)[0] == 200)
    check("other login invalid after the PIN change", http("/api/latest", cookie=other)[0] == 401)
    check("previous PIN no longer valid", login(GOOD, "864200")[0] == 403)
    check("login with the self-chosen PIN: 200", login(GOOD, "Neue-PIN-7")[0] == 200)
    # --- logout invalidates exactly this cookie on the server too
    gone, stays = login(GOOD, "Neue-PIN-7")[2], login(GOOD, "Neue-PIN-7")[2]
    check("two logins in the same second: different cookies", gone and stays and gone != stays)
    check("logout via GET rejected, login stays",
          http("/api/logout", cookie=gone)[0] == 404 and http("/api/latest", cookie=gone)[0] == 200)
    http("/api/logout", b"{}", cookie=gone)
    check("logged-out cookie no longer valid (401)", http("/api/latest", cookie=gone)[0] == 401)
    check("other login stays valid after logout", http("/api/latest", cookie=stays)[0] == 200)
    check("logout in table logouts", con.execute("SELECT COUNT(*) FROM logouts").fetchone()[0] >= 1)
    serial_, issued_, nonce_, sig_ = stays.split("=", 1)[1].split(".")
    check("cookie with a changed issue time invalid",
          http("/api/latest", cookie=f"rct_session={serial_}.{int(issued_) - 1}.{nonce_}.{sig_}")[0] == 401)
    check("cookie in the old format (without issue time) invalid",
          http("/api/latest", cookie=f"rct_session={serial_}.{sig_}")[0] == 401)
    check("self-chosen PIN in table pins, only as a hash",
          (con.execute(f"SELECT pin_hash FROM pins WHERE serial='{GOOD}'").fetchone() or [""])[0]
          .startswith("pbkdf2_sha256$"))
    own_file = os.path.join(os.path.dirname(DB), "own_pins.txt")
    own = open(own_file, encoding="utf-8").read() if os.path.exists(own_file) else ""
    check("own_pins.txt names the inverter with the hash of the list PIN, without the new PIN",
          f"{GOOD} {hash_pin(GOOD, '864200')} " in own and hash_pin(GOOD, "Neue-PIN-7") not in own, own)
    time.sleep(0.05)
    write_allowed("975310")  # the operator sets a new PIN in the approval list = reset
    check("new PIN in the approval list replaces the self-chosen one",
          login(GOOD, "975310")[0] == 200 and login(GOOD, "Neue-PIN-7")[0] == 403)
    check("outdated self-chosen PIN removed from table and own_pins.txt",
          con.execute(f"SELECT COUNT(*) FROM pins WHERE serial='{GOOD}'").fetchone()[0] == 0
          and GOOD not in open(own_file, encoding="utf-8").read())
    s = socket.create_connection(("127.0.0.1", 18087))
    s.sendall(b"POST /api/login HTTP/1.1\r\nContent-Length: -5\r\n\r\n")
    check("negative Content-Length -> response", s.recv(100).startswith(b"HTTP/1.1"))
    s.close()

    def no_answer(sock):
        sock.settimeout(3)
        try:
            return sock.recv(100) == b""
        except ConnectionError:
            return True
        except socket.timeout:
            return False

    # --- 8087: limits against slow/oversized requests and response time independent of the serial number
    s = socket.create_connection(("127.0.0.1", 18087))
    s.sendall(b"GET /health HTTP/1.1\r\n" + b"X-A: b\r\n" * 60 + b"\r\n")
    check("too many headers -> closed without response", no_answer(s))
    s.close()
    s = socket.create_connection(("127.0.0.1", 18087))
    s.sendall(b"GET /" + b"a" * 20000 + b" HTTP/1.1\r\n\r\n")
    check("overlong line -> closed without response", no_answer(s))
    s.close()
    slow = [socket.create_connection(("127.0.0.1", 18087)) for _ in range(4)]
    for c in slow:
        c.sendall(b"GET /health HTTP/1.1\r\n")  # request never finished
    time.sleep(0.3)
    extra = socket.create_connection(("127.0.0.1", 18087))
    check("5th connection above WEB_MAX_CONNECTIONS=4 closed at once", closed_within(extra, 1.0))
    check("unfinished request closed after WEB_REQUEST_TIMEOUT=2 s", closed_within(slow[0], 4))
    for c in slow + [extra]:
        c.close()
    time.sleep(0.2)
    check("reachable again afterwards", http("/health")[0] == 200)

    def fail_time(serial):
        t = time.perf_counter()
        login(serial, "000000")
        return time.perf_counter() - t
    known = min(fail_time(GOOD) for _ in range(2))
    unknown = min(fail_time("UNKNOWN000001") for _ in range(2))
    check("wrong PIN: same response time for known and unknown serial numbers",
          abs(known - unknown) < 0.03, f"known {known:.3f} s, unknown {unknown:.3f} s")

    # --- security log data/security.log
    http("/api/me", cookie="rct_session=TEST00000001.forged")
    http("/api/me" + "x" * 5000, cookie="rct_session=TEST00000001.forged")
    with open(os.path.join(WORK, "security.log"), encoding="utf-8") as f:
        seclog = f.read()
    for text in ("Inverter rejected (8899) from 127.0.0.1: serial number 'EVIL00000002'",
                 "No serial number (8899) from 127.0.0.1",
                 "Closed without serial number (8899) from 127.0.0.1: connection #",
                 "Connection rejected (8899) from 127.0.0.1",
                 f"Login from 127.0.0.1: serial {GOOD}",
                 f"Login failed from 127.0.0.1: serial {GOOD}",
                 "Login locked from 127.0.0.1",
                 f"PIN change failed from 127.0.0.1: serial {GOOD}",
                 f"PIN changed from 127.0.0.1: serial {GOOD}",
                 f"Logout from 127.0.0.1: serial {GOOD}",
                 "Connection rejected (8087) from 127.0.0.1",
                 "Request discarded (8087) from 127.0.0.1",
                 "Login failed from 127.0.0.1 (XFF 203.0.113.9): serial XFF0001",
                 "Invalid cookie from 127.0.0.1: /api/me"):
        check(f"security.log: {text}", text in seclog)
    check("security.log: long URL shortened", "/api/me" + "x" * 93 in seclog and "x" * 94 not in seclog)
    check("security.log contains no PIN", not any(p in seclog for p in (PIN, PIN_NEVER, "864200", "Neue-PIN-7")))
    # only here: creates many "Invalid cookie" entries the log would otherwise summarise
    account_tests("975310")

    # throttling: per kind and IP at most LIMIT entries per window, the rest as one summary line
    import logging
    import rct_security
    lines = []
    handler = logging.Handler()
    handler.emit = lambda r: lines.append(r.getMessage())
    rct_security.log.addHandler(handler)
    for i in range(rct_security.LIMIT + 25):
        rct_security.event("XFF", f"192.0.2.9 (XFF {i})", "x\x1b[2J%s", "\r\nforged")
    check("throttling: changing X-Forwarded-For does not bypass it", len(lines) == rct_security.LIMIT, len(lines))
    check("security log: control characters in values replaced", "??forged" in lines[0], lines[0])
    with rct_security._lock:
        rct_security._seen.clear()
    lines.clear()
    for _ in range(rct_security.LIMIT + 25):
        rct_security.event("Test", "192.0.2.1", "x")
    rct_security.event("Test", "192.0.2.2", "other IP")
    rct_security.flush(force=True)
    rct_security.log.removeHandler(handler)
    check("throttling: LIMIT entries, the rest as one summary line",
          sum("192.0.2.1: x" in m for m in lines) == rct_security.LIMIT
          and any("192.0.2.1: 25 more" in m for m in lines)
          and any("192.0.2.2: other IP" in m for m in lines), lines[-3:])

    # --- application log data/rct.log: start and sessions yes, security events no
    with open(os.path.join(WORK, "rct.log"), encoding="utf-8") as f:
        applog = f.read()
    check("rct.log: start", "Listening on" in applog)
    check("rct.log: session", f"Session 1: inverter {GOOD} (127.0.0.1" in applog)
    check("rct.log without connections without serial number", "connection #" not in applog)
    check("rct.log without security log", "Login failed" not in applog)
    import rct_logfile
    f_ = rct_logfile._Filter()
    rec = lambda name, **kw: logging.LogRecord(name, logging.INFO, "", 0, "x", None, None) if not kw else \
        logging.makeLogRecord(dict(name=name, levelno=logging.INFO, msg="x", **kw))  # noqa: E731
    check("filter: security log in rct.log only without its own file, normal line always",
          f_.filter(rec("rct.inv")) and not f_.filter(rec("rct.security"))
          and rct_logfile._Filter(security_separate=False).filter(rec("rct.security")))

    # throttling in the application log: per message type at most LIMIT entries per window, the rest as one summary line
    flood = os.path.join(WORK, "flood.log")
    h = rct_logfile._Handler(flood, maxBytes=10**6, backupCount=1, encoding="utf-8")
    h.setFormatter(logging.Formatter("%(levelname)s %(message)s"))
    tlog = logging.getLogger("rct.floodtest")
    tlog.propagate = False
    tlog.addHandler(h)
    for i in range(rct_logfile.LIMIT + 40):
        tlog.warning("Error no. %d", i)
    tlog.warning("other message")
    h.summarize(force=True)
    tlog.removeHandler(h)
    h.close()
    with open(flood, encoding="utf-8") as f:
        flines = f.read().splitlines()
    check("rct.log throttling: LIMIT entries, the rest as one summary line",
          sum(ln.startswith("WARNING Error no.") for ln in flines) == rct_logfile.LIMIT
          and any('40 more entries of type "Error no. %d"' in ln for ln in flines)
          and "WARNING other message" in flines, flines[-3:])

    # --- daily backup (rct_backup): consistent copy, BACKUP_KEEP copies, restorable
    import rct_backup
    # Own folder: the test server itself backs up to WORK/backup after 120 s (with today's date); if that ended up here,
    # its backup would be the most recent one and both checks below would fail
    bdir = os.path.join(WORK, "backup-test")
    first_day = dt.date(2026, 1, 1)
    check("backup due from BACKUP_HOUR, not before",
          rct_backup.due(bdir, dt.datetime(2026, 1, 1, rct_backup.BACKUP_HOUR))
          and not rct_backup.due(bdir, dt.datetime(2026, 1, 1, max(0, rct_backup.BACKUP_HOUR - 1)))
          or rct_backup.BACKUP_HOUR == 0)
    os.makedirs(bdir, exist_ok=True)
    open(os.path.join(bdir, "rct-2025-12-31.sqlite.tmp"), "w").close()  # aborted on the previous day
    for i in range(rct_backup.BACKUP_KEEP + 2):
        rct_backup.run(DB, bdir, first_day + dt.timedelta(days=i))
    kept = [d for d, _ in rct_backup.existing(bdir)]
    check("backup: only the most recent BACKUP_KEEP copies, no .tmp leftovers",
          len(kept) == rct_backup.BACKUP_KEEP and kept[-1] == (first_day + dt.timedelta(days=rct_backup.BACKUP_KEEP + 1)).isoformat()
          and not [n for n in os.listdir(bdir) if n.endswith(".tmp")], os.listdir(bdir))
    check("backup no longer due today if it exists",
          not rct_backup.due(bdir, dt.datetime.combine(first_day + dt.timedelta(days=rct_backup.BACKUP_KEEP + 1), dt.time(23))))
    restored = sqlite3.connect(os.path.join(bdir, rct_backup.existing(bdir)[-1][1]))
    tables = ("inverters", "latest", "samples", "history", "archive", "energy", "sessions", "settings", "pins")
    live = {t: con.execute(f"SELECT COUNT(*) FROM {t}").fetchone()[0] for t in tables}
    back = {t: restored.execute(f"SELECT COUNT(*) FROM {t}").fetchone()[0] for t in tables}
    restored.close()
    check("backup contains all tables with all rows (restorable)", live == back and live["latest"] > 0,
          (live, back))

    # --- cleanup: finished sessions older than DETAIL_DAYS gone, running ones stay
    import rct_store
    con.execute("INSERT INTO sessions(started, ended, peer) VALUES('2000-01-01T00:00:00', '2000-01-01T01:00:00', 'old')")
    con.execute("INSERT INTO sessions(started, ended, peer) VALUES('2000-01-01T00:00:00', NULL, 'running')")
    con.commit()
    rct_store.compact(DB)
    peers = {r[0] for r in con.execute("SELECT peer FROM sessions")}
    check("old finished session deleted", "old" not in peers)
    check("running session stays", "running" in peers)

    # --- archive precedence: complete archive days replace compacted daily values
    import calendar
    end_of = lambda d: calendar.timegm(time.strptime(d + " 23:59:59", "%Y-%m-%d %H:%M:%S"))  # noqa: E731
    for d, a, b in (("2026-01-10", 5000, 1000), ("2026-01-11", 7000, 1000)):
        for key, wh in (("pv_a", a), ("pv_b", b)):
            con.execute("INSERT INTO archive VALUES(?,?,?,?,?,?)", (GOOD, "day", key, end_of(d), d + " 23:59:59", wh))
    con.execute("INSERT INTO energy VALUES(?,?,?,?,?,1,1)", (GOOD, "day", "2026-01-10", "pv_a_total", 1.0))
    con.execute("INSERT INTO energy VALUES(?,?,?,?,?,1,0)", (GOOD, "day", "2026-01-11", "pv_a_total", 2.0))
    con.commit()
    rct_store.compact(DB)
    e = {(s_, k): (v, p) for s_, k, v, p in con.execute(
        f"SELECT start, key, value, partial FROM energy WHERE serial='{GOOD}' AND period IN ('day', 'month')")}
    check("archive precedence: complete day from the archive, no longer partial",
          e.get(("2026-01-10", "pv_a_total")) == (5.0, 0) and e.get(("2026-01-10", "pv_total")) == (6.0, 0), e)
    check("archive precedence: most recent archive day (possibly incomplete) stays", e.get(("2026-01-11", "pv_a_total")) == (2.0, 0))
    check("archive precedence: month summed again", e.get(("2026-01-01", "pv_a_total"), (None,))[0] == 7.0, e)
    con.execute("INSERT OR REPLACE INTO fetch_state VALUES(?, 'archive', '2026-01-12T10:00:00+00:00')", (GOOD,))
    con.commit()
    rct_store.compact(DB)
    v = con.execute(f"SELECT value FROM energy WHERE serial='{GOOD}' AND period='day' AND start='2026-01-11' "
                    "AND key='pv_a_total'").fetchone()
    check("archive precedence: most recent day applies if the archive was read afterwards (fetch_state)", v == (7.0,), v)


try:
    asyncio.run(main())
finally:
    proc.terminate()
    proc.wait(timeout=10)
    server_log.close()
    with open(SERVER_LOG, encoding="utf-8") as f:
        out = f.read()
    print("--- Log (excerpt)")
    print("\n".join(line for line in out.splitlines()
                    if any(k in line for k in ("WARNING", "ERROR", "approv", "Traceback"))))
print("RESULT:", "all OK" if ok else "FAILED", f"(test DB: {WORK})")
sys.exit(0 if ok else 1)
