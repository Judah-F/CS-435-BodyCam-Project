"""Tiny password-protected download page for the saved event clips."""
import base64
import hmac
import html
import os
import shutil
import threading
import time
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from urllib.parse import quote, unquote

PAGE = """<!doctype html><html><head><meta charset="utf-8">
<meta name="viewport" content="width=device-width, initial-scale=1">
<title>Body cam</title>
<style>
body{{font-family:system-ui,sans-serif;max-width:800px;margin:2rem auto;padding:0 1rem}}
table{{width:100%;border-collapse:collapse}}
td,th{{padding:.5rem;border-bottom:1px solid #8884;text-align:left}}
button{{cursor:pointer}}
</style></head><body>
<h1>Body cam recordings</h1>
<p>{count} clip(s), {free} GB free on the storage.</p>
<table><tr><th>File</th><th>Size</th><th>Saved</th><th></th></tr>{rows}</table>
<form method="post" action="/delete-all" onsubmit="return confirm('Delete ALL clips?')">
<p><button>Delete all clips</button></p></form>
</body></html>"""


class DownloadServer:
    def __init__(self, directory, port, user, password):
        self.dir, self.port, self.user, self.password = directory, port, user, password
        self.httpd = None

    def _clips(self):
        out = []
        for n in os.listdir(self.dir):
            p = os.path.join(self.dir, n)
            if n.endswith(".mp4") and not n.startswith(".") and os.path.isfile(p):
                out.append((n, os.path.getsize(p), os.path.getmtime(p)))
        return sorted(out, key=lambda c: c[2], reverse=True)

    def _safe(self, name):
        name = os.path.basename(name)
        p = os.path.join(self.dir, name)
        if name.endswith(".mp4") and not name.startswith(".") and os.path.isfile(p):
            return p
        return None

    def _handler(srv):
        class Handler(BaseHTTPRequestHandler):
            def log_message(self, fmt, *args):
                print("[web]", fmt % args, flush=True)

            def _authed(self):
                h = self.headers.get("Authorization", "")
                if not h.startswith("Basic "):
                    return False
                try:
                    user, _, pw = base64.b64decode(h[6:]).decode().partition(":")
                except Exception:
                    return False
                return (hmac.compare_digest(user.encode(), srv.user.encode())
                        and hmac.compare_digest(pw.encode(), srv.password.encode()))

            def _deny(self):
                self.send_response(401)
                self.send_header("WWW-Authenticate", 'Basic realm="bodycam"')
                self.send_header("Content-Length", "0")
                self.end_headers()

            def do_GET(self):
                if not self._authed():
                    return self._deny()
                path = self.path.split("?")[0]
                if path == "/":
                    return self._index()
                if path.startswith("/dl/"):
                    return self._download(unquote(path[4:]))
                self.send_error(404)

            def do_POST(self):
                if not self._authed():
                    return self._deny()
                self.rfile.read(int(self.headers.get("Content-Length") or 0))
                path = self.path.split("?")[0]
                if path.startswith("/delete/"):
                    p = srv._safe(unquote(path[8:]))
                    if p:
                        os.remove(p)
                elif path == "/delete-all":
                    for n, _, _ in srv._clips():
                        os.remove(os.path.join(srv.dir, n))
                self.send_response(303)
                self.send_header("Location", "/")
                self.send_header("Content-Length", "0")
                self.end_headers()

            def _index(self):
                rows = []
                for n, size, mtime in srv._clips():
                    en, q = html.escape(n), quote(n)
                    rows.append(
                        f'<tr><td><a href="/dl/{q}">{en}</a></td>'
                        f"<td>{size / 1e6:.1f} MB</td>"
                        f"<td>{time.strftime('%Y-%m-%d %H:%M', time.localtime(mtime))}</td>"
                        f'<td><form method="post" action="/delete/{q}" '
                        f"onsubmit=\"return confirm('Delete this clip?')\"><button>Delete</button></form></td></tr>")
                free = shutil.disk_usage(srv.dir).free / 1e9
                body = PAGE.format(count=len(rows), free=f"{free:.1f}", rows="".join(rows)).encode()
                self.send_response(200)
                self.send_header("Content-Type", "text/html; charset=utf-8")
                self.send_header("Content-Length", str(len(body)))
                self.end_headers()
                self.wfile.write(body)

            def _download(self, name):
                p = srv._safe(name)
                if not p:
                    return self.send_error(404)
                self.send_response(200)
                self.send_header("Content-Type", "video/mp4")
                self.send_header("Content-Length", str(os.path.getsize(p)))
                self.send_header("Content-Disposition",
                                 'attachment; filename="%s"' % os.path.basename(p))
                self.end_headers()
                try:
                    with open(p, "rb") as f:
                        shutil.copyfileobj(f, self.wfile, 1 << 20)
                except (BrokenPipeError, ConnectionResetError):
                    pass

        return Handler

    def start(self):
        self.httpd = ThreadingHTTPServer(("0.0.0.0", self.port), self._handler())
        threading.Thread(target=self.httpd.serve_forever, daemon=True).start()

    def stop(self):
        if self.httpd:
            self.httpd.shutdown()
            self.httpd.server_close()
