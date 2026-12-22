#!/usr/bin/env python3
"""
RCT Logger
==========

The RCT inverter opens a TCP connection to the portal host set in the app (port 8899)
and speaks the "RCT Power Serial Communication Protocol" there. This service listens on
port 8899 itself:

  * MODE=server : (default, standalone) takes over the role of the portal and polls
                  the inverter in the portal's cycle (app/subscription.json).
  * MODE=proxy  : development only: forwards to UPSTREAM_HOST and evaluates the
                  inverter's responses. If the upstream is not reachable or not set,
                  it falls back to MODE=server automatically.

All data is assigned by the inverter's serial number (several inverters possible, only those in
data/allowed_serials.txt), see rct_inverter.py. Persistence: SQLite. Python standard library only.

Two event loops: this main loop talks to the inverters (receive, poll, store, reload watcher); the
dashboard runs in its own thread with its own loop (rct_web.run_in_thread), so that web requests
never hold up reception and vice versa.
"""
import asyncio
import binascii
import datetime as dt
import logging
import os
import signal
import sqlite3
import struct
import sys
import time

import rct_backup
import rct_inverter
import rct_logfile
import rct_reload
import rct_security as sec
import rct_store
import rct_web

LISTEN_HOST = os.getenv("LISTEN_HOST", "0.0.0.0")
LISTEN_PORT = int(os.getenv("LISTEN_PORT", "8899"))
UPSTREAM_HOST = os.getenv("UPSTREAM_HOST", "")          # only for MODE=proxy (development)
UPSTREAM_PORT = int(os.getenv("UPSTREAM_PORT", "8899"))
MODE = os.getenv("MODE", "server").lower()
INV_TIMEOUT = float(os.getenv("INV_TIMEOUT", "300"))     # s without data from the inverter -> close connection
MAX_CONNECTIONS = int(os.getenv("MAX_CONNECTIONS", "20"))  # concurrent connections on 8899, reject above
SERIAL_TIMEOUT = float(os.getenv("SERIAL_TIMEOUT", "20"))  # s until the serial number, otherwise close connection
                                                           # (an inverter sends it after < 1 s, heartbeat every 5.5 s)
PROFILE_PATH = os.getenv("PROFILE_PATH", os.path.join(os.path.dirname(os.path.abspath(__file__)),
                                                      "subscription.json"))
DB_PATH = os.getenv("DB_PATH", "/data/rct.sqlite")
LOG_LEVEL = os.getenv("LOG_LEVEL", "INFO")
WEB_PORT = int(os.getenv("WEB_PORT", "8087"))
AUTO_RELOAD = os.getenv("AUTO_RELOAD", "1") != "0"

log = logging.getLogger("rct")

# --------------------------------------------------------------------------
# Protocol
# --------------------------------------------------------------------------
START = 0x2B   # '+'
ESCAPE = 0x2D  # '-'

COMMANDS = {
    0x01: "READ", 0x02: "WRITE", 0x03: "LONG_WRITE", 0x04: "RESERVED1",
    0x05: "RESPONSE", 0x06: "LONG_RESPONSE", 0x07: "RESERVED2",
    0x08: "READ_PERIODICALLY",
    0x41: "PLANT_READ", 0x42: "PLANT_WRITE", 0x43: "PLANT_LONG_WRITE",
    0x45: "PLANT_RESPONSE", 0x46: "PLANT_LONG_RESPONSE",
    0x3C: "EXTENSION",
}
LONG_CMDS = {0x03, 0x06, 0x43, 0x46}
PLANT_CMDS = {0x41, 0x42, 0x43, 0x45, 0x46}


def crc16(data: bytes) -> int:
    """CRC-CCITT (0x1021, init 0xFFFF), padded with 0x00 for odd lengths."""
    return binascii.crc_hqx(data + b"\x00" if len(data) % 2 else data, 0xFFFF)


def build_frame(cmd: int, oid: int, data: bytes = b"", address: int | None = None) -> bytes:
    """Builds a frame (own requests in server mode; PLANT commands only in the parser test)."""
    payload = b""
    if cmd in PLANT_CMDS:
        payload += struct.pack(">I", address or 0)
    payload += struct.pack(">I", oid) + data
    length = struct.pack(">H", len(payload)) if cmd in LONG_CMDS else struct.pack(">B", len(payload))
    body = bytes([cmd]) + length + payload
    body += struct.pack(">H", crc16(body))
    out = bytearray([START])
    for b in body:
        if b in (START, ESCAPE):
            out.append(ESCAPE)
        out.append(b)
    return bytes(out)


_RETRY = object()  # resync needed: feed() tries again (instead of recursion)


class FrameParser:
    """Incremental parser for a byte stream (one direction).

    An incomplete frame is continued between two feed() calls instead of being read again: otherwise a large
    frame arriving in many small packets costs quadratic computing time (exploitable on port 8899 without
    authentication). Frames above MAX_FRAME count as garbage."""

    MAX_FRAME = 16384   # bytes (unescaped); real responses (history/archive, up to 288 entries) have < 3 KB

    def __init__(self):
        self.buf = bytearray()
        self._partial = None  # (i, out, need) of the incomplete frame at the start of the buffer

    def feed(self, data: bytes):
        self.buf += data
        frames = []
        while True:
            res = self._try_parse()
            if res is None:
                break
            if res is not _RETRY:
                frames.append(res)
        # limit the buffer in case only garbage arrives
        if len(self.buf) > 2 * self.MAX_FRAME + 16:
            self.buf = self.buf[-(2 * self.MAX_FRAME):]
            self._partial = None
        return frames

    def _drop(self, n):
        del self.buf[:n]
        self._partial = None

    def _try_parse(self):
        start = self.buf.find(bytes([START]))
        if start < 0:
            self.buf.clear()
            self._partial = None
            return None
        if start > 0:
            self._drop(start)

        # unescape until enough bytes are there (continued if already started)
        raw = self.buf
        i, out, need = self._partial or (1, bytearray(), None)
        while i < len(raw):
            b = raw[i]
            if b == ESCAPE:
                if i + 1 >= len(raw):
                    break  # more data needed
                b = raw[i + 1]
                i += 2
            elif b == START:
                # a new frame starts before this one is complete -> discard
                self._drop(i)
                return {"error": "truncated"} if need else _RETRY
            else:
                i += 1
            out.append(b)

            if need is None:
                cmd = out[0]
                if cmd not in COMMANDS:
                    self._drop(1)
                    return _RETRY
                hdr = 3 if cmd in LONG_CMDS else 2
                if len(out) >= hdr:
                    need = hdr + int.from_bytes(out[1:hdr], "big") + 2
                    if need > self.MAX_FRAME:
                        self._drop(1)
                        return _RETRY
            if need is not None and len(out) >= need:
                self._drop(i)
                return self._decode(bytes(out[:need]))
        self._partial = (i, out, need)
        return None

    @staticmethod
    def _decode(body: bytes):
        cmd = body[0]
        hdr = 3 if cmd in LONG_CMDS else 2
        payload = body[hdr:-2]
        crc_ok = crc16(body[:-2]) == int.from_bytes(body[-2:], "big")
        address = None
        if cmd in PLANT_CMDS and len(payload) >= 4:
            address = int.from_bytes(payload[:4], "big")
            payload = payload[4:]
        oid = int.from_bytes(payload[:4], "big") if len(payload) >= 4 else None
        return {"cmd": cmd, "address": address, "oid": oid, "data": payload[4:], "crc_ok": crc_ok}


# --------------------------------------------------------------------------
# Database
# --------------------------------------------------------------------------
SCHEMA = """
CREATE TABLE IF NOT EXISTS sessions(
  id INTEGER PRIMARY KEY, started TEXT, ended TEXT, peer TEXT, mode TEXT, upstream TEXT, serial TEXT);
"""


class DB:
    def __init__(self, path):
        os.makedirs(os.path.dirname(path) or ".", exist_ok=True)
        self.con = sqlite3.connect(path, isolation_level=None)
        self.con.execute("PRAGMA journal_mode=WAL")
        # WAL + NORMAL: no fsync per commit (only at checkpoint). On a power failure at most
        # the last seconds are lost; the DB stays consistent.
        self.con.execute("PRAGMA synchronous=NORMAL")
        self.con.executescript(SCHEMA)
        rct_inverter.ensure_schema(self.con)
        rct_store.ensure_schema(self.con)

    def new_session(self, peer, mode, upstream, started=None, serial=None):
        cur = self.con.execute(
            "INSERT INTO sessions(started, peer, mode, upstream, serial) VALUES(?,?,?,?,?)",
            (started or now(), peer, mode, upstream, serial))
        return cur.lastrowid

    def close_orphans(self):
        """At startup: sessions without an end come from a hard abort (power failure, SIGKILL). Otherwise they would
        count as running forever and never be deleted. End = last reception from this inverter."""
        self.con.execute("UPDATE sessions SET ended=MAX(started, COALESCE((SELECT last_seen FROM inverters i "
                         "WHERE i.serial=sessions.serial), started)) WHERE ended IS NULL")

    def end_session(self, sid):
        try:
            self.con.execute("UPDATE sessions SET ended=? WHERE id=?", (now(), sid))
        except sqlite3.Error as e:
            log.warning("Session %d: end not saved: %s", sid, e)


def now():
    return dt.datetime.now(dt.timezone.utc).isoformat(timespec="milliseconds")


# --------------------------------------------------------------------------
# Server
# --------------------------------------------------------------------------
db: DB
PROFILE: dict


LOOP_LAG_WARN = 2.0  # s: blocked this long (e.g. waiting for the DB lock) = warning in the log


async def alive(interval=5):
    """Sign of life of the main loop for /health (the dashboard runs in another loop). Also reports when the loop was
    blocked: DB accesses run synchronously here; while one waits, heartbeat and reception of all inverters stall."""
    while True:
        rct_web.mark_alive()
        sec.flush()  # add summary lines of the security log
        rct_logfile.summarize()  # ... and of the application log
        t = time.monotonic()
        await asyncio.sleep(interval)
        lag = time.monotonic() - t - interval
        if lag > LOOP_LAG_WARN:
            log.warning("Main loop blocked for %.1f s (reception and requests of all inverters stalled)", lag)


async def compact_loop(interval=3600, first=60):
    """Hourly: aggregate completed days, delete detailed data older than DETAIL_DAYS (rct_store)."""
    await asyncio.sleep(first)
    while True:
        try:
            await asyncio.to_thread(rct_store.compact, DB_PATH)
        except Exception:
            log.exception("Aggregation failed")
        await asyncio.sleep(interval)


async def backup_loop(interval=600, first=120):
    """Daily backup to data/backup/ (rct_backup): check every 10 min whether today's is due."""
    await asyncio.sleep(first)
    while True:
        try:
            await asyncio.to_thread(rct_backup.run_if_due, DB_PATH, rct_inverter.LOCAL_TZ)
        except Exception:
            log.exception("Backup failed")
        await asyncio.sleep(interval)


async def flush_loop():
    """Collected live and one-minute values of all inverters into the DB in one commit (rct_inverter.WriteBuffer)."""
    while True:
        await asyncio.sleep(rct_inverter.FLUSH_INTERVAL)
        try:
            rct_inverter.flush(db.con)
        except Exception:
            log.exception("Writing the collected values failed")


async def pump(reader, writer, direction, parser, collector=None, timeout=None):
    """Reads from reader, optionally forwards to writer, optionally evaluates."""
    try:
        while True:
            try:
                data = await asyncio.wait_for(reader.read(65536), timeout)
            except asyncio.TimeoutError:
                log.warning("%s no data for %.0f s, closing connection", direction, timeout)
                break
            if not data:
                break
            # forward first: portal and inverter should never wait for the evaluation.
            if writer is not None:
                writer.write(data)
                await writer.drain()
            frames = parser.feed(data)
            if collector is not None:
                collector.handle(frames)
                if collector.rejected:
                    break  # serial number not approved: end connection
            # read() returns without a pause when the buffer is full: yield explicitly,
            # so that requests and the reload watcher get their turn even under constant load.
            await asyncio.sleep(0)
    except (ConnectionError, asyncio.IncompleteReadError) as e:
        # without a serial number only debug: otherwise connection attempts on 8899 would fill the Docker log
        log.log(logging.INFO if collector is None or collector.serial else logging.DEBUG,
                "%s connection ended: %s", direction, e)
    except Exception:
        log.exception("%s error in the connection", direction)
    finally:
        if writer is not None:
            writer.close()


async def connect_upstream():
    """MODE=proxy only: connection to the portal. None if not set or not reachable."""
    if not UPSTREAM_HOST:
        log.warning("MODE=proxy without UPSTREAM_HOST -> server mode")
        return None
    try:
        return await asyncio.wait_for(asyncio.open_connection(UPSTREAM_HOST, UPSTREAM_PORT), timeout=15)
    except Exception as e:
        log.warning("Upstream %s:%d not reachable (%s) -> server mode", UPSTREAM_HOST, UPSTREAM_PORT, e)
        return None


_active = 0       # open connections on 8899
_refused = 0      # connections rejected because of MAX_CONNECTIONS since start
_conn_seq = 0     # sequence number of connections since start (log, before there is a session)


async def handle(inv_reader, inv_writer):
    """Limits the concurrent connections; each one is served individually in session()."""
    global _active, _refused
    if _active >= MAX_CONNECTIONS:
        _refused += 1
        sec.event("Connection rejected (8899)", sec.peer_ip(inv_writer),
                  "already %d open (MAX_CONNECTIONS), %d rejected in total", _active, _refused)
        inv_writer.close()
        return
    _active += 1
    try:
        await session(inv_reader, inv_writer)
    finally:
        _active -= 1


async def session(inv_reader, inv_writer):
    """One connection on 8899. The row in `sessions` is only created with an approved serial number
    (Collector.open_session); connections without one write nothing to the DB and only debug lines to the log."""
    global _conn_seq
    _conn_seq += 1
    try:
        peer = "%s:%s" % inv_writer.get_extra_info("peername")[:2]
    except TypeError:  # connection already gone again
        inv_writer.close()
        return
    upstream = await connect_upstream() if MODE == "proxy" else None
    mode = "proxy" if upstream else "server"
    opened = time.monotonic()
    started, up = now(), f"{UPSTREAM_HOST}:{UPSTREAM_PORT}" if upstream else None
    collector = rct_inverter.Collector(
        db.con, None, peer, open_session=lambda serial: db.new_session(peer, mode, up, started, serial),
        conn=_conn_seq)
    log.debug("Connection #%d from %s (mode %s)", _conn_seq, peer, mode)

    async def require_serial():  # an inverter sends its serial number within the first seconds; otherwise it is no inverter
        await asyncio.sleep(SERIAL_TIMEOUT)
        if collector.serial is None:
            sec.event("No serial number (8899)", sec.peer_ip(inv_writer),
                      "%s closed after %.0f s", collector.label, SERIAL_TIMEOUT)
            inv_writer.close()

    watchdog = asyncio.create_task(require_serial())
    try:
        if upstream:
            up_reader, up_writer = upstream
            await asyncio.gather(
                pump(inv_reader, up_writer, "INV->", FrameParser(), collector, INV_TIMEOUT),
                pump(up_reader, inv_writer, "<-SRV", FrameParser()),
            )
        else:
            driver = rct_inverter.Driver(inv_writer, PROFILE, build_frame, collector)

            async def drive():
                try:
                    await driver.run()
                except (ConnectionError, OSError) as e:
                    log.info("%s: sending to inverter ended: %s", collector.label, e)
                except Exception:
                    log.exception("%s: error in server mode", collector.label)
                finally:
                    inv_writer.close()  # also ends pump()

            task = asyncio.create_task(drive())
            await pump(inv_reader, None, "INV->", FrameParser(), collector, INV_TIMEOUT)
            task.cancel()
    finally:
        # aborted before SERIAL_TIMEOUT: otherwise it would stay invisible that an inverter tried
        if collector.serial is None and not collector.rejected and not watchdog.done():
            sec.event("Closed without serial number (8899)", peer.rsplit(":", 1)[0],
                      "%s after %.1f s", collector.label, time.monotonic() - opened)
        watchdog.cancel()
        inv_writer.close()
        collector.report_link()  # statistics up to the end of the connection (link_stats)
        rct_inverter.flush(db.con)  # last values of this connection right away, not with the next cycle
        if collector.sid is not None:
            db.end_session(collector.sid)
            log.info("%s ended (inverter %s)", collector.label, collector.serial or "unknown")
        else:
            log.debug("%s ended (without approved serial number)", collector.label)


async def main():
    global db, PROFILE
    # stdout instead of stderr: some container managers show everything on stderr as "errors".
    console = logging.StreamHandler(sys.stdout)
    console.setFormatter(logging.Formatter("%(asctime)s %(levelname)s %(message)s"))
    logging.basicConfig(level=LOG_LEVEL, handlers=[console])
    data_dir = os.path.dirname(os.path.abspath(DB_PATH))
    security_log = sec.setup(data_dir)
    app_log = rct_logfile.setup(data_dir, security_separate=bool(security_log))
    if app_log:
        # Docker log only errors (stays small); everything else is in data/rct.log or data/security.log.
        # Without a writable rct.log it keeps getting everything.
        console.setLevel(logging.ERROR)
    db = DB(DB_PATH)
    db.close_orphans()
    PROFILE = rct_inverter.load_profile(PROFILE_PATH)
    version = rct_reload.code_hash()
    log.info("Code version %s", version)
    rct_web.mark_alive()
    stop_web = rct_web.run_in_thread(DB_PATH, LISTEN_HOST, WEB_PORT, version)
    server = await asyncio.start_server(handle, LISTEN_HOST, LISTEN_PORT)
    log.info("Listening on %s:%d, mode=%s%s, DB=%s, %s, process identity %s, application log %s, "
             "security log %s, daily backup from %d o'clock to %s (%d copies)",
             LISTEN_HOST, LISTEN_PORT, MODE,
             f" (Upstream {UPSTREAM_HOST}:{UPSTREAM_PORT})" if MODE == "proxy" else "", DB_PATH,
             rct_inverter.allowed_info(),
             f"UID {os.getuid()}/GID {os.getgid()}" if hasattr(os, "getuid") else "-",
             app_log or "Docker log only", security_log or "Docker log only",
             rct_backup.BACKUP_HOUR, rct_backup.backup_dir(DB_PATH), rct_backup.BACKUP_KEEP)

    tasks = [asyncio.create_task(t) for t in (alive(), compact_loop(), backup_loop(), flush_loop())]
    stop = asyncio.Event()
    # docker stop / host restart: SIGTERM. As PID 1 in the container the kernel ignores SIGTERM without an own
    # handler; Docker would kill hard after 10 s (SIGKILL), and buffered values (up to FLUSH_INTERVAL) would be lost.
    reason = ["restart with new code"]

    def on_signal(sig):
        reason[0] = f"Signal {sig.name}"
        stop.set()

    for sig in (signal.SIGTERM, signal.SIGINT):
        try:
            asyncio.get_running_loop().add_signal_handler(sig, on_signal, sig)
        except (NotImplementedError, RuntimeError):  # Windows: only for tests, no handler there
            pass
    if AUTO_RELOAD:
        tasks.append(asyncio.create_task(rct_reload.watch(stop, version)))
    await stop.wait()  # runs until new code is detected or SIGTERM arrives

    # end cleanly: after a code change Docker restarts the container with the new code.
    server.close()
    stop_web()
    for t in tasks:
        t.cancel()
    rct_inverter.flush(db.con)
    db.con.execute("UPDATE sessions SET ended=? WHERE ended IS NULL", (now(),))
    sec.flush(force=True)
    rct_logfile.summarize(force=True)
    log.info("Stopped (%s).", reason[0])


if __name__ == "__main__":
    asyncio.run(main())
