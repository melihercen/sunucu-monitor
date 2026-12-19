"""Uzak düğüm ajanı: /metrics ucundan sistem metriklerini sunar.

Hedef cihazda `python monitor.py --agent` ile çalıştırılır.
"""

from __future__ import annotations

import hmac
import json
import threading
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer

from .checks import LogWatcher, prepare_log_entries, running_process_names
from .collector import Collector, host_info

JSON_CT = "application/json; charset=utf-8"


class AgentServer:
    def __init__(self, cfg: dict, host: str = "0.0.0.0", port: int = 9100, token: str = "") -> None:
        self.host = host
        self.port = port
        self.token = token
        self.collector = Collector()
        self.watcher = LogWatcher(prepare_log_entries(cfg.get("log_watch", [])))
        self.host_info = host_info()
        self._lock = threading.Lock()
        self.httpd: ThreadingHTTPServer | None = None

    def snapshot(self) -> dict:
        with self._lock:
            metrics = self.collector.collect()
            logs = []
            for res in self.watcher.poll():
                entry = res["entry"]
                logs.append({
                    "name": entry["name"],
                    "matches": res.get("matches") or [],
                    "missing": res.get("missing"),
                    "critical": bool(entry.get("critical", True)),
                })
            return {
                "host": self.host_info,
                "metrics": metrics,
                "running_processes": sorted(running_process_names()),
                "logs": logs,
                "log_count": len(self.watcher.entries),
                "log_names": [e["name"] for e in self.watcher.entries],
            }

    def start(self) -> None:
        server = self

        class Handler(BaseHTTPRequestHandler):
            def log_message(self, fmt, *args):  # sessiz
                pass

            def _send(self, code: int, body) -> None:
                data = body if isinstance(body, bytes) else json.dumps(body, ensure_ascii=False).encode("utf-8")
                self.send_response(code)
                self.send_header("Content-Type", JSON_CT)
                self.send_header("Content-Length", str(len(data)))
                self.send_header("Cache-Control", "no-store")
                self.end_headers()
                self.wfile.write(data)

            def _authorized(self) -> bool:
                got = self.headers.get("X-Auth-Token", "")
                if not got:
                    auth = self.headers.get("Authorization", "")
                    if auth.lower().startswith("bearer "):
                        got = auth[7:].strip()
                return bool(got) and hmac.compare_digest(got, server.token)

            def do_GET(self):
                path = self.path.split("?", 1)[0]
                try:
                    if path == "/health":
                        self._send(200, {"status": "ok"})
                    elif path == "/metrics":
                        if not self._authorized():
                            self._send(401, {"error": "yetkisiz: gecerli X-Auth-Token basligi gerekli"})
                        else:
                            self._send(200, server.snapshot())
                    else:
                        self._send(404, {"error": "bulunamadi"})
                except (BrokenPipeError, ConnectionResetError):
                    pass
                except Exception as exc:  # pragma: no cover
                    try:
                        self._send(500, {"error": str(exc)})
                    except Exception:
                        pass

        self.httpd = ThreadingHTTPServer((self.host, self.port), Handler)
        self.httpd.daemon_threads = True
        threading.Thread(target=self.httpd.serve_forever, name="agent", daemon=True).start()

    def stop(self) -> None:
        if self.httpd:
            self.httpd.shutdown()
            self.httpd.server_close()
