"""
Auto reload: when the Python files in /app change (e.g. after `git pull` or copying new files), the process
ends cleanly and Docker (restart: unless-stopped) restarts it with the new code.

Watched are rct_*.py and *.json. A hash over the file contents is compared, not the modification time: copy
tools may keep the mtime of the source file, which can therefore also be "older".
New files with a syntax error (or invalid JSON) or an error on import (e.g. NameError at module level, a missing
module because only part has been copied so far) do not trigger a restart (otherwise a crash loop). The import is
checked in a separate process so that the running logger is not affected.
"""
import asyncio
import hashlib
import json
import logging
import os
import subprocess
import sys

log = logging.getLogger("rct.reload")

APP_DIR = os.path.dirname(os.path.abspath(__file__))


def _sources(app_dir=APP_DIR):
    """Code + configuration: rct_*.py and *.json (e.g. subscription.json)."""
    return sorted(f for f in os.listdir(app_dir)
                  if (f.startswith("rct_") and f.endswith(".py")) or f.endswith(".json"))


def code_hash(app_dir=APP_DIR) -> str:
    """SHA-256 over file name + content of all sources (shown as code version in /health)."""
    h = hashlib.sha256()
    for name in _sources(app_dir):
        h.update(name.encode("utf-8"))
        with open(os.path.join(app_dir, name), "rb") as f:
            h.update(f.read())
    return h.hexdigest()[:12]


def _syntax_errors(app_dir=APP_DIR):
    errors = []
    for name in _sources(app_dir):
        path = os.path.join(app_dir, name)
        try:
            with open(path, "rb") as f:
                src = f.read()
            if name.endswith(".json"):
                json.loads(src)
            else:
                compile(src, path, "exec")
        except SyntaxError as e:
            errors.append(f"{name}:{e.lineno}: {e.msg}")
        except ValueError as e:
            errors.append(f"{name}: {e}")
    return errors


IMPORT_TIMEOUT = 60  # s for the test import (small servers can be slow)


def _import_errors(app_dir=APP_DIR):
    """Import all rct_*.py in a separate Python process -> [error message] (empty = fine)."""
    modules = [n[:-3] for n in _sources(app_dir) if n.endswith(".py")]
    try:
        r = subprocess.run([sys.executable, "-c", "import importlib, sys\nfor m in sys.argv[1:]: importlib.import_module(m)",
                            *modules], cwd=app_dir, capture_output=True, text=True, errors="replace",
                           timeout=IMPORT_TIMEOUT, env={**os.environ, "PYTHONDONTWRITEBYTECODE": "1"})
    except subprocess.TimeoutExpired:
        return [f"import took longer than {IMPORT_TIMEOUT} s"]
    if r.returncode == 0:
        return []
    lines = [ln for ln in r.stderr.strip().splitlines() if ln.strip()]
    return [lines[-1] if lines else f"import failed (exit {r.returncode})"]


async def watch(stop: asyncio.Event, running_hash: str, interval: float = 5.0, settle: float = 2.0):
    """Sets `stop` as soon as new code is in place for good that compiles and imports."""
    rejected = None
    while not stop.is_set():
        await asyncio.sleep(interval)
        try:
            new = code_hash()
            if new in (running_hash, rejected):
                continue
            # wait for copying to finish: the hash must stay stable for a moment
            await asyncio.sleep(settle)
            if code_hash() != new:
                continue
            errors = _syntax_errors()
            if errors:
                rejected = new
                log.error("New code %s has syntax errors, no restart: %s", new, "; ".join(errors))
                continue
            errors = await asyncio.to_thread(_import_errors)
            if code_hash() != new:  # copying continued during the check: next round
                continue
            if errors:
                rejected = new
                log.error("New code %s cannot be imported, no restart: %s", new, "; ".join(errors))
                continue
            log.warning("Code changed (%s -> %s), restarting …", running_hash, new)
            stop.set()
        except OSError as e:  # e.g. file briefly gone while copying
            log.debug("Reload check skipped: %s", e)
        except Exception:  # never stop silently: otherwise no update would take effect any more
            log.exception("Reload check failed, next attempt in %.0f s", interval)
