"""Local Alertmanager webhook inbox. Stores original messages on a PVC."""

import json
import os
import threading
import urllib.request
from datetime import datetime, timezone
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path

DATA = Path(os.environ.get("NOTIFICATIONS_PATH", "/data/notifications.jsonl"))
PAGE = Path(__file__).with_name("receiver.html")
RULES_URL = os.environ.get("RULES_URL", "http://taskflow-vmalert-metrics:8880/api/v1/rules")
LOCK = threading.Lock()


class Handler(BaseHTTPRequestHandler):
    def respond(self, code, payload, content_type="application/json; charset=utf-8"):
        body = payload if isinstance(payload, bytes) else json.dumps(payload, ensure_ascii=False).encode()
        self.send_response(code)
        self.send_header("Content-Type", content_type)
        self.send_header("Content-Length", str(len(body)))
        self.send_header("Cache-Control", "no-store")
        self.end_headers()
        self.wfile.write(body)

    def do_GET(self):
        path = self.path.split("?")[0]
        if path in ("/", "/rules"):
            self.respond(200, PAGE.read_bytes(), "text/html; charset=utf-8")
        elif path == "/health":
            self.respond(200, {"status": "ok"})
        elif path == "/api/notifications":
            with LOCK:
                lines = DATA.read_text(encoding="utf-8").splitlines() if DATA.exists() else []
            self.respond(200, [json.loads(line) for line in lines[-200:]])
        elif path == "/api/rules":
            try:
                with urllib.request.urlopen(RULES_URL, timeout=5) as response:
                    self.respond(200, response.read())
            except Exception as error:
                self.respond(502, {"error": str(error)})
        else:
            self.respond(404, {"error": "not found"})

    def do_POST(self):
        if self.path != "/webhook":
            self.respond(404, {"error": "not found"})
            return
        try:
            length = int(self.headers.get("Content-Length", "0"))
            if not 0 < length <= 1024 * 1024:
                self.respond(413, {"error": "invalid payload size"})
                return
            message = json.loads(self.rfile.read(length))
            if not isinstance(message, dict) or message.get("status") not in ("firing", "resolved"):
                raise ValueError("expected an Alertmanager webhook")
            if not isinstance(message.get("alerts"), list):
                raise ValueError("alerts must be a list")
        except (ValueError, UnicodeError) as error:
            self.respond(400, {"error": str(error)})
            return
        record = {"receivedAt": datetime.now(timezone.utc).isoformat(), "payload": message}
        with LOCK:
            DATA.parent.mkdir(parents=True, exist_ok=True)
            with DATA.open("a", encoding="utf-8") as stream:
                stream.write(json.dumps(record, ensure_ascii=False) + "\n")
                stream.flush()
                os.fsync(stream.fileno())
        self.respond(200, {"accepted": True})


if __name__ == "__main__":
    ThreadingHTTPServer(("0.0.0.0", 8080), Handler).serve_forever()
