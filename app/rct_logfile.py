"""
Application log as a file: data/rct.log next to the DB (survives a rebuild of the container).

The file gets everything from LOG_LEVEL up (default: info, warnings, errors), the Docker log (stdout) only
errors (rct_sniffer.main). Exception: the security log (rct.security) has its own file data/security.log and
only appears here if that one is not writable.
Individual web requests and the inverter's heartbeat responses are not logged anywhere.

Size is limited:
- Rotation: APP_LOG_BYTES per file, APP_LOG_BACKUPS old files (rct.log.1 … .N), together at most
  (APP_LOG_BACKUPS + 1) × APP_LOG_BYTES (default 5 MB).
- Throttling, so that a repeating error does not rotate out the older history: per message type
  (logger + text without values) at most LIMIT entries per WINDOW s; the rest is counted and added as one summary
  line (with the next entry of this type after the window has expired, or via summarize()).
  A traceback only appears with the first entry of a type per window; afterwards only the message.
"""
import logging
import logging.handlers
import os
import time

LOG_FILE = "rct.log"
MAX_BYTES = int(os.getenv("APP_LOG_BYTES", str(1024 * 1024)))
BACKUPS = int(os.getenv("APP_LOG_BACKUPS", "4"))
LIMIT = int(os.getenv("APP_LOG_LIMIT", "10"))   # entries per message type ...
WINDOW = 3600.0                                   # ... within WINDOW s, the rest is summarised

_path = None
_handler = None


class _Filter(logging.Filter):
    """Leave out the security log as long as it has its own file."""

    def __init__(self, security_separate=True):
        super().__init__()
        self.security_separate = security_separate

    def filter(self, record):
        return not (self.security_separate and
                    (record.name == "rct.security" or record.name.startswith("rct.security.")))


class _Handler(logging.handlers.RotatingFileHandler):
    """Rotating file with throttling per message type. emit() runs under the handler lock (logging)."""

    def __init__(self, *args, **kwargs):
        super().__init__(*args, **kwargs)
        self.seen = {}  # (logger, text) -> [window start, count in window, suppressed, level]

    def emit(self, record):
        now = time.monotonic()
        key = (record.name, str(record.msg))
        entry = self.seen.get(key)
        if entry is None or now - entry[0] >= WINDOW:
            if entry and entry[2]:
                self._summary(key, entry)
            entry = self.seen[key] = [now, 0, 0, record.levelno]
        entry[1] += 1
        if entry[1] > LIMIT:
            entry[2] += 1
            entry[3] = max(entry[3], record.levelno)
            return
        if entry[1] > 1 and record.exc_info:
            record = logging.makeLogRecord({**record.__dict__, "exc_info": None, "exc_text": None})
        super().emit(record)

    def _summary(self, key, entry):
        super().emit(logging.makeLogRecord(dict(
            name=key[0], levelno=entry[3], levelname=logging.getLevelName(entry[3]),
            msg="%d more entries of type \"%s\" in %.0f min summarised",
            args=(entry[2], key[1][:120], WINDOW / 60))))

    def summarize(self, force=False):
        """Write summary lines for expired windows and forget old entries."""
        now = time.monotonic()
        self.acquire()
        try:
            for key, entry in [(k, e) for k, e in self.seen.items() if force or now - e[0] >= WINDOW]:
                del self.seen[key]
                if entry[2]:
                    self._summary(key, entry)
        finally:
            self.release()


def summarize(force=False):
    """Call regularly (main loop), so that summary lines of messages without a successor appear too."""
    if _handler is not None:
        _handler.summarize(force)


def setup(data_dir, security_separate=True):
    """Create the file handler on the root logger (once per process). Not writable: None, then the Docker log
    has to get everything. security_separate=False: security.log is missing, events go here too."""
    global _path, _handler
    if _path:
        return _path
    path = os.path.join(data_dir, LOG_FILE)
    try:
        handler = _Handler(path, maxBytes=MAX_BYTES, backupCount=BACKUPS, encoding="utf-8")
    except OSError as e:
        logging.getLogger("rct").warning("Application log %s not writable (%s): Docker log only",
                                         path, e)
        return None
    handler.setFormatter(logging.Formatter("%(asctime)s %(levelname)s %(message)s"))
    handler.addFilter(_Filter(security_separate))
    logging.getLogger().addHandler(handler)
    _path, _handler = path, handler
    return path
