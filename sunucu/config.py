"""Yapılandırma yükleme ve doğrulama."""

from __future__ import annotations

import copy
import json
from pathlib import Path

DEFAULT_CONFIG: dict = {
    "interval_seconds": 5,
    "history_size": 720,
    "history_retention_days": 7,
    "alert_cooldown_seconds": 900,
    "dashboard": {
        "enabled": True,
        "host": "127.0.0.1",
        "port": 8765,
    },
    "thresholds": {
        "sustain_samples": 3,
        "cpu_percent": {"warning": 75, "critical": 90},
        "ram_percent": {"warning": 80, "critical": 92},
        "swap_percent": {"warning": 60, "critical": 85},
        "disk_percent": {"warning": 85, "critical": 95},
    },
    "local_name": "",
    "nodes": [],
    "agent": {
        "host": "0.0.0.0",
        "port": 9100,
        "token": "",
    },
    "processes": [],
    "ports": [],
    "urls": [],
    "log_watch": [],
    "maintenance": [],
    "alerts": {
        "console": True,
        "sound": True,
        "log_file": "alerts.jsonl",
        "webhook": {
            "enabled": False,
            "type": "generic",
            "url": "",
            "bot_token": "",
            "chat_id": "",
        },
    },
}


def _merge(base: dict, override: dict) -> dict:
    out = copy.deepcopy(base)
    for key, value in override.items():
        if isinstance(value, dict) and isinstance(out.get(key), dict):
            out[key] = _merge(out[key], value)
        else:
            out[key] = copy.deepcopy(value)
    return out


def _limits(raw: dict, default: dict) -> dict:
    try:
        warning = float(raw.get("warning", default["warning"]))
        critical = float(raw.get("critical", default["critical"]))
    except (TypeError, ValueError, AttributeError):
        return copy.deepcopy(default)
    if critical < warning:
        warning, critical = critical, warning
    return {"warning": warning, "critical": critical}


def _hhmm_to_min(value) -> int | None:
    try:
        hh, mm = str(value).strip().split(":")
        hh, mm = int(hh), int(mm)
    except (ValueError, AttributeError):
        return None
    if not (0 <= hh <= 23 and 0 <= mm <= 59):
        return None
    return hh * 60 + mm


def _normalize(cfg: dict) -> dict:
    try:
        cfg["interval_seconds"] = max(1, int(cfg.get("interval_seconds", 5)))
    except (TypeError, ValueError):
        cfg["interval_seconds"] = 5
    try:
        cfg["history_size"] = max(10, int(cfg.get("history_size", 720)))
    except (TypeError, ValueError):
        cfg["history_size"] = 720
    try:
        cfg["alert_cooldown_seconds"] = max(0, int(cfg.get("alert_cooldown_seconds", 900)))
    except (TypeError, ValueError):
        cfg["alert_cooldown_seconds"] = 900
    try:
        cfg["history_retention_days"] = max(0.1, float(cfg.get("history_retention_days", 7)))
    except (TypeError, ValueError):
        cfg["history_retention_days"] = 7.0

    th = cfg.setdefault("thresholds", {})
    defaults = DEFAULT_CONFIG["thresholds"]
    try:
        th["sustain_samples"] = max(1, int(th.get("sustain_samples", 1)))
    except (TypeError, ValueError):
        th["sustain_samples"] = 1
    for key in ("cpu_percent", "ram_percent", "swap_percent", "disk_percent"):
        th[key] = _limits(th.get(key, {}), defaults[key])

    dash = cfg.setdefault("dashboard", {})
    try:
        dash["port"] = int(dash.get("port", 8765))
    except (TypeError, ValueError):
        dash["port"] = 8765

    for key in ("processes", "ports", "urls", "log_watch", "maintenance"):
        if not isinstance(cfg.get(key), list):
            cfg[key] = []
    cfg["processes"] = [p for p in cfg["processes"] if isinstance(p, dict) and p.get("name")]
    cfg["ports"] = [p for p in cfg["ports"] if isinstance(p, dict) and p.get("port")]
    cfg["urls"] = [u for u in cfg["urls"] if isinstance(u, dict) and u.get("url")]
    cfg["log_watch"] = [e for e in cfg["log_watch"] if isinstance(e, dict) and e.get("path")]

    # Bakım pencereleri: {"name", "node": "*" veya düğüm id'si, "start": "02:00", "end": "03:00", "days": [...]}
    maintenance = []
    for entry in cfg["maintenance"]:
        if not isinstance(entry, dict):
            continue
        start, end = _hhmm_to_min(entry.get("start")), _hhmm_to_min(entry.get("end"))
        if start is None or end is None or start == end:
            continue
        days = entry.get("days")
        if isinstance(days, list):
            try:
                days = sorted({int(d) % 7 for d in days})
            except (TypeError, ValueError):
                days = []
        else:
            days = []
        maintenance.append({
            "name": str(entry.get("name") or "Bakım"),
            "node": str(entry.get("node") or "*"),
            "start": start,
            "end": end,
            "days": days,
        })
    cfg["maintenance"] = maintenance

    # Uzak düğümler
    nodes = cfg.get("nodes")
    if not isinstance(nodes, list):
        nodes = []
    clean_nodes = []
    for entry in nodes:
        if not isinstance(entry, dict) or not entry.get("url"):
            continue
        item = dict(entry)
        item["url"] = str(item["url"])
        item.setdefault("name", item["url"])
        item["token"] = str(item.get("token", "") or "")
        try:
            item["timeout"] = max(0.5, float(item.get("timeout", 3.0)))
        except (TypeError, ValueError):
            item["timeout"] = 3.0
        item["processes"] = [p for p in (item.get("processes") or [])
                             if isinstance(p, dict) and p.get("name")]
        item["ports"] = [p for p in (item.get("ports") or [])
                         if isinstance(p, dict) and p.get("port")]
        item["urls"] = [u for u in (item.get("urls") or [])
                        if isinstance(u, dict) and u.get("url")]
        clean_nodes.append(item)
    cfg["nodes"] = clean_nodes

    agent = cfg.setdefault("agent", {})
    if not isinstance(agent, dict):
        cfg["agent"] = copy.deepcopy(DEFAULT_CONFIG["agent"])
    try:
        cfg["agent"]["port"] = int(cfg["agent"].get("port", 9100))
    except (TypeError, ValueError):
        cfg["agent"]["port"] = 9100
    cfg["agent"]["token"] = str(cfg["agent"].get("token", "") or "")

    alerts = cfg.setdefault("alerts", {})
    if not isinstance(alerts.get("webhook"), dict):
        alerts["webhook"] = copy.deepcopy(DEFAULT_CONFIG["alerts"]["webhook"])
    return cfg


def load_config(path: Path) -> dict:
    """config.json'u yükler; yoksa varsayılanlarla oluşturur."""
    if path.exists():
        try:
            user = json.loads(path.read_text(encoding="utf-8-sig"))
        except json.JSONDecodeError as exc:
            raise SystemExit(f"Hata: {path} geçerli bir JSON dosyası değil: {exc}")
        if not isinstance(user, dict):
            raise SystemExit(f"Hata: {path} bir JSON nesnesi içermelidir.")
        cfg = _merge(DEFAULT_CONFIG, user)
    else:
        cfg = copy.deepcopy(DEFAULT_CONFIG)
        path.write_text(json.dumps(cfg, indent=2, ensure_ascii=False), encoding="utf-8")
        print(f"Varsayılan yapılandırma oluşturuldu: {path}")
    return _normalize(cfg)
