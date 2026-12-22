"""
Test of the charts (app/web/) in a real headless browser (Edge, Chrome or Chromium), without a server and without the logger.

  python tests/web_test.py            # after changes to app/web/; exit code 0 = all OK

The checks are in tests/web_test.html and run twice, with the English and the German dashboard (?lang=en, ?lang=de).
Before that, a static check: every t('...') key in app/web/*.js has a German entry in rct-i18n.js.
Own port and own browser profile: may run alongside e2e_test.py.
"""
import http.server
import os
import re
import shutil
import subprocess
import sys
import tempfile
import threading

HERE = os.path.dirname(os.path.abspath(__file__))
WEB = os.path.join(HERE, "..", "app", "web")
TIMEOUT = 45  # s per language for starting the browser and all checks
LANGUAGES = ("en", "de")
CANDIDATES = [os.path.join(os.environ.get(base, ""), *path) for base in ("ProgramFiles(x86)", "ProgramFiles", "LOCALAPPDATA")
              for path in (("Microsoft", "Edge", "Application", "msedge.exe"), ("Google", "Chrome", "Application", "chrome.exe"))]
LINUX = ("google-chrome", "google-chrome-stable", "chromium", "chromium-browser", "microsoft-edge")
# a quoted JS string literal ('...' or "...") with escapes; group 2 is the content
STRING = r"""(['"])((?:(?!\1)[^\\]|\\.)*)\1"""
result, done = [], threading.Event()


class Handler(http.server.BaseHTTPRequestHandler):
    def do_GET(self):
        path = self.path.split("?")[0]
        if path == "/":
            file, ctype = os.path.join(HERE, "web_test.html"), "text/html; charset=utf-8"
        elif path.startswith("/web/"):
            file, ctype = os.path.join(WEB, os.path.basename(path)), "text/javascript; charset=utf-8"
        else:
            file, ctype = None, "application/json"
        if file and not os.path.isfile(file):
            return self.send_error(404)
        data = open(file, "rb").read() if file else b"{}"
        self.send_response(200)
        self.send_header("Content-Type", ctype)
        self.send_header("Content-Length", str(len(data)))
        self.end_headers()
        self.wfile.write(data)

    def do_POST(self):
        result.append(self.rfile.read(int(self.headers["Content-Length"])).decode("utf-8"))
        self.send_response(204)
        self.end_headers()
        done.set()

    def log_message(self, *args):
        pass


def missing_translations():
    """t('...') keys in app/web/*.js without a German entry in DE of rct-i18n.js, and keys that are no plain literal."""
    i18n = open(os.path.join(WEB, "rct-i18n.js"), encoding="utf-8").read()
    start = i18n.index("const DE={")
    known = {m[1] for m in re.findall(STRING + r"\s*:", i18n[start:i18n.index("\n};", start)])}
    used, bad = set(), []
    for name in sorted(os.listdir(WEB)):
        if name.endswith(".js") and name != "rct-i18n.js":
            code = open(os.path.join(WEB, name), encoding="utf-8").read()
            used |= {m[1] for m in re.findall(r"\bt\(\s*" + STRING + r"\s*[,)]", code)}
            bad += [f"{name}: t({m.group(0)[2:40]}...)" for m in re.finditer(r"\bt\(\s*(?!['\")])\S", code)]
    return sorted(used - known), bad


def run(browser, lang):
    result.clear()
    done.clear()
    server = http.server.ThreadingHTTPServer(("127.0.0.1", 0), Handler)
    threading.Thread(target=server.serve_forever, daemon=True).start()
    with tempfile.TemporaryDirectory(ignore_cleanup_errors=True) as profile:
        # Linux (e.g. Ubuntu 24.04 in CI) often allows no Chrome sandbox; not needed for the local test page
        sandbox = ["--no-sandbox"] if sys.platform.startswith("linux") else []
        process = subprocess.Popen([browser, "--headless", "--disable-gpu", "--no-first-run", "--remote-debugging-port=0",
                                    *sandbox, f"--user-data-dir={profile}", f"http://127.0.0.1:{server.server_port}/?lang={lang}"],
                                   stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
        done.wait(TIMEOUT)
        process.terminate()
        process.wait(10)
    server.shutdown()
    return result[0] if result else f"FAIL [{lang}] no response from the browser after {TIMEOUT} s"


def main():
    sys.stdout.reconfigure(encoding="utf-8")
    missing, bad = missing_translations()
    problems = [f"FAIL no German translation for t({key!r})" for key in missing] + \
               [f"FAIL key is not a plain string literal: {x}" for x in bad]
    browser = next((p for p in CANDIDATES if os.path.isfile(p)), None) or next(filter(None, map(shutil.which, LINUX)), None)
    if not browser:
        sys.exit("ABORT: neither Edge nor Chrome/Chromium found, charts not checked.")
    text = "\n".join(problems + [run(browser, lang) for lang in LANGUAGES])
    print(text)
    ok = "FAIL" not in text
    print("RESULT:", "all OK" if ok else "FAILED")
    return 0 if ok else 1


if __name__ == "__main__":
    sys.exit(main())
