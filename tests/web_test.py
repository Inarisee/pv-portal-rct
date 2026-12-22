"""
Test der Diagramme (app/web/) in einem echten Browser ohne Fenster (Edge oder Chrome), ohne NAS und ohne Logger.

  python tests/web_test.py            # bei Änderungen an app/ (siehe README, Deploy); Exit-Code 0 = alles OK

Die Prüfungen stehen in tests/web_test.html. Eigener Port und eigenes Browserprofil: darf neben e2e_test.py laufen.
"""
import http.server
import os
import shutil
import subprocess
import sys
import tempfile
import threading

HERE = os.path.dirname(os.path.abspath(__file__))
WEB = os.path.join(HERE, "..", "app", "web")
TIMEOUT = 45  # s für Start des Browsers und alle Prüfungen
CANDIDATES = [os.path.join(os.environ.get(base, ""), *path) for base in ("ProgramFiles(x86)", "ProgramFiles", "LOCALAPPDATA")
              for path in (("Microsoft", "Edge", "Application", "msedge.exe"), ("Google", "Chrome", "Application", "chrome.exe"))]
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


def main():
    sys.stdout.reconfigure(encoding="utf-8")
    browser = next((p for p in CANDIDATES if os.path.isfile(p)), None) or next(
        filter(None, map(shutil.which, ("google-chrome", "chromium", "microsoft-edge"))), None)
    if not browser:
        sys.exit("ABBRUCH: weder Edge noch Chrome gefunden, Diagramme nicht geprüft.")
    server = http.server.ThreadingHTTPServer(("127.0.0.1", 0), Handler)
    threading.Thread(target=server.serve_forever, daemon=True).start()
    with tempfile.TemporaryDirectory(ignore_cleanup_errors=True) as profile:
        process = subprocess.Popen([browser, "--headless", "--disable-gpu", "--no-first-run", "--remote-debugging-port=0",
                                    f"--user-data-dir={profile}", f"http://127.0.0.1:{server.server_port}/"],
                                   stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
        done.wait(TIMEOUT)
        process.terminate()
        process.wait(10)
    text = result[0] if result else f"FEHL keine Antwort des Browsers nach {TIMEOUT} s"
    print(text)
    ok = bool(result) and "FEHL" not in text
    print("ERGEBNIS:", "alles OK" if ok else "FEHLER")
    return 0 if ok else 1


if __name__ == "__main__":
    sys.exit(main())
