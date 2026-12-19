"""İzleme motoru: yerel ve uzak düğümleri ölçer, alarm durumlarını yönetir."""

from __future__ import annotations

import json
import socket
import threading
import time
import urllib.error
import urllib.request
from collections import deque
from pathlib import Path

from .alerts import AlertDispatcher
from .checks import (
    LogWatcher,
    check_port,
    prepare_log_entries,
    process_is_running,
    running_process_names,
    threshold_severity,
)
from .collector import Collector, host_info


class RemoteError(Exception):
    """Uzak düğümden metrik alınamadı."""


def fetch_remote_metrics(url: str, token: str, timeout: float = 3.0) -> dict:
    endpoint = url.rstrip("/") + "/metrics"
    req = urllib.request.Request(
        endpoint,
        headers={
            "X-Auth-Token": token,
            "Accept": "application/json",
            "User-Agent": "sunucu-izleme-hub/1.0",
        },
    )
    try:
        with urllib.request.urlopen(req, timeout=timeout) as resp:
            raw = resp.read()
    except urllib.error.HTTPError as exc:
        if exc.code in (401, 403):
            raise RemoteError("kimlik doğrulama başarısız (token hatalı)") from None
        raise RemoteError(f"HTTP {exc.code}") from None
    except urllib.error.URLError as exc:
        reason = exc.reason
        if isinstance(reason, (TimeoutError, socket.timeout)):
            raise RemoteError("zaman aşımı") from None
        raise RemoteError(str(reason)) from None
    except (TimeoutError, socket.timeout):
        raise RemoteError("zaman aşımı") from None
    except OSError as exc:
        raise RemoteError(str(exc)) from None
    try:
        payload = json.loads(raw.decode("utf-8"))
    except (UnicodeDecodeError, json.JSONDecodeError):
        raise RemoteError("geçersiz yanıt (JSON değil)") from None
    if not isinstance(payload, dict) or not isinstance(payload.get("metrics"), dict):
        raise RemoteError("geçersiz yanıt (metrics alanı yok)")
    return payload


def _slug(text: str) -> str:
    table = str.maketrans("çğıöşüÇĞİÖŞÜ", "cgiosuCGIOSU")
    out: list[str] = []
    for ch in text.translate(table).lower():
        if ch.isalnum():
            out.append(ch)
        elif out and out[-1] != "-":
            out.append("-")
    return "".join(out).strip("-") or "node"


def _gb(value: float) -> str:
    return f"{value / (1024 ** 3):.1f}"


def _history_sample(m: dict) -> dict:
    return {
        "t": round(m["t"], 3),
        "cpu": m["cpu"]["percent"],
        "ram": m["ram"]["percent"],
        "swap": m["swap"]["percent"],
        "net_recv": m["net"]["recv_kb"],
        "net_sent": m["net"]["sent_kb"],
        "disk_read": m["disk_io"]["read_kb"],
        "disk_write": m["disk_io"]["write_kb"],
    }


class Node:
    """Tek bir izlenen cihaz (yerel veya uzak ajan)."""

    def __init__(self, node_id: str, name: str, *, remote: bool, cfg_entry: dict,
                 history_size: int, log_entries: list[dict] | None = None,
                 url: str = "", token: str = "", timeout: float = 3.0) -> None:
        self.id = node_id
        self.name = name
        self.remote = remote
        self.url = url
        self.token = token
        self.timeout = timeout
        self.collector = None if remote else Collector()
        self.watcher = None if remote else LogWatcher(log_entries or [])
        self.processes: list[dict] = cfg_entry.get("processes", [])
        self.ports: list[dict] = cfg_entry.get("ports", [])
        self.log_count: int = len(self.watcher.entries) if self.watcher else 0
        self.history: deque = deque(maxlen=history_size)
        self.latest: dict | None = None
        self.host: dict = host_info() if not remote else {"hostname": name, "platform": "uzak", "python": "?"}
        self.online: bool | None = None  # None: henüz denenmedi
        self.last_error: str | None = None
        self.last_seen: float | None = None
        self.sustain: dict[str, int] = {}
        # Son ölçümdeki süreç/port/log kontrollerinin durumu (pano için)
        self.services: list[dict] = []
        # Log dosyalarında yakalanan hata satırları (pano için)
        self.log_errors: deque = deque(maxlen=100)

    def fetch(self) -> dict:
        """Metrik yükünü döndürür: host, metrics, logs, (uzakta) running_processes."""
        if self.remote:
            payload = fetch_remote_metrics(self.url, self.token, self.timeout)
            host = payload.get("host")
            if isinstance(host, dict) and host.get("hostname"):
                self.host = host
            return payload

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
            "host": self.host,
            "metrics": metrics,
            "logs": logs,
            "log_count": len(self.watcher.entries),
        }


class MonitorEngine:
    def __init__(self, config: dict, base_dir: Path) -> None:
        self.cfg = config
        self.hostname = socket.gethostname()
        self.dispatcher = AlertDispatcher(config["alerts"], base_dir, self.hostname)
        self._lock = threading.RLock()
        self.active: dict[str, dict] = {}
        self.alert_log: deque = deque(maxlen=200)
        self._oneshot_last: dict[str, float] = {}
        self._oneshot_suppressed: dict[str, int] = {}
        self.started_at = time.time()
        self.nodes: list[Node] = self._build_nodes(config)
        self._multi = len(self.nodes) > 1

    def _build_nodes(self, cfg: dict) -> list[Node]:
        nodes: list[Node] = []
        ids: set[str] = set()

        local_name = cfg.get("local_name") or socket.gethostname()
        nodes.append(Node(
            "local", local_name, remote=False, cfg_entry=cfg,
            history_size=int(cfg["history_size"]),
            log_entries=prepare_log_entries(cfg.get("log_watch", [])),
        ))
        ids.add("local")

        for entry in cfg.get("nodes", []):
            url = entry["url"]
            name = entry.get("name") or url
            base = _slug(str(entry.get("id") or name))
            node_id = base
            counter = 2
            while node_id in ids:
                node_id = f"{base}-{counter}"
                counter += 1
            ids.add(node_id)
            if entry.get("log_watch"):
                print(f"[uyarı] '{name}' düğümündeki log_watch merkezde yok sayılır; "
                      f"uzak log dosyaları ajandaki config.json -> log_watch listesine eklenmelidir.")
            nodes.append(Node(
                node_id, name, remote=True, cfg_entry=entry,
                history_size=int(cfg["history_size"]),
                url=url, token=entry.get("token", ""),
                timeout=float(entry.get("timeout", 3.0)),
            ))
        return nodes

    def close(self) -> None:
        self.dispatcher.close()

    # ---- ana döngü adımı ----

    def tick(self) -> None:
        for node in self.nodes:
            try:
                payload = node.fetch()
            except RemoteError as exc:
                self._node_offline(node, str(exc))
                continue
            except Exception as exc:  # yerel toplama hatası vb.
                self._node_offline(node, f"ölçüm hatası: {exc}")
                continue
            self._evaluate(node, payload)

    def _node_offline(self, node: Node, reason: str) -> None:
        node.online = False
        node.last_error = reason
        title = self._title(node, "Düğüm Erişilemez")
        conditions = {
            self._key(node, "offline"): (
                "critical", title,
                f"{node.name} düğümüne ulaşılamıyor: {reason}",
            ),
        }
        # Çevrimdışıyken diğer alarmlar dondurulur (yanlış "çözüldü" üretmemek için)
        self._reconcile(node, conditions, allow_resolve=False)

    def _evaluate(self, node: Node, payload: dict) -> None:
        m = payload["metrics"]
        node.online = True
        node.last_error = None
        node.last_seen = time.time()
        if "log_count" in payload:
            try:
                node.log_count = int(payload["log_count"])
            except (TypeError, ValueError):
                pass

        th = self.cfg["thresholds"]
        sustain_n = max(1, int(th.get("sustain_samples", 1)))
        conditions: dict[str, tuple[str, str, str]] = {}
        services: list[dict] = []

        def add_threshold(local_key: str, title: str, value: float, limits: dict, detail: str) -> None:
            key = self._key(node, local_key)
            sev = threshold_severity(value, limits)
            if sev is None:
                node.sustain[key] = 0
                return
            node.sustain[key] = node.sustain.get(key, 0) + 1
            if node.sustain[key] >= sustain_n:
                limit = limits["warning"] if sev == "warning" else limits["critical"]
                msg = f"{detail} (eşik: %{limit:g})"
                if sustain_n > 1:
                    msg += f" — {node.sustain[key]} ölçüm üst üste"
                conditions[key] = (sev, self._title(node, title), msg)

        cpu, ram, swap = m["cpu"], m["ram"], m["swap"]
        add_threshold("cpu", "CPU Kullanımı", cpu["percent"], th["cpu_percent"],
                      f"CPU kullanımı %{cpu['percent']}")
        add_threshold("ram", "RAM Kullanımı", ram["percent"], th["ram_percent"],
                      f"RAM kullanımı %{ram['percent']} ({_gb(ram['used'])} / {_gb(ram['total'])} GB)")
        if swap["total"] > 0:
            add_threshold("swap", "Swap Alanı", swap["percent"], th["swap_percent"],
                          f"Swap kullanımı %{swap['percent']} ({_gb(swap['used'])} / {_gb(swap['total'])} GB)")
        for disk in m["disks"]:
            mount = disk["mountpoint"]
            add_threshold(
                f"disk:{mount}", f"Disk ({mount})", disk["percent"], th["disk_percent"],
                f"{mount} diski %{disk['percent']} dolu ({_gb(disk['used'])} / {_gb(disk['total'])} GB)",
            )

        # Çalışması gereken süreçler
        if node.processes:
            if node.remote:
                running = {str(x).lower() for x in (payload.get("running_processes") or [])}
            else:
                running = running_process_names()
            for p in node.processes:
                name = p["name"]
                key = self._key(node, f"process:{name.lower()}")
                label = p.get("friendly_name") or name
                ok = process_is_running(p, running)
                services.append({
                    "kind": "process", "label": label, "name": name, "ok": ok,
                })
                if not ok:
                    conditions[key] = (
                        "critical", self._title(node, f"Süreç: {label}"),
                        f"'{name}' süreci çalışmıyor!",
                    )

        # Dinlemesi gereken portlar (merkez makineden TCP ile denenir)
        for p in node.ports:
            host = p.get("host", "127.0.0.1")
            port = int(p["port"])
            label = p.get("name") or f"{host}:{port}"
            key = self._key(node, f"port:{host}:{port}")
            timeout = float(p.get("timeout", 2.0))
            ok = check_port(host, port, timeout=timeout)
            services.append({
                "kind": "port", "label": label, "host": host, "port": port, "ok": ok,
            })
            if not ok:
                conditions[key] = (
                    "critical", self._title(node, f"Port: {label}"),
                    f"{host}:{port} adresine bağlanılamıyor (servis çalışmıyor olabilir)",
                )

        # Log dosyası sonuçları (yerelde doğrudan, uzakta ajanın yanıtından)
        one_shots = []
        log_errors: list[dict] = []
        for res in payload.get("logs") or []:
            if not isinstance(res, dict):
                continue
            name = str(res.get("name") or "log")
            if res.get("missing") is not None:
                conditions[self._key(node, f"logfile:{name}")] = (
                    "critical", self._title(node, f"Log Dosyası: {name}"),
                    f"'{name}' log dosyasına erişilemiyor ({res['missing']})",
                )
                continue
            matches = [str(x) for x in (res.get("matches") or [])]
            if matches:
                sev = "critical" if res.get("critical", True) else "warning"
                one_shots.append((self._key(node, f"log:{name}"), sev,
                                  self._title(node, f"Log Dosyası: {name}"), name, matches))
                now_ts = time.time()
                for line in matches:
                    log_errors.append({
                        "t": now_ts, "log": name, "line": line[:500],
                        "severity": sev,
                    })

        # Log dosyalarının durumu (adlar yerelde watcher'dan, uzakta ajan yanıtından)
        if node.watcher is not None:
            log_names = [e["name"] for e in node.watcher.entries]
        else:
            log_names = [str(x) for x in (payload.get("log_names") or [])]
        missing_logs = {str(res.get("name")) for res in (payload.get("logs") or [])
                        if isinstance(res, dict) and res.get("missing") is not None}
        for log_name in log_names:
            services.append({
                "kind": "log", "label": log_name, "name": log_name,
                "ok": log_name not in missing_logs,
            })

        with self._lock:
            node.latest = m
            node.services = services
            for err in log_errors:
                node.log_errors.append(err)
            node.history.append(_history_sample(m))

        self._reconcile(node, conditions)
        self._handle_one_shots(node, one_shots)

    # ---- alarm durum makinesi ----

    @staticmethod
    def _key(node: Node, local_key: str) -> str:
        return f"{node.id}:{local_key}"

    def _title(self, node: Node, title: str) -> str:
        return f"[{node.name}] {title}" if self._multi else title

    @staticmethod
    def _event(kind: str, severity: str, key: str, title: str, message: str, t: float, node: Node) -> dict:
        return {
            "type": kind, "severity": severity, "key": key, "title": title,
            "message": message, "t": t, "node": node.name, "node_id": node.id,
        }

    def _reconcile(self, node: Node, conditions: dict[str, tuple[str, str, str]],
                   allow_resolve: bool = True) -> None:
        now = time.time()
        cooldown = int(self.cfg.get("alert_cooldown_seconds", 0))
        events: list[dict] = []

        with self._lock:
            for key, (sev, title, message) in conditions.items():
                state = self.active.get(key)
                if state is None:
                    self.active[key] = {
                        "key": key, "severity": sev, "title": title, "message": message,
                        "since": now, "last_notified": now,
                        "node": node.name, "node_id": node.id,
                    }
                    events.append(self._event("alert", sev, key, title, message, now, node))
                    continue
                changed = state["severity"] != sev
                state.update(severity=sev, title=title, message=message,
                             node=node.name, node_id=node.id)
                if changed:
                    state["last_notified"] = now
                    events.append(self._event("alert", sev, key, title, message, now, node))
                elif cooldown > 0 and now - state["last_notified"] >= cooldown:
                    state["last_notified"] = now
                    events.append(self._event("alert", sev, key, title, message + " (hatırlatma)", now, node))

            if allow_resolve:
                for key in list(self.active):
                    if key not in conditions and self.active[key].get("node_id") == node.id:
                        state = self.active.pop(key)
                        events.append(self._event(
                            "resolved", "resolved", key, state["title"],
                            f"Durum normale döndü (alarm {int(now - state['since'])} sn sürmüştü).",
                            now, node,
                        ))

            for event in events:
                self.alert_log.append(event)

        for event in events:
            self.dispatcher.dispatch(event)

    def _handle_one_shots(self, node: Node, one_shots: list) -> None:
        now = time.time()
        cooldown = int(self.cfg.get("alert_cooldown_seconds", 0))
        for key, sev, title, log_name, matches in one_shots:
            count = len(matches)
            last = self._oneshot_last.get(key)
            if last is not None and cooldown > 0 and now - last < cooldown:
                self._oneshot_suppressed[key] = self._oneshot_suppressed.get(key, 0) + count
                continue
            suppressed = self._oneshot_suppressed.pop(key, 0)
            self._oneshot_last[key] = now
            message = f"'{log_name}' dosyasında hata satırı: {matches[-1][:300]}"
            if count > 1:
                message += f" (+{count - 1} benzer satır)"
            if suppressed:
                message += f" [önceki sessiz dönemde {suppressed} satır daha]"
            event = self._event("alert", sev, key, title, message, now, node)
            with self._lock:
                self.alert_log.append(event)
            self.dispatcher.dispatch(event)

    # ---- panel API'si ----

    def _find_node(self, node_id: str | None) -> Node | None:
        if node_id:
            for node in self.nodes:
                if node.id == node_id:
                    return node
        return None

    def state(self) -> dict:
        with self._lock:
            active_list = sorted(self.active.values(),
                                 key=lambda a: (a["severity"] != "critical", a["since"]))
            nodes_out = []
            for node in self.nodes:
                nodes_out.append({
                    "id": node.id,
                    "name": node.name,
                    "remote": node.remote,
                    "url": node.url,
                    "online": node.online,
                    "last_error": node.last_error,
                    "last_seen": node.last_seen,
                    "host": node.host,
                    "metrics": node.latest,
                    "active": [dict(a) for a in active_list if a.get("node_id") == node.id],
                    "monitors": {
                        "processes": len(node.processes),
                        "ports": len(node.ports),
                        "logs": node.log_count,
                    },
                    "services": [dict(s) for s in node.services],
                    "log_errors": [dict(e) for e in list(node.log_errors)[-50:]],
                    "uptime": (time.time() - self.started_at),
                })
            return {
                "now": time.time(),
                "interval": self.cfg["interval_seconds"],
                "cooldown": self.cfg["alert_cooldown_seconds"],
                "thresholds": self.cfg["thresholds"],
                "nodes": nodes_out,
                "active": [dict(a) for a in active_list],
                "alerts": list(self.alert_log)[-60:],
            }

    def history_data(self, node_id: str | None = None) -> dict:
        node = self._find_node(node_id) or self.nodes[0]
        with self._lock:
            return {
                "node": node.id,
                "interval": self.cfg["interval_seconds"],
                "samples": list(node.history),
            }
