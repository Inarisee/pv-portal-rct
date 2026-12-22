"""
Daily database backup to data/backup/ (BACKUP_DIR); an external backup can pick it up from there.

- Once a day from BACKUP_HOUR o'clock local time (default 2), only once even after a restart (the day's file exists).
- Copy via `VACUUM INTO`: a consistent state while the logger keeps writing (WAL: reading does not block
  writing), compacted at the same time (no empty pages).
- First written as rct-YYYY-MM-DD.sqlite.tmp, checked with PRAGMA quick_check, then renamed: a file with the
  final name is never partial or broken.
- BACKUP_KEEP copies are kept (default 3), older ones are deleted.

Restore (README): stop the container, put the backup in place as data/rct.sqlite, delete rct.sqlite-wal and
rct.sqlite-shm, start the container.
"""
import datetime as dt
import logging
import os
import re
import sqlite3
import time

log = logging.getLogger("rct.backup")

BACKUP_HOUR = int(os.getenv("BACKUP_HOUR", "2"))
BACKUP_KEEP = max(1, int(os.getenv("BACKUP_KEEP", "3")))
NAME_RE = re.compile(r"rct-(\d{4}-\d{2}-\d{2})\.sqlite")
TMP_RE = re.compile(NAME_RE.pattern + r"\.tmp(-journal)?")


def backup_dir(db_path):
    return os.getenv("BACKUP_DIR") or os.path.join(os.path.dirname(os.path.abspath(db_path)), "backup")


def existing(folder):
    """Existing backups, oldest first: [(day, file name)]."""
    try:
        names = os.listdir(folder)
    except FileNotFoundError:
        return []
    return sorted((m.group(1), n) for n in names if (m := NAME_RE.fullmatch(n)))


def due(folder, now):
    """True if no backup has been written today (local time) since BACKUP_HOUR."""
    return now.hour >= BACKUP_HOUR and now.date().isoformat() not in {d for d, _ in existing(folder)}


def run(db_path, folder, day):
    """Write the backup for `day`, check it, delete old copies. Returns the path of the backup."""
    os.makedirs(folder, exist_ok=True)
    final = os.path.join(folder, f"rct-{day.isoformat()}.sqlite")
    tmp = final + ".tmp"
    for name in os.listdir(folder):
        if TMP_RE.fullmatch(name):
            os.remove(os.path.join(folder, name))  # leftover of an aborted run, also from earlier days
    t = time.monotonic()
    con = sqlite3.connect(f"file:{db_path}?mode=ro", uri=True, timeout=60)
    try:
        con.execute("VACUUM INTO ?", (tmp,))
    finally:
        con.close()
    check = sqlite3.connect(tmp)
    try:
        result = check.execute("PRAGMA quick_check").fetchone()[0]
    finally:
        check.close()
    if result != "ok":
        os.remove(tmp)
        raise RuntimeError(f"backup check failed: {result}")
    os.replace(tmp, final)
    removed = [n for _, n in existing(folder)[:-BACKUP_KEEP]]
    for n in removed:
        os.remove(os.path.join(folder, n))
    log.info("Backup %s written (%.1f MB, %.1f s)%s", final, os.path.getsize(final) / 1e6,
             time.monotonic() - t, f", removed: {', '.join(removed)}" if removed else "")
    return final


def run_if_due(db_path, local_tz):
    """Called regularly by the main loop (in a separate thread)."""
    folder, now = backup_dir(db_path), dt.datetime.now(local_tz)
    if due(folder, now):
        return run(db_path, folder, now.date())
    return None
