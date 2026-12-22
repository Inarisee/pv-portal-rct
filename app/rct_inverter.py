"""
Inverter data: assignment by serial number (Collector) and own requests in the portal's cycle
(Driver, MODE=server only).

Collector: evaluates the inverter's responses (in every mode), recognises the serial number
(inverter_sn) and stores dashboard values, snapshots and the 5-minute history under this
serial number. Several inverters = several connections = several serial numbers.

Writing (WriteBuffer, LIVE): live values (latest) and one-minute values (samples) go into memory immediately
(the dashboard reads the live values from there) and every FLUSH_INTERVAL seconds into the DB for all inverters in
one commit (rct_sniffer.flush_loop, also at the end of each connection and on shutdown). Timestamp = reception, not
writing. 5-minute history and archive (rare; the Driver reads their state from the DB) are written immediately.

Approval: only serial numbers from ALLOWED_FILE (data/allowed_serials.txt, one per line, # = comment)
are accepted; other connections are closed without storing anything. If the file is missing, nobody is
accepted (error in the log), except with ALLOW_ALL=1. The file is reread for every new serial number; changes
apply without a restart.

Driver: takes over the role of the portal (subscription, heartbeat, app/subscription.json), but more economically
(docs/polling.md): it reads the 5-minute history after connection setup and then hourly, page by page
backwards to the last stored value (at most BACKFILL_DAYS; new inverter: everything the inverter still has),
one request after another. The energy archive (daily/monthly/yearly values) at most once per local day
(state in fetch_state, checked hourly), only up to the stored state. Unanswered logger requests are repeated a
limited number of times; the rest is recorded as a gap and fetched later (gaps). The 300 s package only reads
values that the dashboard uses and that the inverter has not sent by itself during that time anyway.
Writes nothing but timestamps to logger.*_log_ts (= query) (_query).
"""
import asyncio
import datetime as dt
import hashlib
import hmac
import json
import logging
import os
import re
import sqlite3
import threading
import time
from collections import Counter
from zoneinfo import ZoneInfo

import rct_security as sec
from rct_oids import (ARCHIVE, DASHBOARD, DESCRIPTION_OID, HISTORY, LOGGER_QUERY_OIDS, RESPONSE_CMDS, SERIAL_OID,
                      SAMPLED_KINDS, decode_float, decode_int, decode_text, decode_timeseries)

log = logging.getLogger("rct.inv")

SAMPLE_INTERVAL = float(os.getenv("SAMPLE_INTERVAL", "60"))  # s, minimum interval per value in `samples`
PENDING_MAX = 20000
DETAIL_DAYS = int(os.getenv("DETAIL_DAYS", "500"))  # retention of detailed data in days (deleted in rct_store)
# Energy counters (one-minute values) are not needed by anyone after aggregation into daily values, the connection
# statistics only for comparisons over weeks: both shorter, together a good half of the database
COUNTER_DAYS = min(DETAIL_DAYS, int(os.getenv("COUNTER_DAYS", "35")))
LINK_DAYS = min(DETAIL_DAYS, int(os.getenv("LINK_DAYS", "90")))
# The 5-minute history is fetched from the inverter at most this far back: one request per value and day, so it is
# limited even with longer retention (spares the inverter)
BACKFILL_DAYS = min(28, DETAIL_DAYS)
ALLOWED_FILE = os.getenv("ALLOWED_FILE", os.path.join(os.path.dirname(os.getenv("DB_PATH", "/data/rct.sqlite")),
                                                       "allowed_serials.txt"))
ALLOW_ALL = os.getenv("ALLOW_ALL", "0") == "1"  # only without an approval list: accept all serial numbers
SERIAL_RE = re.compile(r"[0-9A-Za-z]{6,32}")
FLUSH_INTERVAL = float(os.getenv("FLUSH_INTERVAL", "60"))  # s: collected live/one-minute values into the DB
SAMPLES_MAX = 200000  # buffered one-minute values in case the DB is not writable for a long time (oldest are dropped)
LINK_REPORT = float(os.getenv("LINK_REPORT", "600"))  # s: connection statistics per inverter in link_stats
LOGGER_REPLY_MAX = 400  # values per logger response (the inverter sends at most 288), the rest is discarded
LOGGER_REPLY_WINDOW = 60.0  # s after the request during which logger responses are accepted (also late ones)
LOGGER_REPLIES = 3      # accepted responses per request (real ones come singly, after retries also twice)
FUTURE_SLACK = 86400  # s: history/archive with a timestamp later than now + 1 day (inverter local time) = injected

try:
    LOCAL_TZ = ZoneInfo(os.getenv("TZ") or "Europe/Berlin")
except Exception:  # no time zone data (e.g. Windows without tzdata)
    LOCAL_TZ = dt.timezone.utc
    log.warning("Time zone %s not available: logger times are treated as UTC",
                os.getenv("TZ") or "Europe/Berlin")

SAMPLES_COLUMNS = "serial TEXT, key TEXT, ts TEXT, value REAL, PRIMARY KEY(serial, key, ts)"
HISTORY_COLUMNS = "serial TEXT, key TEXT, ts_utc TEXT, ts_local TEXT, value REAL, PRIMARY KEY(serial, key, ts_utc)"

SCHEMA = """
CREATE TABLE IF NOT EXISTS inverters(
  serial TEXT PRIMARY KEY, first_seen TEXT, last_seen TEXT, description TEXT, firmware TEXT, peer TEXT);
CREATE TABLE IF NOT EXISTS latest(
  serial TEXT, oid TEXT, key TEXT, unit TEXT, ts TEXT, value REAL, text TEXT,
  PRIMARY KEY(serial, oid));
-- WITHOUT ROWID: the rows are sorted by (serial, key, ts); charts read them contiguously
-- without an own index (the former covering index idx_samples_kv was a second copy of all values)
CREATE TABLE IF NOT EXISTS samples(""" + SAMPLES_COLUMNS + """) WITHOUT ROWID;
DROP INDEX IF EXISTS idx_samples;
DROP INDEX IF EXISTS idx_samples_kv;
CREATE TABLE IF NOT EXISTS history(""" + HISTORY_COLUMNS + """) WITHOUT ROWID;
-- energy archive of the inverter, raw and permanent: ts_raw = inverter wall-clock time encoded as Unix time,
-- ts_local = the same time readable; value = Wh as delivered (feed-in possibly negative)
CREATE TABLE IF NOT EXISTS archive(
  serial TEXT, period TEXT, key TEXT, ts_raw INT, ts_local TEXT, value REAL,
  PRIMARY KEY(serial, period, key, ts_raw));
-- connection quality statistics (docs/polling.md): one row per inverter and LINK_REPORT or session end
CREATE TABLE IF NOT EXISTS link_stats(
  serial TEXT, session INT, ts TEXT, seconds REAL,
  sent INT, answered INT, lost INT, late INT, overlap INT,
  lat_avg REAL, lat_p95 REAL, lat_max REAL,
  pushes INT, crc INT, broken INT, other INT, rx_bytes INT, detail TEXT);
CREATE INDEX IF NOT EXISTS idx_link_stats ON link_stats(serial, ts);
-- last successful run per inverter and task (e.g. archive), so that a reconnect does not restart everything
CREATE TABLE IF NOT EXISTS fetch_state(serial TEXT, task TEXT, last_ok TEXT, PRIMARY KEY(serial, task));
-- gaps in history/archive because the inverter did not respond: missing from from_raw backwards to until_raw
-- (NULL = everything). from_raw NULL = done; tries = attempts to fetch it (at most Driver.GAP_TRIES, then given up)
CREATE TABLE IF NOT EXISTS gaps(
  serial TEXT, oid TEXT, from_raw INT, until_raw INT, tries INT, last_try REAL, PRIMARY KEY(serial, oid));
"""


# Access list: per line "SERIALNUMBER [PIN-HASH]  # comment". The PIN hash is created with hash_pin
# (PBKDF2-SHA256); without a PIN the inverter may send data, but nobody can log in to the dashboard.
PIN_ITERATIONS = 200_000
_access_cache = (None, None)  # ((mtime_ns, size), {serial: pin_hash})


def pin_salt(serial):
    """Fixed salt per serial number, so that the hash is the same every time it is created."""
    return hashlib.sha256(("rct-pin-salt:" + serial.upper()).encode()).digest()[:16]


def hash_pin(serial, pin, iterations=PIN_ITERATIONS):
    """PIN -> "pbkdf2_sha256$<iterations>$<hash hex>" (format of the access list)."""
    dk = hashlib.pbkdf2_hmac("sha256", pin.encode(), pin_salt(serial), iterations, 32)
    return f"pbkdf2_sha256${iterations}${dk.hex()}"


def check_pin(serial, pin, stored):
    """Check the PIN against the stored hash (constant time comparison)."""
    try:
        algo, iterations, _ = stored.split("$")
        if algo != "pbkdf2_sha256":
            return False
        return hmac.compare_digest(hash_pin(serial, pin, int(iterations)), stored)
    except (ValueError, AttributeError):
        return False


def access_list():
    """{SERIALNUMBER: pin_hash ('' = no PIN)}. File missing: {} (nobody may send), only with ALLOW_ALL=1
    None (= all inverters may send, e.g. for testing). Cached as long as the file does not change (the
    dashboard asks on every request)."""
    global _access_cache
    try:
        st = os.stat(ALLOWED_FILE)
    except FileNotFoundError:
        return None if ALLOW_ALL else {}
    except OSError as e:  # present but not readable: admit nobody instead of everyone
        log.error("Approval list %s not readable (%s): all inverters are rejected", ALLOWED_FILE, e)
        return {}
    key = (st.st_mtime_ns, st.st_size)
    if _access_cache[0] != key:
        entries = {}
        try:
            # file saved by hand: skip a BOM; another encoding in a comment must not lock everyone out
            with open(ALLOWED_FILE, encoding="utf-8-sig", errors="replace") as f:
                for line in f:
                    parts = line.split("#", 1)[0].split()
                    if parts:
                        entries[parts[0].upper()] = parts[1] if len(parts) > 1 else ""
        except OSError as e:
            log.error("Approval list %s not readable (%s): all inverters are rejected", ALLOWED_FILE, e)
            return {}
        _access_cache = (key, entries)
    return _access_cache[1]


def allowed_serials():
    """Approved serial numbers (upper case) or None if the file is missing (= all allowed)."""
    access = access_list()
    return None if access is None else set(access)


def allowed_info():
    access = access_list()
    if access is None:
        return f"approval: all serial numbers ({ALLOWED_FILE} missing, ALLOW_ALL=1; dashboard login not possible)"
    if not os.path.exists(ALLOWED_FILE):
        log.error("Approval list %s missing: all inverters are rejected (create it, see README; ALLOW_ALL=1 = "
                  "accept all)", ALLOWED_FILE)
        return f"approval: none ({ALLOWED_FILE} missing, all inverters are rejected)"
    return (f"approval: {len(access)} serial number(s) from {ALLOWED_FILE}, "
            f"{sum(1 for v in access.values() if v)} with PIN")


def ensure_schema(con):
    _migrate_rowid(con)
    con.executescript(SCHEMA)


def _migrate_rowid(con):
    """Conversion of samples and history to WITHOUT ROWID (since 2026-12-19 and 2026-12-20): once at startup.

    Saves about half of the table (rows and primary key index held the same values). There were no duplicate keys;
    they would be discarded while copying."""
    def old_table(table):
        row = con.execute("SELECT sql FROM sqlite_master WHERE type='table' AND name=?", (table,)).fetchone()
        return row is not None and "WITHOUT ROWID" not in row[0].upper()

    if con.in_transaction:
        con.commit()
    started, moved = time.monotonic(), []
    for table, columns, names in (("samples", SAMPLES_COLUMNS, "serial, key, ts, value"),
                                  ("history", HISTORY_COLUMNS, "serial, key, ts_utc, ts_local, value")):
        if not old_table(table):
            continue
        con.execute("BEGIN IMMEDIATE")
        try:
            if not old_table(table):  # another connection was faster
                con.execute("ROLLBACK")
                continue
            con.execute(f"DROP TABLE IF EXISTS {table}_new")
            con.execute(f"CREATE TABLE {table}_new({columns}) WITHOUT ROWID")
            n = con.execute(f"INSERT OR IGNORE INTO {table}_new({names}) SELECT {names} FROM {table} "
                            "ORDER BY 1, 2, 3").rowcount
            con.execute(f"DROP TABLE {table}")  # with its indexes
            con.execute(f"ALTER TABLE {table}_new RENAME TO {table}")
            con.execute("COMMIT")
        except Exception:
            if con.in_transaction:
                con.execute("ROLLBACK")
            raise
        moved.append(f"{table} {n} rows")
    if not moved:
        return
    try:
        con.execute("VACUUM")  # returns the freed space to the filesystem
    except sqlite3.Error as e:
        log.warning("Tables converted, VACUUM failed (space will be reused later): %s", e)
    log.info("Converted to WITHOUT ROWID: %s (%.1f s)", ", ".join(moved), time.monotonic() - started)


def _ms(seconds):
    return "-" if seconds is None else f"{seconds * 1000:.0f}"


def utc_now():
    return dt.datetime.now(dt.timezone.utc).isoformat(timespec="milliseconds")


def log_time_to_utc(ts_raw: int):
    """Logger time of the inverter = local wall-clock time encoded as Unix time -> (utc_iso, local_iso)."""
    local = dt.datetime.fromtimestamp(ts_raw, dt.timezone.utc).replace(tzinfo=None)
    utc = local.replace(tzinfo=LOCAL_TZ).astimezone(dt.timezone.utc)
    return utc.isoformat(timespec="seconds"), local.isoformat(timespec="seconds")


def wr_now_raw():
    """Now in the inverter's logger time (local wall-clock time encoded as Unix time)."""
    return int(dt.datetime.now(LOCAL_TZ).replace(tzinfo=dt.timezone.utc).timestamp())


def history_query_ts():
    """Query time for the 5-minute history: inverter local time + 60 s, at most the end of today.
    Not UTC + 12 h like the portal: from 12:00 UTC (1 p.m. CET) that lies on the next day in inverter
    local time, and then the inverter no longer responds (observed 2026-12-12: history ends at 13:00)."""
    now = wr_now_raw()
    return min(now + 60, now - now % 86400 + 86399)


# --------------------------------------------------------------------------
# Connection statistics (docs/polling.md)
# --------------------------------------------------------------------------
class LinkStats:
    """Counts per connection what the Driver requests and what the inverter delivers: answered, lost (no response
    within TIMEOUT), late, pushes per OID, CRC errors, truncated frames, latency, data volume.
    Matched only by OID (the inverter does not necessarily respond in the order of the requests)."""

    TIMEOUT = {"read": 5.0, "logger": 10.0}  # s without response -> lost
    LATE_WINDOW = 60.0                         # s: a response to a lost request counts as late
    LOGGER_KINDS = {"history", "backfill", "archive"}
    MAX_LAT = 5000                             # latency values per period (memory limit)
    MAX_OIDS = 1000                            # different OIDs per connection (an inverter sends ~150): anyone
                                               # inventing new ones on 8899 would otherwise fill the memory

    def __init__(self):
        self.pending = {}       # oid_hex -> (monotonic sent, kind)
        self.expired = {}       # oid_hex -> (monotonic lost, kind), only OIDs not subscribed
        self.subscribed = set() # subscribed OIDs: their responses can also be pushes
        self.last_rx = {}       # oid_hex -> monotonic of the last valid response (for the Driver)
        self._reset()

    def _reset(self):
        self.t0 = time.monotonic()
        self.sent, self.answered, self.lost, self.late, self.overlap = (Counter() for _ in range(5))
        self.pushes = Counter()
        self.crc = self.broken = self.other = self.rx_bytes = 0
        self.lat = []

    def request(self, kind, oids):
        """The Driver has sent a request of kind `kind` for `oids` (int)."""
        now = time.monotonic()
        for oid in oids:
            h = f"{oid:08X}"
            if h in self.pending:
                self.overlap[kind] += 1  # new request although the previous one is still unanswered
            self.pending[h] = (now, kind)
            self.sent[kind] += 1

    def frame(self, f):
        """Every frame received from the inverter (also broken ones)."""
        if "error" in f:
            self.broken += 1
            return
        if not f["crc_ok"]:
            self.crc += 1
            return
        if f["cmd"] not in RESPONSE_CMDS or f["oid"] is None:
            self.other += 1
            return
        self.rx_bytes += len(f["data"]) + 4
        h, now = f"{f['oid']:08X}", time.monotonic()
        if h not in self.last_rx and len(self.last_rx) >= self.MAX_OIDS:
            self.other += 1
            return
        self.last_rx[h] = now
        sent = self.pending.pop(h, None)
        if sent:
            self.answered[sent[1]] += 1
            if len(self.lat) < self.MAX_LAT:
                self.lat.append(now - sent[0])
            return
        lost = self.expired.pop(h, None)
        if lost and now - lost[0] < self.LATE_WINDOW:
            self.late[lost[1]] += 1
            return
        self.pushes[h] += 1

    def expire(self):
        now = time.monotonic()
        for h, (t, kind) in list(self.pending.items()):
            if now - t > self.TIMEOUT["logger" if kind in self.LOGGER_KINDS else "read"]:
                del self.pending[h]
                self.lost[kind] += 1
                if h not in self.subscribed:
                    self.expired[h] = (now, kind)
        for h, (t, _) in list(self.expired.items()):
            if now - t >= self.LATE_WINDOW:
                del self.expired[h]

    def report(self):
        """Row for link_stats (without serial/session/ts) and reset the counters."""
        self.expire()
        lat = sorted(self.lat)
        kinds = sorted(set(self.sent) | set(self.answered) | set(self.lost) | set(self.late))
        row = {
            "seconds": round(time.monotonic() - self.t0, 1),
            "sent": sum(self.sent.values()), "answered": sum(self.answered.values()),
            "lost": sum(self.lost.values()), "late": sum(self.late.values()), "overlap": sum(self.overlap.values()),
            "lat_avg": round(sum(lat) / len(lat), 3) if lat else None,
            "lat_p95": round(lat[int(0.95 * (len(lat) - 1))], 3) if lat else None,
            "lat_max": round(lat[-1], 3) if lat else None,
            "pushes": sum(self.pushes.values()), "crc": self.crc, "broken": self.broken, "other": self.other,
            "rx_bytes": self.rx_bytes,
            "detail": json.dumps({
                "kinds": {k: [self.sent[k], self.answered[k], self.lost[k], self.late[k], self.overlap[k]]
                          for k in kinds},
                "pushes": dict(sorted(self.pushes.items()))}, separators=(",", ":")),
        }
        self._reset()
        return row


# --------------------------------------------------------------------------
# Collector
# --------------------------------------------------------------------------
class Collector:
    """sid: row in `sessions`. With open_session (serial -> sid) it is only created when an approved serial number
    arrives: connections without an (approved) serial number write nothing to the DB (otherwise the DB could be
    filled with connection attempts via port 8899). conn: sequence number of the connection for the log."""

    def __init__(self, con, sid, peer, open_session=None, conn=None):
        self.con, self.sid, self.peer = con, sid, peer
        self.open_session, self.conn = open_session, conn
        self.serial = None
        self.first_contact = False  # True: inverter connects for the first time (not yet in `inverters`)
        self.history_known = {}     # state of the 5-minute history when the serial number was recognised (history_newest)
        self.pending = []           # operations until the serial number is known
        self.pending_replies = []   # logger responses in it, counted only after storing
        self.last_sample = {}       # key -> monotonic
        self.only_expected = False  # True (Driver): accept logger responses only to own requests (expect)
        self.expected = {}          # logger OID -> [responses still allowed, monotonic of the last request]
        self.replies = {}           # logger OID -> (number of responses, number of values, oldest ts_raw) for the Driver
        self.rejected = False       # serial number not approved -> store nothing, end connection
        self.implausible = set()    # keys with discarded values (already logged)
        self.db_errors = 0          # failed write operations (values discarded, connection stays)
        self.link = LinkStats()     # connection statistics (Driver reports requests, handle() the responses)

    def handle(self, frames):
        if self.rejected:
            return
        ops, replies = [], []
        for f in frames:
            self.link.frame(f)
            if "error" in f or not f["crc_ok"] or f["cmd"] not in RESPONSE_CMDS or f["oid"] is None:
                continue
            oid, data, ts = f"{f['oid']:08X}", f["data"], utc_now()  # timestamp = reception

            if oid in HISTORY or oid in ARCHIVE:
                if not self._is_expected(oid):
                    sec.event("Unrequested logger response (8899)", str(self.peer).rsplit(":", 1)[0],
                              "%s: %s discarded", self.label, oid)
                    continue
                series = self._drop_implausible(oid, decode_timeseries(data) or [])
                replies.append((oid, len(series), min((t for t, _ in series), default=None)))
                if series:
                    ops.append(("hist", HISTORY[oid], series) if oid in HISTORY else ("arch", *ARCHIVE[oid], series))
                continue
            if oid not in DASHBOARD:
                continue  # not used by the dashboard: discard

            key, unit, kind = DASHBOARD[oid]
            if kind == "text":
                text, value = decode_text(data), None
                if oid == SERIAL_OID:  # otherwise the same number in different case would count as another inverter
                    text = text.upper()
                if oid == SERIAL_OID and text and text != self.serial:
                    if not self._set_serial(text):
                        return
            else:
                text = None
                value = decode_int(data, kind == "int32") if kind in ("int32", "uint32") else decode_float(data)
                if value is None:
                    if key not in self.implausible:  # once per connection, a broken counter arrives constantly
                        self.implausible.add(key)
                        log.warning("%s: implausible value for %s discarded (raw data %s)",
                                    self.label, key, data[:8].hex())
                    continue
            ops.append(("latest", oid, key, unit, value, text, ts))
            if value is not None and kind in SAMPLED_KINDS:
                t = time.monotonic()
                if t - self.last_sample.get(key, -1e9) >= SAMPLE_INTERVAL:
                    self.last_sample[key] = t
                    ops.append(("sample", key, value, ts))

        if self.serial is None:
            # logger responses (MODE=proxy only, the Driver only asks once the serial number is known) count only when
            # stored; if part of them falls out of the buffer, all count as not received
            if len(self.pending) + len(ops) > PENDING_MAX:
                self.pending_replies = []
            self.pending.extend(ops)
            del self.pending[:-PENDING_MAX]
            self.pending_replies.extend(replies)
            return
        if self.pending or self.pending_replies:
            ops, self.pending = self.pending + ops, []
            replies, self.pending_replies = self.pending_replies + replies, []
        live = [op for op in ops if op[0] in ("latest", "sample")]
        if live:
            BUFFER.add(self.serial, live)  # immediately in the dashboard, into the DB with the next flush()
        logger = [op for op in ops if op[0] in ("hist", "arch")]
        # write immediately: the Driver reads the stored state (history_newest). Not stored = not counted as a
        # response: the Driver then asks again or records the gap instead of considering the page done.
        if not logger or self._write_safe(logger):
            self._count_replies(replies)

    def _count_replies(self, replies):
        for oid, count, oldest in replies:
            self.replies[oid] = (self.replies.get(oid, (0,))[0] + 1, count, oldest)

    def expect(self, oid):
        """The Driver is about to request this logger OID: accept responses to it."""
        left, sent = self.expected.get(oid, (0, 0.0))
        now = time.monotonic()
        self.expected[oid] = [(left if now - sent < LOGGER_REPLY_WINDOW else 0) + LOGGER_REPLIES, now]

    def _is_expected(self, oid):
        """Without this check, anyone who knows an approved serial number could send any number of history values to
        8899 and thereby fill the DB (and the server's disk) or overwrite stored history."""
        if not self.only_expected:
            return True  # MODE=proxy: there the portal asks, not the Driver
        entry = self.expected.get(oid)
        if not entry or entry[0] <= 0 or time.monotonic() - entry[1] > LOGGER_REPLY_WINDOW:
            return False
        entry[0] -= 1
        return True

    def _drop_implausible(self, oid, series):
        """Only values the inverter can deliver in response to a request: at most LOGGER_REPLY_MAX, not in the future,
        history not older than the backfill reaches, archive only at the end of a day (23:59:59)."""
        series = self._drop_future(oid, series[:LOGGER_REPLY_MAX])
        if oid in ARCHIVE:
            return [(t, v) for t, v in series if t % 86400 == 86399]
        oldest = wr_now_raw() - (BACKFILL_DAYS + 3) * 86400
        return [(t, v) for t, v in series if t >= oldest]

    def _drop_future(self, oid, series):
        """History/archive: discard entries more than FUTURE_SLACK after now (inverter local time). Real responses
        reach at most today 23:59:59 (daily/monthly/yearly entries, query time ≤ end of day). An injected entry far
        in the future would otherwise become the "latest state": from then on the archive would only get
        INSERT OR IGNORE (values frozen), and Driver/history would consider the state current."""
        limit = wr_now_raw() + FUTURE_SLACK
        kept = [(t, v) for t, v in series if t <= limit]
        if len(kept) < len(series):
            sec.event("Timestamp in the future (8899)", str(self.peer).rsplit(":", 1)[0],
                      "%s: %d of %d entries for %s discarded (up to %s)", self.label, len(series) - len(kept),
                      len(series), oid, dt.datetime.fromtimestamp(max(t for t, _ in series), dt.timezone.utc)
                      .strftime("%Y-%m-%d %H:%M"))
        return kept

    @property
    def label(self):
        """Label for the log: session number (DB), before that the connection number."""
        return f"Session {self.sid}" if self.sid is not None else f"connection #{self.conn}"

    def history_newest(self):
        """{key: most recent stored time (ts_raw, inverter local time)} in this inverter's 5-minute history."""
        if not self.serial:
            return {}
        try:
            return self._history_edge("DESC")
        except sqlite3.Error as e:  # then just backfill from BACKFILL_DAYS (duplicate values are replaced)
            log.warning("State of the 5-minute history not readable: %s", e)
            return {}

    def _history_edge(self, order):
        """{key: oldest (ASC) or most recent (DESC) ts_raw} in the 5-minute history, one primary key lookup per value
        (MIN/MAX over all rows of the inverter would hold up the main loop with long retention)."""
        out = {}
        for key in HISTORY.values():
            row = self.con.execute(f"SELECT ts_local FROM history WHERE serial=? AND key=? ORDER BY ts_utc {order} LIMIT 1",
                                   (self.serial, key)).fetchone()
            if row:
                out[key] = int(dt.datetime.fromisoformat(row[0]).replace(tzinfo=dt.timezone.utc).timestamp())
        return out

    def archive_newest(self):
        """{(period, key): most recent stored ts_raw} in this inverter's energy archive."""
        if not self.serial:
            return {}
        try:
            rows = self.con.execute("SELECT period, key, MAX(ts_raw) FROM archive WHERE serial=? GROUP BY period, key",
                                    (self.serial,)).fetchall()
        except sqlite3.Error as e:
            log.warning("State of the archive not readable: %s", e)
            return {}
        return {(p, k): t for p, k, t in rows}

    def fetch_last(self, task):
        """Time (UTC) of the last successful run of `task` for this inverter (None = never/unknown)."""
        try:
            row = self.con.execute("SELECT last_ok FROM fetch_state WHERE serial=? AND task=?",
                                   (self.serial, task)).fetchone()
        except sqlite3.Error:
            return None
        if not row or not row[0]:
            return None
        return dt.datetime.fromisoformat(row[0])

    def fetch_done(self, task):
        try:
            self.con.execute("INSERT OR REPLACE INTO fetch_state(serial, task, last_ok) VALUES(?,?,?)",
                             (self.serial, task, utc_now()))
        except sqlite3.Error as e:
            log.warning("State of %s not saved: %s", task, e)

    def gap_add(self, oid, from_raw, until_raw, answered=True):
        """Record a gap. One still open for the same OID is extended and keeps its attempts. One given up (GAP_TRIES
        reached) stays given up as long as the inverter delivers nothing at all for this OID (answered=False):
        otherwise an OID it never answers would get GAP_TRIES attempts again every day."""
        try:
            row = self.con.execute("SELECT from_raw, until_raw, tries, last_try FROM gaps WHERE serial=? AND oid=?",
                                   (self.serial, oid)).fetchone()
            tries, last = 0, None
            if row and row[0] is not None and (row[2] < Driver.GAP_TRIES or not answered):
                from_raw, tries, last = max(from_raw, row[0]), row[2], row[3]
                until_raw = None if until_raw is None or row[1] is None else min(until_raw, row[1])
            self.con.execute("INSERT OR REPLACE INTO gaps VALUES(?,?,?,?,?,?)",
                             (self.serial, oid, from_raw, until_raw, tries, last))
        except sqlite3.Error as e:
            log.warning("Gap %s not saved: %s", oid, e)

    def gaps_detect(self):
        """Detect an earlier aborted backfill: a value reaches back more than a day less far than the others of the
        same period (or is missing completely). Only once per OID, as long as there is no row in `gaps`."""
        try:
            known = {r[0] for r in self.con.execute("SELECT oid FROM gaps WHERE serial=?", (self.serial,))}
            first = {("history", k): t for k, t in self._history_edge("ASC").items()}
            first.update({(p, k): t for p, k, t in self.con.execute(
                "SELECT period, key, MIN(ts_raw) FROM archive WHERE serial=? GROUP BY period, key", (self.serial,))})
        except sqlite3.Error as e:
            log.warning("Gaps cannot be checked: %s", e)
            return
        for oid, group in [(o, ("history", k)) for o, k in HISTORY.items()] + list(ARCHIVE.items()):
            start = min((t for (p, _), t in first.items() if p == group[0]), default=None)
            if start is None or oid in known:
                continue
            own = first.get(group, wr_now_raw())
            if own - start > 86400:
                self.gap_add(oid, own - 1, start - 1 if group[0] == "history" else None)

    def gaps_due(self, max_tries, min_age):
        """Open gaps [(oid, from_raw, until_raw, attempts)] whose last attempt was min_age seconds ago."""
        try:
            return self.con.execute(
                "SELECT oid, from_raw, until_raw, tries FROM gaps WHERE serial=? AND from_raw IS NOT NULL AND tries<? "
                "AND (last_try IS NULL OR last_try<=?)", (self.serial, max_tries, time.time() - min_age)).fetchall()
        except sqlite3.Error as e:
            log.warning("Gaps not readable: %s", e)
            return []

    def gap_update(self, oid, from_raw, tries):
        try:
            self.con.execute("UPDATE gaps SET from_raw=?, tries=?, last_try=? WHERE serial=? AND oid=?",
                             (from_raw, tries, time.time(), self.serial, oid))
            return True
        except sqlite3.Error as e:
            log.warning("Gap %s not saved: %s", oid, e)
            return False

    def report_link(self):
        """Write the statistics since the last report to link_stats and one line to the log
        (interim report every 10 min and at the end of the connection)."""
        row = self.link.report()
        if self.serial is None or not (row["sent"] or row["pushes"] or row["crc"] or row["broken"]):
            return
        detail = json.loads(row["detail"])
        lost_by_kind = ", ".join(f"{k} {v[2]}" for k, v in detail["kinds"].items() if v[2])
        log.info("Connection %s (%.0f s): %d requests, %d answered, %d lost%s, %d late, "
                 "latency avg %s / p95 %s ms, %d pushes (%d OIDs), CRC errors %d, truncated %d, %.1f KB",
                 self.serial, row["seconds"], row["sent"], row["answered"], row["lost"],
                 f" ({lost_by_kind})" if lost_by_kind else "", row["late"], _ms(row["lat_avg"]),
                 _ms(row["lat_p95"]), row["pushes"], len(detail["pushes"]), row["crc"], row["broken"],
                 row["rx_bytes"] / 1024)
        try:
            self.con.execute(
                "INSERT INTO link_stats(serial, session, ts, " + ", ".join(row) + ") VALUES(?,?,?" +
                ",?" * len(row) + ")", (self.serial, self.sid, utc_now(), *row.values()))
        except sqlite3.Error as e:
            log.warning("%s: statistics not saved: %s", self.label, e)

    def _set_serial(self, serial):
        """Take over the serial number if valid and approved; otherwise reject the connection (False)."""
        allowed = allowed_serials()
        if not SERIAL_RE.fullmatch(serial) or (allowed is not None and serial.upper() not in allowed):
            sec.event("Inverter rejected (8899)", str(self.peer).rsplit(":", 1)[0],
                      "serial number %r not approved (%s, %s)", serial[:40], self.label, ALLOWED_FILE)
            self.rejected, self.pending, self.pending_replies = True, [], []
            return False
        if self.serial:
            log.warning("%s: serial number changes %s -> %s", self.label, self.serial, serial)
        self.serial = serial
        ts = utc_now()
        try:
            self.first_contact = self.con.execute(
                "SELECT 1 FROM inverters WHERE serial=?", (serial,)).fetchone() is None
            self.con.execute(
                "INSERT INTO inverters(serial, first_seen, last_seen, peer) VALUES(?,?,?,?) "
                "ON CONFLICT(serial) DO UPDATE SET last_seen=excluded.last_seen, peer=excluded.peer",
                (serial, ts, ts, self.peer))
            if self.sid is None and self.open_session:
                self.sid = self.open_session(serial)
            else:
                self.con.execute("UPDATE sessions SET serial=? WHERE id=?", (serial, self.sid))
            self.history_known = self.history_newest()
        except sqlite3.Error as e:  # values still arrive; login only after successful writing
            log.warning("%s: inverter %s not saved: %s", self.label, serial, e)
        log.info("%s: inverter %s (%s)", self.label, serial, self.peer)
        return True

    def _write_safe(self, ops):
        """Store 5-minute history and archive -> True if stored. DB errors (e.g. "database is locked") only discard
        these values; the connection stays."""
        try:
            self._write(ops)
            return True
        except sqlite3.Error as e:
            self.db_errors += 1
            if self.db_errors <= 3 or self.db_errors % 100 == 0:
                log.warning("%s: %d values not saved (%s, error no. %d)",
                            self.label, len(ops), e, self.db_errors)
            return False

    def _write(self, ops):
        s = self.serial
        con = self.con
        con.execute("BEGIN IMMEDIATE")  # reads before writing, see rct_store.compact
        try:
            for op in ops:
                if op[0] == "hist":
                    _, key, series = op
                    con.executemany(
                        "INSERT OR REPLACE INTO history(serial, key, ts_utc, ts_local, value) VALUES(?,?,?,?,?)",
                        [(s, key, *log_time_to_utc(t), v) for t, v in series])
                elif op[0] == "arch":
                    # Completed periods no longer change in the inverter: entries older than the most recent stored one
                    # are never overwritten (an injected response on 8899 could otherwise permanently falsify old
                    # days; the archive takes precedence in `energy`). Only the most recent may still grow.
                    _, period, key, series = op
                    newest = con.execute("SELECT MAX(ts_raw) FROM archive WHERE serial=? AND period=? AND key=?",
                                         (s, period, key)).fetchone()[0]
                    rows = {False: [], True: []}  # overwrite? -> rows
                    for t, v in series:
                        rows[newest is None or t >= newest].append(
                            (s, period, key, t, dt.datetime.fromtimestamp(t, dt.timezone.utc).strftime("%Y-%m-%d %H:%M:%S"), v))
                    for replace, batch in rows.items():
                        con.executemany(f"INSERT OR {'REPLACE' if replace else 'IGNORE'} INTO archive"
                                        "(serial, period, key, ts_raw, ts_local, value) VALUES(?,?,?,?,?,?)", batch)
            con.execute("COMMIT")
        except Exception:
            if con.in_transaction:
                con.execute("ROLLBACK")
            raise


class WriteBuffer:
    """Live and one-minute values of all inverters: readable immediately (live), collected into the DB (flush).

    One commit per FLUSH_INTERVAL for all inverters instead of one per received block (several per second and
    inverter). `latest` keeps only the newest state per value, `samples` are already throttled to SAMPLE_INTERVAL:
    the resolution stays the same, the timestamps come from reception. If writing fails (DB locked), everything
    stays in the buffer for the next attempt. Thread-safe: the dashboard reads live() from its thread.
    """

    def __init__(self):
        self.lock = threading.Lock()
        self.live_values = {}   # serial -> key -> {"value", "text", "unit", "ts"} (for the dashboard)
        self.latest = {}        # (serial, oid) -> (key, unit, ts, value, text), not yet in the DB
        self.samples = []       # (serial, key, ts, value), not yet in the DB
        self.in_flight = []     # one-minute values flush() is currently writing (for pending_samples until the commit)
        self.seen = {}          # serial -> last reception (inverters.last_seen)
        self.errors = 0

    def add(self, serial, ops):
        with self.lock:
            live = self.live_values.setdefault(serial, {})
            for op in ops:
                if op[0] == "latest":
                    _, oid, key, unit, value, text, ts = op
                    live[key] = {"value": value, "text": text, "unit": unit, "ts": ts}
                    self.latest[(serial, oid)] = (key, unit, ts, value, text)
                    self.seen[serial] = max(ts, self.seen.get(serial, ts))
                elif op[0] == "sample":
                    _, key, value, ts = op
                    self.samples.append((serial, key, ts, value))
            del self.samples[:-SAMPLES_MAX]

    def live(self, serial):
        """Current values of an inverter since the start (copy), {} if none have arrived yet."""
        with self.lock:
            return {k: dict(v) for k, v in self.live_values.get(serial, {}).items()}

    def pending_samples(self, serial, keys):
        """One-minute values of an inverter that are not (safely) in the DB yet: [(key, ts, value)].

        For /api/series, so that the balance does not lag behind by up to FLUSH_INTERVAL. Also contains what flush()
        is currently writing: whoever reads here first and then in the DB misses nothing (the reader removes
        duplicates)."""
        keys = set(keys)
        with self.lock:
            return [(k, ts, v) for s, k, ts, v in self.in_flight + self.samples if s == serial and k in keys]

    def flush(self, con):
        """Write the collected values in one commit. -> number of rows written (0 on error: stays in the buffer)."""
        with self.lock:
            latest, samples, seen = self.latest, self.samples, self.seen
            self.latest, self.samples, self.seen = {}, [], {}
            self.in_flight = samples
        if not (latest or samples or seen):
            return 0
        try:
            return self._commit(con, latest, samples, seen)
        finally:
            with self.lock:
                self.in_flight = []

    def _commit(self, con, latest, samples, seen):
        try:
            con.execute("BEGIN")
            try:
                con.executemany("INSERT OR REPLACE INTO latest(serial, oid, key, unit, ts, value, text) "
                                "VALUES(?,?,?,?,?,?,?)",
                                [(s, oid, *row) for (s, oid), row in latest.items()])
                for (s, oid), (key, _, _, _, text) in latest.items():
                    if oid == DESCRIPTION_OID and text:
                        con.execute("UPDATE inverters SET description=? WHERE serial=?", (text, s))
                    elif key == "firmware" and text:
                        con.execute("UPDATE inverters SET firmware=? WHERE serial=?", (text, s))
                # OR IGNORE: the same value with the same timestamp (primary key) is already in the DB
                con.executemany("INSERT OR IGNORE INTO samples(serial, key, ts, value) VALUES(?,?,?,?)", samples)
                con.executemany("UPDATE inverters SET last_seen=? WHERE serial=? AND last_seen<?",
                                [(ts, s, ts) for s, ts in seen.items()])
                con.execute("COMMIT")
            except Exception:
                if con.in_transaction:
                    con.execute("ROLLBACK")
                raise
        except sqlite3.Error as e:
            with self.lock:  # put back; newer values that arrived in the meantime take precedence
                for k, v in latest.items():
                    self.latest.setdefault(k, v)
                self.samples[:0] = samples
                del self.samples[:-SAMPLES_MAX]
                for s, ts in seen.items():
                    self.seen.setdefault(s, ts)
            self.errors += 1
            if self.errors <= 3 or self.errors % 100 == 0:
                log.warning("Values not saved, next attempt next time (%s, %d values, error no. %d)",
                            e, len(latest) + len(samples), self.errors)
            return 0
        return len(latest) + len(samples)


BUFFER = WriteBuffer()


def flush(con):
    """Buffered live and one-minute values of all inverters into the DB (rct_sniffer: regularly, at connection end, on shutdown)."""
    return BUFFER.flush(con)


# --------------------------------------------------------------------------
# Driver (server mode)
# --------------------------------------------------------------------------
READ, WRITE, SUB_07, READ_PERIODICALLY = 0x01, 0x02, 0x07, 0x08


def load_profile(path):
    with open(path, encoding="utf-8") as f:
        p = json.load(f)
    oids = lambda sec: [int(o["oid"], 16) for o in sec["oids"]]  # noqa: E731
    prof = {
        "subscribe": oids(p["subscribe"]),
        "heartbeat": (float(p["heartbeat"]["interval"]), oids(p["heartbeat"])),
        "live": (float(p["live"]["max_age"]), oids(p["live"])) if "live" in p else (0.0, []),
        "load": (float(p["load"]["interval"]), oids(p["load"])) if "load" in p else (0.0, []),
        "minute": (float(p["minute"]["interval"]), oids(p["minute"]),
                   [int(o["oid"], 16) for o in p["minute"].get("rotate", [])]),
        "batch": (float(p["batch"]["interval"]), oids(p["batch"]) + oids(p["batch"].get("extra", {"oids": []})),
                  max(1, int(p["batch"].get("chunk", 1000))), float(p["batch"].get("pause", 0))),
        "history": (float(p["history"]["interval"]), int(p["history"]["ts_offset"]), oids(p["history"])),
    }
    # safety limit: writing is only allowed to known logger OIDs (= query, not a setting)
    bad = [f"{o:08X}" for o in prof["history"][2] if f"{o:08X}" not in LOGGER_QUERY_OIDS]
    if bad:
        raise ValueError(f"history contains OIDs that are not logger queries: {bad}")
    return prof


class Driver:
    """Talks to the inverter in the portal's cycle (subscription, heartbeat, requests from subscription.json)."""

    # pages per archive OID when backfilling (upper limit; stops as soon as nothing older arrives)
    ARCHIVE_PAGES = {"day": 400, "month": 60, "year": 15}
    # Archive at most once per local day (state in fetch_state, also applies across reconnects). It is checked hourly,
    # not in a daily cycle from connection setup: otherwise a reconnect postponed the next read by up to 48 h, and
    # a failed read was only repeated the next day.
    ARCHIVE_CHECK = 3600    # s
    ARCHIVE_FIRST = float(os.getenv("ARCHIVE_FIRST", "30"))  # s after connection setup: history + archive if due
    REPLY_TIMEOUT = 5.0     # s waiting time for a logger response
    LOGGER_TRIES = 3        # attempts per logger request if the inverter does not respond
    RETRY_PAUSE = 2.0       # s before a retry
    GAP_TRIES = 5           # attempts to fetch a gap (at least GAP_INTERVAL apart), then given up
    GAP_INTERVAL = 3000     # s, just below ARCHIVE_CHECK; also applies across reconnects
    LOGGER_PAUSE = 0.2      # s between two logger requests (always one by one: the inverter discards consecutive WRITEs)
    SERIAL_WAIT = 60.0      # s the backfill waits at most for the serial number after connection setup

    def __init__(self, writer, profile, build_frame, collector=None):
        self.w, self.p, self.build = writer, profile, build_frame
        self.collector = collector  # returns the logger responses (reading backwards page by page)
        if collector is not None:
            collector.only_expected = True  # only the Driver asks here: other logger responses are injected
        self.logger_lock = asyncio.Lock()  # never run logger requests concurrently (response counting, load on the inverter)
        self.link = collector.link if collector else LinkStats()
        self.link.subscribed = {f"{o:08X}" for o in profile["subscribe"]}

    async def _send(self, frames):
        data = b"".join(frames)
        self.w.write(data)
        await self.w.drain()

    def _reads(self, oids, kind):
        self.link.request(kind, oids)
        return [self.build(READ, o) for o in oids]

    def _query(self, oid, ts):
        """Logger query: write a timestamp to logger.*_log_ts. The Driver's only write operation."""
        if f"{oid:08X}" not in LOGGER_QUERY_OIDS:
            raise ValueError(f"writing to {oid:08X} refused: not a logger query")
        return self.build(WRITE, oid, int(ts).to_bytes(4, "big"))

    async def run(self):
        p = self.p
        # 1. subscribe like the portal: two packages, first 0x07, then 0x08
        await self._send([self.build(SUB_07, o) for o in p["subscribe"]])
        await asyncio.sleep(0.02)
        await self._send([self.build(READ_PERIODICALLY, o) for o in p["subscribe"]])
        await asyncio.sleep(0.7)
        # like the portal: serial number + net.slave_data; additionally (deviating from the portal) the
        # info values requested in rotation (name, firmware, ...) once right away instead of after minutes
        await self._send(self._reads(p["heartbeat"][1] + p["load"][1] + p["minute"][1] + p["minute"][2], "info"))
        log.info("Server mode: %d OIDs subscribed; 300 s package: %d of %d OIDs (unused ones left out), "
                 "history every %.0f s", len(p["subscribe"]), len(self._batch_oids()), len(p["batch"][1]),
                 p["history"][0])
        await asyncio.gather(
            self._every(p["heartbeat"][0], p["heartbeat"][0], self._heartbeat),
            # house consumption: own cycle, offset by half a cycle (not at the same moment as the heartbeat)
            *([self._every(p["load"][0], p["load"][0] * 1.5, self._load)] if p["load"][1] else []),
            self._every(p["minute"][0], p["minute"][0], self._minute),
            self._every(p["batch"][0], min(10, p["batch"][0]), self._batch),
            # first history in the backfill after ARCHIVE_FIRST, regularly afterwards
            self._every(p["history"][0], self.ARCHIVE_FIRST + p["history"][0], self._history),
            self._every(self.ARCHIVE_CHECK, self.ARCHIVE_FIRST, self._backfill),
            self._every(LINK_REPORT, LINK_REPORT, self._report),
        )

    async def _every(self, interval, first, job):
        await asyncio.sleep(first)
        n = 0
        while True:
            await job(n)
            n += 1
            await asyncio.sleep(interval)

    async def _report(self, n):
        if self.collector is not None:
            self.collector.report_link()

    async def _heartbeat(self, n):
        self.link.expire()
        await self._send(self._reads(self.p["heartbeat"][1], "heartbeat") + self._reads(self._live_oids(), "live"))

    async def _load(self, n):
        await self._send(self._reads(self.p["load"][1], "load"))

    def _live_oids(self):
        """Energy flow power values (subscription.json "live") that the inverter has not sent by itself within max_age:
        keeps the display fresh without reading values twice."""
        max_age, oids = self.p["live"]
        now = time.monotonic()
        return [o for o in oids if now - self.link.last_rx.get(f"{o:08X}", -1e9) > max_age]

    async def _minute(self, n):
        _, fixed, rotate = self.p["minute"]
        await self._send(self._reads(fixed + ([rotate[n % len(rotate)]] if rotate else []), "minute"))

    def _batch_oids(self):
        """OIDs of the 300 s package that the dashboard uses (the others were only read by the portal)."""
        return [o for o in self.p["batch"][1] if f"{o:08X}" in DASHBOARD]

    async def _batch(self, n):
        """Only read values that did not already arrive in this interval by themselves (subscribed) or as a response.
        In batches (chunk, pause from subscription.json): as one package the inverter discarded part of the requests."""
        max_age, _, chunk, pause = self.p["batch"]
        now = time.monotonic()
        oids = [o for o in self._batch_oids() if now - self.link.last_rx.get(f"{o:08X}", -1e9) > max_age]
        for i in range(0, len(oids), chunk):
            if i:
                await asyncio.sleep(pause)
            await self._send(self._reads(oids[i:i + chunk], "batch"))

    async def _history(self, n):
        """Regularly (instead of every 90 s like the portal): 5-minute history up to the stored state."""
        if self.collector is not None and self.collector.serial:
            await self._history_backfill(n + 1, kind="history")

    async def _backfill(self, n):
        """After connection setup: first the 5-minute history (retention in the inverter is limited), then the energy
        archive. Afterwards hourly only the archive if due (_history fetches the history hourly anyway)."""
        c = self.collector
        if c is None:
            return
        if n > 0:
            if c.serial:
                await self._archive(quiet=True)
                await self._fetch_gaps()
            return
        waited = 0.0
        while not c.serial and waited < self.SERIAL_WAIT:  # assignment and state of the stored history
            await asyncio.sleep(0.5)
            waited += 0.5
        if not c.serial:
            log.info("History and archive not fetched: serial number unknown")
            return
        await self._history_backfill(n)
        await self._archive()
        c.gaps_detect()
        await self._fetch_gaps()

    async def _fetch_gaps(self):
        """Fetch recorded gaps: at most GAP_TRIES attempts per gap, continuing from the point reached."""
        c = self.collector
        for oid_hex, t, until, tries in c.gaps_due(self.GAP_TRIES, self.GAP_INTERVAL):
            if oid_hex in HISTORY:
                kind, name, pages = "history", f"5-min {HISTORY[oid_hex]}", BACKFILL_DAYS + 3
                until = max(until or 0, wr_now_raw() - BACKFILL_DAYS * 86400)
            elif oid_hex in ARCHIVE:
                kind, name, pages = "archive", ".".join(ARCHIVE[oid_hex]), self.ARCHIVE_PAGES[ARCHIVE[oid_hex][0]]
            else:
                continue
            tries += 1
            # count before the request: a dropped connection during it also uses up an attempt
            if not c.gap_update(oid_hex, t, tries):
                continue
            async with self.logger_lock:
                got, rest = await self._read_back(oid_hex, t, pages, stop=until, kind=kind)
            c.gap_update(oid_hex, rest, tries)
            log.info("Gap %s: %d values fetched, %s", name, got, "done" if rest is None else
                     f"still incomplete (attempt {tries} of {self.GAP_TRIES}"
                     + (", given up)" if tries >= self.GAP_TRIES else ")"))
            await asyncio.sleep(self.LOGGER_PAUSE)

    async def _history_backfill(self, n, kind="backfill"):
        """Read the 5-minute history backwards, per value up to the last stored time, at most BACKFILL_DAYS
        days. New inverter: everything it still has for that time."""
        c = self.collector
        limit = wr_now_raw() - BACKFILL_DAYS * 86400
        # on the first run the state before this connection, afterwards the current one
        newest = c.history_known if n == 0 else c.history_newest()
        pages = BACKFILL_DAYS + 3  # one page = up to 288 values = 1 day
        stats = {}
        async with self.logger_lock:
            for oid_hex, key in HISTORY.items():
                since = max(limit, newest.get(key, limit))
                stats[key], rest = await self._read_back(oid_hex, history_query_ts(), pages, stop=since, kind=kind)
                if rest is not None and stats[key] and c.serial:  # without values the state stays: the next run reads everything
                    c.gap_add(oid_hex, rest, since)
                await asyncio.sleep(self.LOGGER_PAUSE)
        log.info("5-minute history %s (%s, from %s): %s", "requested" if kind == "history" else "backfilled",
                 "new inverter" if c.first_contact and n == 0 else "up to the stored state",
                 dt.datetime.fromtimestamp(limit, dt.timezone.utc).strftime("%Y-%m-%d"),
                 ", ".join(f"{k} {v}" for k, v in stats.items()))

    async def _archive(self, quiet=False):
        """Read the energy archive (day/month/year) backwards, per value up to the stored state (new inverter: all).
        At most once per local day, also across reconnects (fetch_state). quiet: hourly check, log skipping only
        at debug level."""
        c = self.collector
        if not c.serial:  # without a serial number there is no stored state: the whole archive would be read
            log.info("Archive not requested: serial number unknown")
            return
        last = c.fetch_last("archive")
        if last is not None and last.astimezone(LOCAL_TZ).date() >= dt.datetime.now(LOCAL_TZ).date():
            log.log(logging.DEBUG if quiet else logging.INFO, "Archive not requested: already read today at %s",
                    last.astimezone(LOCAL_TZ).strftime("%H:%M"))
            return
        offset, stats, newest = self.p["history"][1], {}, c.archive_newest()
        async with self.logger_lock:
            for oid_hex, (period, key) in ARCHIVE.items():
                stop = newest.get((period, key))
                got, rest = await self._read_back(
                    oid_hex, int(time.time()) + offset, self.ARCHIVE_PAGES[period], stop=stop, kind="archive")
                stats[f"{period}.{key}"] = got
                if rest is not None:
                    c.gap_add(oid_hex, rest, stop, answered=got > 0)
                await asyncio.sleep(self.LOGGER_PAUSE)
        log.info("Archive fetched: %s", ", ".join(f"{k} {v}" for k, v in stats.items()))
        if any(stats.values()):
            c.fetch_done("archive")

    async def _read_back(self, oid_hex, t, pages, stop=None, kind="archive"):
        """Read a logger OID backwards page by page: a request with time t returns values before t; the next page
        starts from the oldest value received. Ends when nothing older arrives or `stop` is reached.
        Returns (number of values received, rest): rest = None if complete, otherwise the time from which it has
        to continue because the inverter did not respond even after LOGGER_TRIES attempts. Storing happens in the
        Collector."""
        oid, got = int(oid_hex, 16), 0
        for _ in range(pages):
            for attempt in range(self.LOGGER_TRIES):
                if attempt:
                    await asyncio.sleep(self.RETRY_PAUSE)
                before = self.collector.replies.get(oid_hex, (0,))[0]
                self.link.request(kind, [oid])
                self.collector.expect(oid_hex)
                await self._send([self._query(oid, t)])
                reply = await self._wait_reply(oid_hex, before, t)
                if reply is not None and (reply[2] is None or reply[2] < t):
                    break
            # only a late response to the previous page (values from t) = this page unanswered, not "end"
            if reply is None or (reply[2] is not None and reply[2] >= t):
                log.info("Logger %s: no response (%d attempts)", oid_hex, self.LOGGER_TRIES)
                return got, t
            _, count, oldest = reply
            if not count or oldest is None:
                break
            got, t = got + count, oldest - 1
            if stop is not None and oldest <= stop:
                break
            await asyncio.sleep(self.LOGGER_PAUSE)
        return got, None

    async def _wait_reply(self, oid_hex, before, t):
        """Response to the request with time t. Only values from t = late response to the previous page (after a
        retry): keep waiting. If nothing else arrives, it is returned (_read_back then retries)."""
        deadline, late = time.monotonic() + self.REPLY_TIMEOUT, None
        while time.monotonic() < deadline:
            reply = self.collector.replies.get(oid_hex)
            if reply and reply[0] > before:
                if reply[2] is None or reply[2] < t:
                    return reply
                late = reply
            await asyncio.sleep(min(0.1, self.REPLY_TIMEOUT / 5))
        return late
