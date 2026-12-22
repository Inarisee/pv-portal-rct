#!/usr/bin/env python3
"""
Minimal web server (port 8087), Python standard library only.

  /                  dashboard (static files from app/web/, data via JSON API)
  /api/...           JSON: me, latest, series, series/days, energy/daily, archive, battery, battery/usage, export
                     (logged in, own inverter only)
  POST /api/pin      change own PIN (logged in, current PIN required)
  POST /api/switch   switch to another inverter logged in in this browser (several accounts in one cookie)

Runs in its own thread with its own asyncio loop (run_in_thread), separate from receiving the inverters;
logins, failed attempts and rejections go to the security log (rct_security, data/security.log). Reads the SQLite
DB read-only (own connection per request). Only the tables pins (self-chosen PINs) and logouts (logged-out cookies)
and the files data/cookie_secret and data/own_pins.txt are written. If the main loop hangs for longer than
STALL_EXIT s, the web thread ends the process (Docker restarts it). Live values (/api/latest) come from the logger's
memory (rct_inverter.BUFFER, same process), complemented by the last stored state from the DB.
"""
import asyncio
import bisect
import gzip
import datetime as dt
import hashlib
import hmac
import json
import logging
import os
import re
import secrets
import sqlite3
import threading
import time
from urllib.parse import parse_qs, unquote

import rct_inverter
import rct_security as sec
import rct_store
from rct_inverter import LOCAL_TZ

log = logging.getLogger("rct.web")

WEB_DIR = os.path.join(os.path.dirname(os.path.abspath(__file__)), "web")
STATIC_TYPES = {".html": "text/html; charset=utf-8", ".js": "text/javascript; charset=utf-8",
                ".css": "text/css; charset=utf-8", ".json": "application/json", ".svg": "image/svg+xml",
                ".png": "image/png", ".ico": "image/x-icon"}

# security headers for every response: own scripts/data only, no embedding in other sites (clickjacking),
# no MIME sniffing, no address in the referrer. Inline styles needed (the cards set style attributes and <style>).
SECURITY_HEADERS = (
    "Content-Security-Policy: default-src 'self'; script-src 'self'; style-src 'self' 'unsafe-inline'; "
    "img-src 'self' data:; connect-src 'self'; object-src 'none'; base-uri 'none'; form-action 'self'; "
    "frame-ancestors 'none'\r\n"
    "X-Content-Type-Options: nosniff\r\n"
    "X-Frame-Options: DENY\r\n"
    "Referrer-Policy: no-referrer\r\n"
    "Permissions-Policy: camera=(), microphone=(), geolocation=()\r\n")

_db_path = None
_version = "?"
_tasks = set()         # background tasks of the web loop (keep a reference)
_alive = 0.0           # monotonic: last sign of life of the main loop (inverter reception)
ALIVE_TIMEOUT = 60     # s without a sign of life -> /health returns 503 (Docker health check: unhealthy)


def mark_alive():
    """Called regularly by the main loop (rct_sniffer.alive)."""
    global _alive
    _alive = time.monotonic()


def _query(sql, args=()):
    con = sqlite3.connect(f"file:{_db_path}?mode=ro", uri=True, timeout=5)
    try:
        return con.execute(sql, args).fetchall()
    finally:
        con.close()


def inverters():
    return _query("SELECT serial, description, firmware, first_seen, last_seen, peer FROM inverters ORDER BY serial")


def latest(serial):
    """Stored state from the DB, overridden with the values in memory (immediately, without waiting for flush)."""
    values = {k: {"value": v, "text": t, "unit": u, "ts": ts}
              for k, v, t, u, ts in _query("SELECT key, value, text, unit, ts FROM latest WHERE serial=?", (serial,))}
    values.update(rct_inverter.BUFFER.live(serial))
    return values


def _parse_day(text, default):
    try:
        return dt.date.fromisoformat(text)
    except (TypeError, ValueError):
        return default


def energy_daily(serial, first, last):
    """Daily values (kWh) per total counter; logic in rct_store (aggregated + current days from samples)."""
    con = sqlite3.connect(f"file:{_db_path}?mode=ro", uri=True, timeout=5)
    try:
        return rct_store.energy_days(con, serial, first, last)
    finally:
        con.close()


def archive_overview(serial):
    con = sqlite3.connect(f"file:{_db_path}?mode=ro", uri=True, timeout=5)
    try:
        return rct_store.archive_overview(con, serial)
    finally:
        con.close()


def battery_days(serial):
    con = sqlite3.connect(f"file:{_db_path}?mode=ro", uri=True, timeout=5)
    try:
        return rct_store.battery_days(con, serial)
    finally:
        con.close()


def soc_weeks(serial):
    con = sqlite3.connect(f"file:{_db_path}?mode=ro", uri=True, timeout=5)
    try:
        return rct_store.soc_weeks(con, serial)
    finally:
        con.close()


def export_zip(serial):
    con = sqlite3.connect(f"file:{_db_path}?mode=ro", uri=True, timeout=5)
    try:
        return rct_store.export_zip(con, serial)
    finally:
        con.close()


# derived series: sum of the parts at every point in time (last known value per part)
DERIVED_SERIES = {"pv_power": ("pv_a_power", "pv_b_power")}
SERIES_MAX = dt.timedelta(days=2)
SERIES_DAYS_MAX = 366  # days per request of /api/series/days
# gaps in `samples` (e.g. before the first connection, backfilled) are filled by the inverter's 5-minute history:
# series -> history key; grid = consumption − feed-in (like grid_power: consumption positive)
HISTORY_SERIES = {"pv_a_power": "pv_a", "pv_b_power": "pv_b", "battery_power": "battery", "soc": "soc",
                  "grid_power": ("grid_load", "grid_feed")}
HISTORY_GAP = 300_000  # ms: history value only if no one-minute value is closer
# ISO timestamp (with time zone) -> Unix ms, calculated in SQLite instead of per row in Python
_MS = "CAST(ROUND((julianday({}) - 2440587.5) * 86400000) AS INTEGER)"


def _history_parts(key):
    src = HISTORY_SERIES.get(key)
    return () if not src else src if isinstance(src, tuple) else (src,)


def _history_rows(serial, keys, start_iso, end_iso):
    """History values of all keys needed in one query: [(history key, ms, value)]."""
    parts = sorted({p for k in keys for p in _history_parts(k)})
    if not parts:
        return []
    return _query(f"SELECT key, {_MS.format('ts_utc')}, value FROM history WHERE serial=? "
                  f"AND key IN ({','.join('?' * len(parts))}) AND ts_utc >= ? AND ts_utc < ?",
                  (serial, *parts, start_iso, end_iso))


def _history_points(key, rows):
    """History values of a series as [[ms, value]] (see HISTORY_SERIES) from _history_rows."""
    parts = _history_parts(key)
    if not parts:
        return []
    by_ts = {}
    for k, ms, value in rows:
        if k in parts:
            by_ts.setdefault(ms, {})[k] = value
    out = []
    for ms, v in sorted(by_ts.items()):
        if len(v) < len(parts) or any(x is None for x in v.values()):
            continue
        out.append([ms, v[parts[0]] - abs(v[parts[1]]) if len(parts) == 2 else v[parts[0]]])
    return out


def _fill_gaps(points, extra):
    """Complement one-minute values with history values where no one-minute value is closer than HISTORY_GAP."""
    if not extra:
        return points
    times = [t for t, _ in points]
    add = []
    for t, v in extra:
        i = bisect.bisect_left(times, t)
        near = min((abs(times[j] - t) for j in (i - 1, i) if 0 <= j < len(times)), default=None)
        if near is None or near > HISTORY_GAP:
            add.append([t, v])
    return sorted(points + add) if add else points


def _parse_time(text, default):
    try:
        t = dt.datetime.fromisoformat(text.replace("Z", "+00:00"))
        return t if t.tzinfo else t.replace(tzinfo=LOCAL_TZ)
    except (AttributeError, ValueError):
        return default


def _add_pending(raw, pending, start, end):
    """Sort one-minute values from memory (key, ts, value) into raw {key: [[ms, value]]}, without duplicates."""
    lo, hi = start.timestamp() * 1000, end.timestamp() * 1000
    touched = set()
    for key, ts, value in pending:
        ms = round(dt.datetime.fromisoformat(ts).timestamp() * 1000)
        if lo <= ms < hi and value is not None:
            raw[key].append([ms, value])
            touched.add(key)
    for key in touched:
        seen, out = set(), []
        for ms, value in sorted(raw[key]):
            if ms not in seen and ms - 1 not in seen:  # same reception time from DB and memory (rounding ±1 ms)
                seen.add(ms)
                out.append([ms, value])
        raw[key] = out


def series(serial, keys, start, end):
    """Series from `samples` (one-minute values, kept for DETAIL_DAYS days), gaps from the inverter's 5-minute history
    (`history`, e.g. backfilled on first contact): {key: [[ms, value], ...]}."""
    end = min(end, start + SERIES_MAX)
    base = sorted({p for k in keys for p in DERIVED_SERIES.get(k, (k,))})
    if not base:
        return {}
    iso = lambda t: t.astimezone(dt.timezone.utc).isoformat(timespec="milliseconds")  # noqa: E731
    # one-minute values that only reach the DB with the next flush (up to FLUSH_INTERVAL): read before the DB, so that
    # a commit in between swallows nothing; values read twice are removed below.
    pending = rct_inverter.BUFFER.pending_samples(serial, base)
    # ORDER BY key, ts follows the primary key of samples (no re-sorting); sorted by time per key
    rows = _query(f"SELECT key, {_MS.format('ts')}, value FROM samples WHERE serial=? "
                  f"AND key IN ({','.join('?' * len(base))}) AND ts >= ? AND ts < ? ORDER BY key, ts",
                  (serial, *base, iso(start), iso(end)))
    raw = {k: [] for k in base}
    for key, ms, value in rows:
        raw[key].append([ms, value])
    _add_pending(raw, pending, start, end)
    hist_start = start.astimezone(dt.timezone.utc).isoformat(timespec="seconds")
    hist_end = end.astimezone(dt.timezone.utc).isoformat(timespec="seconds")
    hist = _history_rows(serial, base, hist_start, hist_end)
    for k in base:
        raw[k] = _fill_gaps(raw[k], _history_points(k, hist))
    out = {}
    for k in keys:
        parts = DERIVED_SERIES.get(k)
        if not parts:
            out[k] = raw.get(k, [])
            continue
        events = sorted((t, i, v) for i, p in enumerate(parts) for t, v in raw[p])
        last, points = [None] * len(parts), []
        for t, i, v in events:
            last[i] = v
            if all(x is not None for x in last):
                if points and points[-1][0] == t:  # same point in time: keep only the complete sum
                    points[-1][1] = sum(last)
                else:
                    points.append([t, sum(last)])
        out[k] = points
    return out


def _static(path):
    """File from app/web/ (no path escape) -> (content type, bytes) or None."""
    rel = unquote(path[len("/web/"):]) if path.startswith("/web/") else "index.html"
    full = os.path.realpath(os.path.join(WEB_DIR, rel))
    if not full.startswith(os.path.realpath(WEB_DIR) + os.sep) or not os.path.isfile(full):
        return None
    with open(full, "rb") as f:
        return STATIC_TYPES.get(os.path.splitext(full)[1].lower(), "application/octet-stream"), f.read()


# --------------------------------------------------------------------------
# Login: serial number + PIN of the inverter (access list data/allowed_serials.txt, see rct_inverter.access_list)
# --------------------------------------------------------------------------
COOKIE = "rct_session"
COOKIE_MAX_AGE = 365 * 86400
ACCOUNTS_MAX = 10            # logged-in inverters per browser (entries in the cookie)
LOGIN_FAIL_LIMIT = 60        # failed attempts per minute in total: above that each further one costs 3 s instead of 1 s
                             # (a brake, not a lockout, otherwise anyone with random numbers could lock everyone out;
                             # behind a reverse proxy all visitors look the same)
SERIAL_FAIL_LIMIT = 5        # failed attempts per serial number ...
SERIAL_FAIL_WINDOW = 900     # ... within 15 min, then this serial number is locked until the end of the window
LOGIN_FAIL_DELAY = float(os.getenv("LOGIN_FAIL_DELAY", "1"))  # s delay per failed attempt (3x above LOGIN_FAIL_LIMIT)
WEB_MAX_CONNECTIONS = int(os.getenv("WEB_MAX_CONNECTIONS", "50"))  # concurrent connections on 8087
REQUEST_TIMEOUT = float(os.getenv("WEB_REQUEST_TIMEOUT", "10"))  # s for the whole request (line, headers, body): against slow connections
SEND_TIMEOUT = float(os.getenv("WEB_SEND_TIMEOUT", "60"))  # s to fetch the response, then hard disconnect: whoever never
                                                           # reads would otherwise hold connections and memory indefinitely
MAX_HEADERS = 50
MAX_LINE = 16384             # bytes per line (request line or header)
LOGIN_FAILED = "Wrong serial number or password."  # same message for both: does not reveal which serial numbers exist
# PIN hashes deliberately cost computing time: at most two at once, otherwise a flood of logins would saturate all cores
# of the server and occupy the helper threads that the charts need too.
_hash_slots = asyncio.Semaphore(2)
_secret = b""
_fails = []                  # times of failed attempts (monotonic), all serial numbers
_serial_fails = {}           # serial number -> times of failed attempts
PIN_MIN_LEN, PIN_MAX_LEN = 6, 64
# self-chosen PINs (table pins): serial number -> (PIN hash from the approval list at the time of change, new PIN hash).
# Only valid as long as the approval list still has the same hash: if the operator sets a new PIN there,
# the self-chosen PIN is void (that is how a forgotten PIN can be reset).
_own_pins = {}
_DUMMY_HASH = f"pbkdf2_sha256${rct_inverter.PIN_ITERATIONS}${'0' * 64}"  # matches no PIN
_web_active = 0              # open connections on 8087
_HASH_RE = re.compile(r"pbkdf2_sha256\$\d+\$[0-9a-f]{64}")
OWN_PINS_FILE = "own_pins.txt"  # next to the DB: which inverters have a self-chosen PIN (without the PIN), for the operator
_own_pins_lock = threading.Lock()  # _save_own_pin runs in the thread pool, _drop_own_pin in the web loop
# logged-out cookies: signature -> expiry (Unix time, = issued + COOKIE_MAX_AGE). Logging out thus invalidates exactly
# this login on the server too (a copied cookie no longer helps afterwards); after that it expires anyway.
_logouts = {}
SECRET_FILE = "cookie_secret"   # next to the DB, not in the DB (backups), see _load_secret
# 1 = cookie over HTTPS only (attribute Secure). Only set if the dashboard is used exclusively via HTTPS (reverse
# proxy): via http://…:8087 the browser then does not accept the cookie and login fails.
COOKIE_SECURE = "; Secure" if os.getenv("COOKIE_SECURE", "0") == "1" else ""
STALL_EXIT = float(os.getenv("STALL_EXIT", "300"))  # s without a sign of life of the main loop -> end the process (0 = off)


def _load_secret(db_path):
    """Secret key for the cookie signature: file SECRET_FILE next to the DB (readable by the owner only), not in the
    DB, so that it does not end up in the backups (data/backup/); with it any cookie could be forged. A key formerly
    stored in the DB (settings) is taken over (logins stay valid) and deleted there. If the file is not writable,
    the key stays in the DB (warning)."""
    path = os.path.join(os.path.dirname(db_path) or ".", SECRET_FILE)
    try:
        with open(path, encoding="ascii") as f:
            key = bytes.fromhex(f.read().strip())
        if len(key) < 32:
            raise ValueError(f"only {len(key)} bytes")
        return key
    except FileNotFoundError:
        pass
    except (OSError, ValueError) as e:  # never sign with an empty/broken key (cookies would be forgeable)
        log.error("Cookie key %s unusable (%s): replacement in memory only, logins are valid until the "
                  "next restart. Delete the file and it will be created again.", path, e)
        return secrets.token_bytes(32)
    con = sqlite3.connect(db_path, timeout=10)
    try:
        con.execute("CREATE TABLE IF NOT EXISTS settings(key TEXT PRIMARY KEY, value TEXT)")
        row = con.execute("SELECT value FROM settings WHERE key='cookie_secret'").fetchone()
        value = row[0] if row else secrets.token_hex(32)
        try:
            fd = os.open(path, os.O_WRONLY | os.O_CREAT | os.O_EXCL, 0o600)
            with os.fdopen(fd, "w", encoding="ascii") as f:
                f.write(value + "\n")
        except OSError as e:
            log.warning("Cookie key not saved as %s (%s): stays in the DB and therefore in the backups",
                        path, e)
            if not row:
                con.execute("INSERT INTO settings VALUES('cookie_secret', ?)", (value,))
                con.commit()
            return bytes.fromhex(value)
        if row:
            con.execute("DELETE FROM settings WHERE key='cookie_secret'")
            con.commit()
            log.info("Cookie key moved from the DB to %s", path)
        return bytes.fromhex(value)
    finally:
        con.close()


def _load_own_pins(db_path):
    con = sqlite3.connect(db_path, timeout=10)
    try:
        con.execute("CREATE TABLE IF NOT EXISTS pins(serial TEXT PRIMARY KEY, base_hash TEXT, pin_hash TEXT, changed TEXT)")
        con.commit()
        return {s: (b, h, c) for s, b, h, c in con.execute("SELECT serial, base_hash, pin_hash, changed FROM pins")}
    finally:
        con.close()


def _export_own_pins():
    """Write data/own_pins.txt: per self-chosen PIN "SERIALNUMBER HASH-OF-THE-LIST-PIN TIME".
    Tells the operator which PINs in the approval list are currently overridden by a self-chosen one.
    Contains no PIN and no hash of the self-chosen PIN."""
    path = os.path.join(os.path.dirname(_db_path) or ".", OWN_PINS_FILE)
    lines = ["# Self-chosen PINs (dashboard): SERIALNUMBER  hash of the list PIN at the time of change  time (UTC)\n",
             "# Generated automatically by the logger, do not edit by hand. Contains no PIN.\n"]
    with _own_pins_lock:
        lines += [f"{s} {b} {c}\n" for s, (b, _, c) in sorted(_own_pins.items())]
        try:  # overwrite directly, not via os.replace: Windows (SMB) still reads a renamed file as old for a while
            with open(path, "w", encoding="utf-8", newline="\n") as f:
                f.writelines(lines)
        except OSError as e:
            log.warning("%s not written: %s", path, e)


def _save_own_pin(serial, base_hash, pin_hash):
    changed = dt.datetime.now(dt.timezone.utc).isoformat(timespec="seconds")
    con = sqlite3.connect(_db_path, timeout=10)
    try:
        con.execute("INSERT OR REPLACE INTO pins VALUES(?, ?, ?, ?)", (serial, base_hash, pin_hash, changed))
        con.commit()
    finally:
        con.close()
    with _own_pins_lock:
        _own_pins[serial] = (base_hash, pin_hash, changed)
    _export_own_pins()


def _drop_own_pin(serial):
    try:
        con = sqlite3.connect(_db_path, timeout=10)
        try:
            con.execute("DELETE FROM pins WHERE serial=?", (serial,))
            con.commit()
        finally:
            con.close()
    except sqlite3.Error as e:  # not valid anyway (hash does not match); next attempt on the next call
        log.warning("Self-chosen PIN for %s not deleted: %s", serial, e)
        return
    with _own_pins_lock:
        _own_pins.pop(serial, None)
    log.info("Self-chosen PIN for %s discarded: new PIN in the approval list", serial)
    _export_own_pins()


def _load_logouts(db_path):
    """Create table logouts, delete expired entries, load the rest."""
    con = sqlite3.connect(db_path, timeout=10)
    try:
        con.execute("CREATE TABLE IF NOT EXISTS logouts(sig TEXT PRIMARY KEY, expires INTEGER)")
        con.execute("DELETE FROM logouts WHERE expires < ?", (int(time.time()),))
        con.commit()
        return dict(con.execute("SELECT sig, expires FROM logouts"))
    finally:
        con.close()


def _save_logout(sig, expires):
    con = sqlite3.connect(_db_path, timeout=10)
    try:
        con.execute("INSERT OR REPLACE INTO logouts VALUES(?, ?)", (sig, expires))
        con.execute("DELETE FROM logouts WHERE expires < ?", (int(time.time()),))
        con.commit()
    finally:
        con.close()


def _sign(serial, issued, nonce, pin_hash):
    """Cookie signature over serial number, issue time, random identifier and current PIN hash: new PIN = old logins
    invalid; time and identifier make every login individually revocable, the time limits its validity."""
    return hmac.new(_secret, f"{serial.upper()}|{issued}|{nonce}|{pin_hash}".encode(), hashlib.sha256).hexdigest()[:32]


def _pin_hash(serial):
    """Valid PIN hash of the serial number or '' (not approved or without PIN = no login):
    the self-chosen PIN as long as the approval list is unchanged, otherwise the one from the approval list."""
    serial = serial.upper()
    base = (rct_inverter.access_list() or {}).get(serial, "")
    own = _own_pins.get(serial)
    if own and base and own[0] != base:  # the operator has set a new PIN: discard the self-chosen one for good
        if _HASH_RE.fullmatch(base):  # truncated = list is being written right now: not valid now, but delete nothing
            _drop_own_pin(serial)
        own = None
    return own[1] if base and own else base


def _sessions(headers):
    """Valid logins from the cookie as [(serial number, signature, issued, entry)], the active one first.
    The cookie contains one entry "SERIALNUMBER.ISSUED.ID.SIGNATURE" per logged-in inverter, separated by "~".
    Each entry is signed on its own and checked individually; it is skipped if the signature does not match, the
    PIN was changed, the inverter was removed, the entry was logged out or is older than COOKIE_MAX_AGE. The order is
    not signed: it only chooses among logins the browser has anyway."""
    now, out = int(time.time()), []
    entries = [e for name, _, value in (p.strip().partition("=") for p in headers.get("cookie", "").split(";"))
               if name == COOKIE for e in value.split("~")]
    for entry in entries[:ACCOUNTS_MAX]:
        parts = entry.split(".")
        if not entry.isascii() or len(parts) != 4 or not parts[1].isdigit():
            continue
        serial, issued, nonce, sig = parts[0], int(parts[1]), parts[2], parts[3]
        if not now - COOKIE_MAX_AGE <= issued <= now + 60 or sig in _logouts or any(s[0] == serial for s in out):
            continue
        stored = _pin_hash(serial)
        if stored and hmac.compare_digest(sig, _sign(serial, issued, nonce, stored)):
            out.append((serial, sig, issued, entry))
    return out


def _logout_request(body):
    """POST /api/logout {"serial": …} = log out this inverter, {"all": true} = all; without either the active one."""
    try:
        data = json.loads(body or b"{}")
        return str(data.get("serial") or ""), data.get("all") is True
    except (ValueError, AttributeError):
        return "", False


async def _logout(headers, body, who):
    """Log out -> new cookie with the remaining logins (the next inverter becomes active), empty cookie or None.
    Without a cookie sent along it stays untouched: a foreign site (SameSite) cannot log anyone out this way."""
    if f"{COOKIE}=" not in headers.get("cookie", ""):
        return None
    sessions = _sessions(headers)
    serial, everything = _logout_request(body)
    if not serial and sessions:
        serial = sessions[0][0]
    gone = [s for s in sessions if everything or s[0] == serial]
    for s in gone:
        await _revoke(s, who)
    return _set_cookie([s[3] for s in sessions if s not in gone])


async def _revoke(session, who):
    """Put a valid login on the list of logged-out cookies until it expires."""
    serial, sig, issued, _ = session
    _logouts[sig] = issued + COOKIE_MAX_AGE
    for k in [k for k, exp in _logouts.items() if exp < time.time()]:
        del _logouts[k]
    try:
        await asyncio.to_thread(_save_logout, sig, issued + COOKIE_MAX_AGE)
    except sqlite3.Error as e:  # still applies until the next restart (list in memory)
        log.warning("Logout for %s not saved: %s", serial, e)
    sec.event("Logout", who, "serial %s", serial, level=logging.INFO)


def _normalize_serial(text):
    return "".join(ch for ch in str(text or "") if ch.isalnum()).upper()[:32]


def _locked(serial):
    """Error message if there were too many failed attempts for this serial number, otherwise None."""
    now = time.monotonic()
    _fails[:] = [t for t in _fails if now - t < 60]
    for k in [k for k, v in _serial_fails.items() if now - v[-1] >= SERIAL_FAIL_WINDOW]:
        del _serial_fails[k]
    recent = [t for t in _serial_fails.get(serial, []) if now - t < SERIAL_FAIL_WINDOW]
    if len(recent) >= SERIAL_FAIL_LIMIT:
        return f"Too many failed attempts, please try again in {int((SERIAL_FAIL_WINDOW - (now - recent[0])) / 60) + 1} min."
    return None


async def _check_pin(serial, pin, what, who):
    """Check the PIN; a failed attempt counts towards the lockout and costs LOGIN_FAIL_DELAY. -> valid hash or ''.
    A hash is computed even without a stored PIN (unknown serial number): same response time, otherwise the time
    would reveal which serial numbers are approved.
    The attempt already counts as failed before computing (before the first await, so without a gap after _locked):
    otherwise concurrent requests would all get past the lockout before the first one finishes."""
    now = time.monotonic()
    _fails.append(now)
    _serial_fails.setdefault(serial, []).append(now)
    stored = _pin_hash(serial) if serial else ""
    async with _hash_slots:
        ok = await asyncio.to_thread(rct_inverter.check_pin, serial or "-", pin, stored or _DUMMY_HASH)
    if ok and stored and pin:
        _serial_fails.pop(serial, None)
        if now in _fails:
            _fails.remove(now)
        return stored
    sec.event(f"{what} failed", who, "serial %s", serial[:32] or "-")
    await asyncio.sleep(LOGIN_FAIL_DELAY * (3 if len(_fails) > LOGIN_FAIL_LIMIT else 1))
    return ""


def _entry(serial, pin_hash):
    """New signed cookie entry for an inverter."""
    issued, nonce = int(time.time()), secrets.token_hex(8)
    return f"{serial}.{issued}.{nonce}.{_sign(serial, issued, nonce, pin_hash)}"


def _set_cookie(entries):
    """Set-Cookie with the entries (the first is the active inverter); without entries the cookie is deleted."""
    max_age = COOKIE_MAX_AGE if entries else 0
    return f"{COOKIE}={'~'.join(entries)}; Path=/; Max-Age={max_age}; HttpOnly; SameSite=Strict{COOKIE_SECURE}"


async def _login(headers, body, who):
    """POST /api/login {"serial": …, "pin": …} -> (status, data, set-cookie). Inverters already logged in stay so,
    the new one becomes active."""
    try:
        data = json.loads(body or b"{}")
        serial, pin = _normalize_serial(data.get("serial")), str(data.get("pin") or "").strip()[:PIN_MAX_LEN]
    except (ValueError, AttributeError):
        serial, pin = "", ""
    if err := _locked(serial):
        sec.event("Login locked", who, "serial %s (too many failed attempts)", serial)
        return "429 Too Many Requests", {"error": err}, None
    stored = await _check_pin(serial, pin, "Login", who)
    if not stored:
        return "403 Forbidden", {"error": LOGIN_FAILED}, None
    row = _query("SELECT serial, description FROM inverters WHERE upper(serial)=?", (serial,))
    if not row:  # PIN correct but no data yet: only revealed after a correct PIN
        return "403 Forbidden", {"error": "Password is correct, but the inverter has not connected yet."}, None
    serial, desc = row[0]
    sessions = _sessions(headers)
    others = [s for s in sessions if s[0] != serial]
    if len(others) >= ACCOUNTS_MAX:
        return "400 Bad Request", {"error": f"At most {ACCOUNTS_MAX} accounts per browser."}, None
    for s in sessions:
        if s[0] == serial:  # logging in again replaces the previous login
            await _revoke(s, who)
    sec.event("Login", who, "serial %s", serial, level=logging.INFO)
    return "200 OK", {"serial": serial, "description": desc}, _set_cookie([_entry(serial, stored)] + [s[3] for s in others])


def _switch(sessions, body):
    """POST /api/switch {"serial": …} -> (status, data, set-cookie): make another inverter active. Only inverters with
    a valid login in the cookie can be chosen; the serial number in the request gives no access by itself."""
    try:
        serial = _normalize_serial(json.loads(body or b"{}").get("serial"))
    except (ValueError, AttributeError):
        serial = ""
    chosen = [s for s in sessions if s[0].upper() == serial]
    if not chosen:
        return "403 Forbidden", {"error": "Not logged in for this inverter."}, None
    return "200 OK", {"serial": chosen[0][0]}, _set_cookie([s[3] for s in chosen + [s for s in sessions if s not in chosen]])


async def _change_pin(sessions, body, who):
    """POST /api/pin {"serial": …, "old": …, "new": …} (logged in) -> (status, data, set-cookie). It always changes the
    PIN of the active inverter; if the page names another one (switched in a second tab), the server refuses.
    New PIN = all other logins of this inverter become invalid; this one gets a new cookie."""
    serial = sessions[0][0]
    try:
        data = json.loads(body or b"{}")
        old, new = (str(data.get(k) or "").strip() for k in ("old", "new"))
        expected = str(data.get("serial") or serial)
    except (ValueError, AttributeError):
        old, new, expected = "", "", serial
    if expected != serial:
        return "409 Conflict", {"error": "Another account has become active in the meantime. Please reload the page."}, None
    if err := _locked(serial):
        sec.event("PIN change locked", who, "serial %s (too many failed attempts)", serial)
        return "429 Too Many Requests", {"error": err}, None
    if not await _check_pin(serial, old[:PIN_MAX_LEN], "PIN change", who):
        return "403 Forbidden", {"error": "Current password is wrong."}, None
    if not PIN_MIN_LEN <= len(new) <= PIN_MAX_LEN:
        return "400 Bad Request", {"error": f"The new password must have {PIN_MIN_LEN} to {PIN_MAX_LEN} characters."}, None
    base = (rct_inverter.access_list() or {}).get(serial.upper(), "")
    async with _hash_slots:
        new_hash = await asyncio.to_thread(rct_inverter.hash_pin, serial, new)
    await asyncio.to_thread(_save_own_pin, serial.upper(), base, new_hash)
    sec.event("PIN changed", who, "serial %s", serial, level=logging.INFO)
    return "200 OK", {"ok": True}, _set_cookie([_entry(serial, new_hash)] + [s[3] for s in sessions[1:]])


async def _read_request(reader):
    """Request line, headers (lower case) and body (max. 4 KiB). Limited: MAX_HEADERS, MAX_LINE (limit of the
    StreamReader, otherwise ValueError), total time REQUEST_TIMEOUT (in _serve)."""
    line = await reader.readline()
    headers, count = {}, 0
    while True:
        h = await reader.readline()
        if h in (b"\r\n", b"\n", b""):
            break
        count += 1  # count lines, not names: headers with the same name collapse in the dict
        if count > MAX_HEADERS:
            raise ValueError("too many headers")
        name, _, value = h.decode("latin-1").partition(":")
        headers[name.strip().lower()] = value.strip()
    try:
        length = max(0, min(int(headers.get("content-length", "0") or 0), 4096))
    except ValueError:
        length = 0
    body = await reader.readexactly(length) if length else b""
    parts = line.decode("latin-1").split()
    return (parts[0] if parts else "GET"), (parts[1] if len(parts) >= 2 else "/"), headers, body


def _json(data, status="200 OK"):
    return status, "application/json", json.dumps(data, default=str, separators=(",", ":"))


# compressed (gzip) from GZIP_MIN bytes if the browser accepts it: the balance of a day is ~250 KiB JSON,
# ~70 KiB compressed (noticeable on a phone). Level GZIP_LEVEL: hardly worse than 6, but much faster.
GZIP_MIN = 4096
GZIP_LEVEL = 3
GZIP_TYPES = ("application/json", "text/", "image/svg+xml")


def series_days(serial, first, last):
    """Days (YYYY-MM-DD, local time) from first to last for which a daily history (balance) exists. Checked per day
    is whether a grid power value exists (one-minute value, 5-minute history or still in memory): short lookups via
    the primary keys instead of a search through all one-minute values."""
    midnight = lambda d: dt.datetime.combine(d, dt.time(), LOCAL_TZ).astimezone(dt.timezone.utc)  # noqa: E731
    pending = {dt.datetime.fromisoformat(ts).astimezone(LOCAL_TZ).date()
               for _, ts, _ in rct_inverter.BUFFER.pending_samples(serial, ["grid_power"])}
    out = []
    con = sqlite3.connect(f"file:{_db_path}?mode=ro", uri=True, timeout=5)
    try:
        for i in range((last - first).days + 1):
            day = first + dt.timedelta(days=i)
            lo, hi = (midnight(d).isoformat(timespec="seconds")[:19] for d in (day, day + dt.timedelta(days=1)))
            if day in pending or con.execute(
                    "SELECT EXISTS(SELECT 1 FROM samples WHERE serial=? AND key='grid_power' AND ts >= ? AND ts < ?) "
                    "OR EXISTS(SELECT 1 FROM history WHERE serial=? AND key='grid_load' AND ts_utc >= ? AND ts_utc < ?)",
                    (serial, lo, hi, serial, lo, hi)).fetchone()[0]:
                out.append(day.isoformat())
    finally:
        con.close()
    return out


async def _route(method, path, qp, headers, body, who="?"):
    """-> (status, content type, body[, set-cookie]). Data APIs only when logged in, serial number from the cookie.
    who: IP address of the peer (for the security log)."""
    if path == "/health":
        if time.monotonic() - _alive > ALIVE_TIMEOUT:
            return "503 Service Unavailable", "text/plain", f"stalled {_version}"
        return "200 OK", "text/plain", f"ok {_version}"
    if path == "/" or path.startswith("/web/"):
        found = _static(path)
        return ("200 OK", *found) if found else ("404 Not Found", "text/plain", "not found")
    if path == "/api/login" and method == "POST":
        # JSON only: a form on a foreign site cannot send that, and so cannot slip in a login either
        if headers.get("content-type", "").split(";")[0].strip().lower() != "application/json":
            return _json({"error": "application/json only"}, "415 Unsupported Media Type")
        status, data, cookie = await _login(headers, body, who)
        return (*_json(data, status), cookie)
    if path == "/api/logout" and method == "POST":
        return (*_json({"ok": True}), await _logout(headers, body, who))
    sessions = _sessions(headers)
    serial = sessions[0][0] if sessions else None  # active inverter
    if not path.startswith("/api/"):
        return "404 Not Found", "text/plain", "not found"
    if not serial:
        if f"{COOKIE}=" in headers.get("cookie", ""):  # cookie present but invalid: PIN changed, inverter removed or forged
            sec.event("Invalid cookie", who, "%s", path[:100], level=logging.INFO)  # shortened: long URLs would flood the log
        return _json({"error": "not logged in"}, "401 Unauthorized")
    if path == "/api/pin" and method == "POST":
        status, data, cookie = await _change_pin(sessions, body, who)
        return (*_json(data, status), cookie)
    if path == "/api/switch" and method == "POST":
        status, data, cookie = _switch(sessions, body)
        return (*_json(data, status), cookie)
    if path == "/api/me":
        cols = ("serial", "description", "firmware", "first_seen", "last_seen")
        rows = {r[0]: dict(zip(cols, r[:5])) for r in inverters()}
        if serial not in rows:
            return _json({})
        accounts = [{"serial": s, "description": rows[s]["description"]} for s in sorted(x[0] for x in sessions) if s in rows]
        return _json({**rows[serial], "accounts": accounts})
    if path == "/api/latest":
        return _json(latest(serial))
    # database queries of the charts in a helper thread: the web loop keeps serving in the meantime
    # (e.g. the live values every second), several charts load in parallel.
    if path == "/api/series":
        end = _parse_time(qp.get("to"), dt.datetime.now(dt.timezone.utc))
        start = _parse_time(qp.get("from"), end - dt.timedelta(days=1))
        keys = [k for k in qp.get("keys", "").split(",") if k]
        return await asyncio.to_thread(lambda: _json(series(serial, keys, start, end)))
    if path == "/api/series/days":
        today = dt.datetime.now(LOCAL_TZ).date()
        last = min(_parse_day(qp.get("to"), today), today)
        first = max(_parse_day(qp.get("from"), last - dt.timedelta(days=30)), last - dt.timedelta(days=SERIES_DAYS_MAX))
        return await asyncio.to_thread(lambda: _json(series_days(serial, first, last)))
    if path == "/api/energy/daily":
        today = dt.datetime.now(LOCAL_TZ).date()
        last = min(_parse_day(qp.get("to"), today), today)
        first = max(_parse_day(qp.get("from"), last - dt.timedelta(days=6)), last - dt.timedelta(days=3660))
        return await asyncio.to_thread(lambda: _json(energy_daily(serial, first, last)))
    if path == "/api/archive":
        return await asyncio.to_thread(lambda: _json(archive_overview(serial)))
    if path == "/api/battery":
        return await asyncio.to_thread(lambda: _json(battery_days(serial)))
    if path == "/api/battery/usage":
        return await asyncio.to_thread(lambda: _json(soc_weeks(serial)))
    if path == "/api/export":
        return "200 OK", "application/zip", await asyncio.to_thread(export_zip, serial)
    return "404 Not Found", "text/plain", "not found"


async def _handle(reader, writer):
    """One connection on 8087; closed immediately above WEB_MAX_CONNECTIONS."""
    global _web_active
    ip = sec.peer_ip(writer)
    if _web_active >= WEB_MAX_CONNECTIONS:
        sec.event("Connection rejected (8087)", ip, "already %d open (WEB_MAX_CONNECTIONS)", _web_active)
        writer.close()
        return
    _web_active += 1
    try:
        await _serve(reader, writer, ip)
    finally:
        _web_active -= 1


async def _serve(reader, writer, ip):
    try:
        method, target, headers, body = await asyncio.wait_for(_read_request(reader), REQUEST_TIMEOUT)
        path, _, qs = target.partition("?")
        qp = {k: v[0] for k, v in parse_qs(qs).items()}
        # addition only (any client can set it itself). Last entry: a proxy appends the address of its peer; whatever is
        # before it came from the client and could otherwise push it out of the log
        xff = headers.get("x-forwarded-for", "").rsplit(",", 1)[-1].strip()
        who = f"{ip} (XFF {xff[:64]})" if xff else ip
        try:
            status, ctype, content, *cookie = await _route(method, path, qp, headers, body, who)
        except OverflowError:  # date outside the representable range, e.g. year 9999
            status, ctype, content, *cookie = _json({"error": "invalid time range"}, "400 Bad Request")
        # data responses name the inverter they come from: that way a tab notices a switch in another tab
        active = _sessions(headers) if method == "GET" and path.startswith("/api/") and status.startswith("200") else []
        data = content if isinstance(content, bytes) else content.encode("utf-8")
        extra = f"Set-Cookie: {cookie[0]}\r\n" if cookie and cookie[0] else ""
        if active:
            extra += f"X-RCT-Serial: {active[0][0]}\r\n"
        if status.startswith("200") and not path.startswith("/api/") and path != "/health":
            # page/scripts: ETag, so that the browser does not reload unchanged files every time (304)
            etag = '"' + hashlib.sha256(data).hexdigest()[:20] + '"'
            extra += f"ETag: {etag}\r\n"
            if headers.get("if-none-match") == etag:
                status, data = "304 Not Modified", b""
        if (len(data) >= GZIP_MIN and "gzip" in headers.get("accept-encoding", "")
                and ctype.startswith(GZIP_TYPES)):
            data = await asyncio.to_thread(gzip.compress, data, GZIP_LEVEL)
            extra += "Content-Encoding: gzip\r\nVary: Accept-Encoding\r\n"
        # do not store measurement data on the browser's disk (someone else's device, after logging out)
        cache = "no-store" if path.startswith("/api/") else "no-cache"
        writer.write(f"HTTP/1.1 {status}\r\nContent-Type: {ctype}\r\nContent-Length: {len(data)}\r\n"
                     f"Cache-Control: {cache}\r\n{SECURITY_HEADERS}{extra}Connection: close\r\n\r\n".encode() + data)
        await asyncio.wait_for(writer.drain(), SEND_TIMEOUT)
    except ValueError as e:  # line too long or too many headers: not a normal browser
        sec.event("Request discarded (8087)", ip, "%s", str(e)[:80] or "invalid")
    except (asyncio.TimeoutError, asyncio.IncompleteReadError, ConnectionError):
        pass  # too slow or aborted (also browsers with connections opened in advance): close without a response
    except Exception:
        log.exception("Web request failed")
    finally:
        await _close(writer)


async def _close(writer):
    """Send the rest of the response and close; if the peer does not fetch it, disconnect hard after SEND_TIMEOUT."""
    writer.close()
    try:
        await asyncio.wait_for(writer.wait_closed(), SEND_TIMEOUT)
    except (asyncio.TimeoutError, OSError):
        writer.transport.abort()


async def _stall_watch(interval=15):
    """If the main loop (inverter reception) hangs for longer than STALL_EXIT s, end the process: Docker does not restart
    a container that is merely reported "unhealthy", but restart: unless-stopped does restart an exited one."""
    while True:
        await asyncio.sleep(interval)
        stalled = time.monotonic() - _alive
        if STALL_EXIT and stalled > STALL_EXIT:
            log.critical("Main loop without a sign of life for %.0f s: ending the process (Docker restarts it)", stalled)
            os._exit(1)  # handlers write each entry immediately; no logging.shutdown (could hang on a lock)


async def start(db_path, host, port, version="?"):
    global _db_path, _version, _secret
    _db_path, _version = db_path, version
    _secret = _load_secret(db_path)
    _own_pins.update(_load_own_pins(db_path))
    _logouts.update(_load_logouts(db_path))
    for serial in list(_own_pins):
        _pin_hash(serial)  # discard outdated ones right away (approval list has a new PIN in the meantime)
    _export_own_pins()
    server = await asyncio.start_server(_handle, host, port, limit=MAX_LINE)
    _tasks.add(asyncio.create_task(_stall_watch()))
    log.info("Dashboard at http://%s:%d/", host, port)
    return server


def run_in_thread(db_path, host, port, version="?"):
    """Start the dashboard in its own thread with its own event loop; returns a stop function.

    Separate from the main loop, so that DB queries of the dashboard (synchronous, sometimes tens of ms) never delay
    receiving the inverters. Start errors (e.g. port in use) are raised in the caller.
    """
    loop = asyncio.new_event_loop()
    started, result = threading.Event(), {}

    def runner():
        asyncio.set_event_loop(loop)
        try:
            result["server"] = loop.run_until_complete(start(db_path, host, port, version))
        except BaseException as e:  # noqa: BLE001 – pass on to the caller
            result["error"] = e
            started.set()
            loop.close()
            return
        started.set()
        loop.run_forever()
        result["server"].close()
        loop.run_until_complete(result["server"].wait_closed())
        # end background tasks (_stall_watch), otherwise asyncio reports "Task was destroyed but it is pending" on close
        for task in _tasks:
            task.cancel()
        loop.run_until_complete(asyncio.gather(*_tasks, return_exceptions=True))
        loop.close()

    thread = threading.Thread(target=runner, name="web", daemon=True)
    thread.start()
    started.wait(30)
    if "error" in result:
        raise result["error"]

    def stop():
        if not loop.is_closed():
            loop.call_soon_threadsafe(loop.stop)
        thread.join(5)
    return stop
