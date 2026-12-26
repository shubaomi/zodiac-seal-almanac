"""Static UI adapter. No service restart or configuration write."""
from contextlib import contextmanager
from pathlib import Path
import hashlib
import http.server
import re
import shutil
import subprocess
import tarfile
import tempfile
import threading
import urllib.request

APP = "zodiac-seal-almanac"
PROD = Path("/data/prod") / APP
SOURCE = Path("/data/claude_project") / APP
RESTART = False
CACHE = ()
PREVIEW = 31984
LIVE = PROD / "zodiac-seal-almanac.html"
CWD = SOURCE
SCRIPT = PROD / "start.sh"
PORT = 8083
PROTECTED = [SCRIPT]
INITIAL = hashlib.sha256(subprocess.check_output([
    "git", "-C", str(SOURCE), "show", "bd3c5f04338870482b595147e92e7e975809b113:" + LIVE.name])).hexdigest()


def require(ok, message):
    if not ok:
        raise RuntimeError(message)


def version(path):
    return hashlib.sha256(path.read_bytes()).hexdigest()


def stage(d, sha, package, checksum):
    require(package is None and checksum is None, "use the committed single file")
    body = subprocess.check_output(["git", "-C", str(SOURCE), "show", sha + ":" + LIVE.name])
    require(10_000 < len(body) < 500_000 and b"seal-card" in body and b"<script src=" not in body,
            "unexpected standalone page")
    candidate = d / "standby"
    candidate.write_bytes(body)
    candidate.chmod(LIVE.stat().st_mode & 0o777)


def ready(port, path, build):
    http = urllib.request.build_opener(urllib.request.ProxyHandler({}))
    def get(endpoint):
        url = f"http://127.0.0.1:{port}" + endpoint
        with http.open(url, timeout=8) as response:
            require(response.status == 200 and response.url == url, "unexpected response")
            return response.read()
    body = get("/" + LIVE.name if port == PORT and port != PREVIEW else "/")
    require(body == path.read_bytes() and hashlib.sha256(body).hexdigest() == build, "HTML mismatch")


@contextmanager
def preview(path, build):
    class Quiet(http.server.SimpleHTTPRequestHandler):
        def log_message(self, *args):
            pass
        def list_directory(self, path):
            self.send_error(403)
    with tempfile.TemporaryDirectory() as tmp:
        folder = Path(tmp)
        shutil.copy2(path, folder / "index.html")
        def handler(*a, **kw):
            return Quiet(*a, directory=str(folder), **kw)
        with http.server.ThreadingHTTPServer(("127.0.0.1", PREVIEW), handler) as server:
            thread = threading.Thread(target=server.serve_forever, daemon=True)
            thread.start()
            try:
                ready(PREVIEW, path, build)
                yield
            finally:
                server.shutdown()
                thread.join()
