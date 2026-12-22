"""
Security log: logins, failed attempts, lockouts, rejected connections on 8087 and 8899.

Every entry goes to the file data/security.log next to the DB (only errors go to the Docker log, see
rct_sniffer.main; if the file is not writable, the entries are in data/rct.log). The file survives a rebuild of
the container and is rotated (SECURITY_LOG_BYTES per file, SECURITY_LOG_BACKUPS old files: security.log.1 … .N).

Against flooding: at most LIMIT entries per event type and IP address per WINDOW s. Anything beyond that is
only counted and added as one summary line (with the next entry of this type or via flush()).

The IP address is the peer of the TCP connection. An X-Forwarded-For header is only logged as an addition
("XFF …") because any client can set it itself; it does not count for throttling, otherwise throttling could be
bypassed with changing values. Control characters are replaced (no forged lines or terminal commands).
"""
import logging
import logging.handlers
import os
import threading
import time

log = logging.getLogger("rct.security")

LOG_FILE = "security.log"
MAX_BYTES = int(os.getenv("SECURITY_LOG_BYTES", str(1024 * 1024)))
BACKUPS = int(os.getenv("SECURITY_LOG_BACKUPS", "4"))
LIMIT = 10       # entries per event type and IP ...
WINDOW = 60.0    # ... within WINDOW s, the rest is summarised

_lock = threading.Lock()   # calls from the main loop (8899) and the web thread (8087)
_seen = {}                 # (kind, IP) -> [window start, count in window, suppressed]
_path = None


def setup(data_dir):
    """Create the file handler (once per process). Not writable: None, entries then go to data/rct.log."""
    global _path
    if _path:
        return _path
    path = os.path.join(data_dir, LOG_FILE)
    try:
        handler = logging.handlers.RotatingFileHandler(path, maxBytes=MAX_BYTES, backupCount=BACKUPS,
                                                       encoding="utf-8")
    except OSError as e:
        log.warning("Security log %s not writable (%s): entries go to rct.log", path, e)
        return None
    handler.setFormatter(logging.Formatter("%(asctime)s %(levelname)s %(message)s"))
    log.addHandler(handler)
    _path = path
    return path


def peer_ip(writer):
    """IP address of the peer of an asyncio connection (without port), otherwise '?'."""
    try:
        return str(writer.get_extra_info("peername")[0])
    except (TypeError, IndexError):
        return "?"


def _clean(value):
    return "".join(c if c.isprintable() else "?" for c in value) if isinstance(value, str) else value


def event(kind, who, msg, *args, level=logging.WARNING):
    """Log an event: '<kind> from <who>: <msg>'. who: IP, possibly with the addition " (XFF …)"; throttled per
    (kind, IP without addition)."""
    now, ip = time.monotonic(), who.split(" ", 1)[0]
    with _lock:
        entry = _seen.get((kind, ip))
        if entry is None or now - entry[0] >= WINDOW:
            if entry and entry[2]:
                _summary(kind, ip, entry[2])
            entry = _seen[(kind, ip)] = [now, 0, 0]
        entry[1] += 1
        if entry[1] > LIMIT:
            entry[2] += 1
            return
    log.log(level, "%s from %s: " + msg, kind, _clean(who), *map(_clean, args))


def flush(force=False):
    """Write summary lines for expired windows and forget old entries (call regularly)."""
    now = time.monotonic()
    with _lock:
        done = [(k, e) for k, e in _seen.items() if force or now - e[0] >= WINDOW]
        for k, e in done:
            del _seen[k]
            if e[2]:
                _summary(k[0], k[1], e[2])


def _summary(kind, ip, count):
    log.warning("%s from %s: %d more similar entries in %.0f s summarised", kind, ip, count, WINDOW)
