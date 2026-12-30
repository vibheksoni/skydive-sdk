"""Plain-HTTP server standing in for chatgpt.com's account endpoints, so Skydive starts without a real login.

Skydive.local.exe is patched so https://chatgpt.com becomes http://127.0.0.1:80 and talks here without TLS. The few
account/usage endpoints it reads at startup are answered from the synthetic JSON templates in
skydive_sdk/server/templates/ (a file of the same name in .local/fixtures_tpl overrides one), with the local account
ids filled in. The realtime POST /realtime/sd offer is forwarded to the realtime server (skydive_sdk/server/fake.py).
Everything else gets an empty 200 so nothing blocks.
"""
import http.server
import os
import socket
import threading
import time
import urllib.request

from .. import config

USER = os.environ.get("SKYDIVE_LOCAL_USER", "user-local")
ACCOUNT = os.environ.get("SKYDIVE_LOCAL_ACCOUNT", "acct-local")
MAX_BODY = 2 << 20  # 2 MiB cap for local requests
_LOCAL_OPENER = urllib.request.build_opener(urllib.request.ProxyHandler({}))


def fixture(name):
    """One response template with the local user and account filled in."""
    with open(config.template_path(name), "rb") as f:
        data = f.read()
    return data.replace(b"{{ACCOUNT}}", ACCOUNT.encode()).replace(b"{{USER}}", USER.encode())


class AccountHandler(http.server.BaseHTTPRequestHandler):
    protocol_version = "HTTP/1.1"

    def log_message(self, *args):
        pass

    def reply(self, code, body=b"", content_type="application/json"):
        self.send_response(code)
        self.send_header("Content-Type", content_type)
        self.send_header("Content-Length", str(len(body)))
        self.end_headers()
        if body:
            self.wfile.write(body)

    def allowed(self):
        """Reject browser cross-origin and DNS-rebinding requests; only accept local loopback calls."""
        host = (self.headers.get("Host") or "").lower()
        port = self.server.server_address[1]
        valid_hosts = {f"127.0.0.1:{port}", "127.0.0.1"} if port == 80 else {f"127.0.0.1:{port}"}
        if host not in valid_hosts or self.headers.get("Origin") or self.headers.get("Sec-Fetch-Site"):
            self.close_connection = True
            self.reply(403, b'{"error":"forbidden"}')
            return False
        return True

    def request_body(self):
        raw = self.headers.get("Content-Length")
        if not raw:
            return b""
        try:
            length = int(raw)
        except ValueError:
            raise ValueError("invalid Content-Length")
        if length < 0 or length > MAX_BODY:
            raise OverflowError("request body too large")
        return self.rfile.read(length) if length else b""

    def handle_one(self):
        if not self.allowed():
            return
        path = self.path.split("?", 1)[0]
        if path == "/realtime/sd" and self.command == "POST":
            return self.forward_offer()
        try:
            self.request_body()  # drain it, so keep-alive connections stay in sync
        except ValueError:
            return self.reply(400, b'{"error":"bad Content-Length"}')
        except OverflowError:
            return self.reply(413, b'{"error":"request body too large"}')
        if path in config.FIXTURE_FILES:
            return self.send_fixture(path)
        if path == "/ces/v1/rgstr":
            return self.reply(202, b'{"status":"ok"}')
        self.reply(200, b"{}")  # never block Skydive on an unknown endpoint

    def send_fixture(self, path):
        try:
            self.reply(200, fixture(config.FIXTURE_FILES[path]))
            print("[account] 200 %s" % path, flush=True)
        except OSError as e:
            print("[account] fixture missing: %s" % e, flush=True)
            self.reply(200, b"{}")

    def forward_offer(self):
        """POST the WebRTC offer body to the realtime server and pass its answer back."""
        try:
            offer = self.request_body()
        except ValueError:
            return self.reply(400, b'{"error":"bad Content-Length"}')
        except OverflowError:
            return self.reply(413, b'{"error":"request body too large"}')
        req = urllib.request.Request(config.BASE + "offer", data=offer,
                                     headers={"Content-Type": "application/json",
                                              "X-Skydive-Token": config.token()})
        try:
            with _LOCAL_OPENER.open(req, timeout=60) as r:
                self.reply(201, r.read())
            print("[account] realtime answered locally", flush=True)
        except Exception as e:
            self.reply(502, b'{"error":"realtime failed"}')
            print("[account] realtime failed: %r" % (e,), flush=True)

    def do_GET(self):
        self.handle_one()

    def do_POST(self):
        self.handle_one()

    def do_PUT(self):
        self.handle_one()

    def do_DELETE(self):
        self.handle_one()

    def do_HEAD(self):
        self.reply(200)


class _ExclusiveHTTPServer(http.server.ThreadingHTTPServer):
    allow_reuse_address = False

    def server_bind(self):
        if hasattr(socket, "SO_EXCLUSIVEADDRUSE"):
            self.socket.setsockopt(socket.SOL_SOCKET, socket.SO_EXCLUSIVEADDRUSE, 1)
        super().server_bind()


def serve(port=80, host="127.0.0.1"):
    """Start the account server in a daemon thread; returns the server so the caller can close it."""
    srv = _ExclusiveHTTPServer((host, port), AccountHandler)
    threading.Thread(target=srv.serve_forever, daemon=True).start()
    print("[account] serving on http://%s:%d" % (host, port), flush=True)
    return srv


if __name__ == "__main__":
    server = serve()
    try:
        while True:
            time.sleep(3600)
    except KeyboardInterrupt:
        server.shutdown()
