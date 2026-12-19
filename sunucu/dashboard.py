"""Gömülü web panosu (harici bağımlılık yok)."""

from __future__ import annotations

import json
import threading
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from urllib.parse import parse_qs, urlsplit

STATIC_DIR = Path(__file__).parent / "static"
JSON_CT = "application/json; charset=utf-8"


def _json_bytes(obj) -> bytes:
    return json.dumps(obj, ensure_ascii=False).encode("utf-8")


def make_handler(engine):
    class Handler(BaseHTTPRequestHandler):
        def log_message(self, fmt, *args):  # sessiz
            pass

        def _send(self, code: int, body: bytes, ctype: str) -> None:
            self.send_response(code)
            self.send_header("Content-Type", ctype)
            self.send_header("Content-Length", str(len(body)))
            self.send_header("Cache-Control", "no-store")
            self.end_headers()
            self.wfile.write(body)

        def do_GET(self):
            parsed = urlsplit(self.path)
            path = parsed.path
            query = parse_qs(parsed.query)
            try:
                if path in ("/", "/index.html"):
                    html = (STATIC_DIR / "dashboard.html").read_bytes()
                    self._send(200, html, "text/html; charset=utf-8")
                elif path == "/api/state":
                    self._send(200, _json_bytes(engine.state()), JSON_CT)
                elif path == "/api/history":
                    node_id = (query.get("node") or [None])[0]
                    self._send(200, _json_bytes(engine.history_data(node_id)), JSON_CT)
                else:
                    self._send(404, b'{"error": "bulunamadi"}', JSON_CT)
            except (BrokenPipeError, ConnectionResetError):
                pass
            except Exception as exc:  # pragma: no cover
                try:
                    self._send(500, _json_bytes({"error": str(exc)}), JSON_CT)
                except Exception:
                    pass

    return Handler


class DashboardServer:
    def __init__(self, engine, host: str = "127.0.0.1", port: int = 8765) -> None:
        self.engine = engine
        self.host = host
        self.port = port
        self.httpd: ThreadingHTTPServer | None = None
        self._thread: threading.Thread | None = None

    def start(self) -> None:
        self.httpd = ThreadingHTTPServer((self.host, self.port), make_handler(self.engine))
        self.httpd.daemon_threads = True
        self._thread = threading.Thread(target=self.httpd.serve_forever, name="dashboard", daemon=True)
        self._thread.start()

    def stop(self) -> None:
        if self.httpd:
            self.httpd.shutdown()
            self.httpd.server_close()
