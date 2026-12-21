"""Eşik, süreç, port ve log dosyası kontrolleri."""

from __future__ import annotations

import os
import re
import socket
import ssl
import time
import urllib.error
import urllib.request
from urllib.parse import urlsplit

import psutil

DEFAULT_LOG_PATTERN = (
    r"(?i)(\bERROR\b|\bCRITICAL\b|\bFATAL\b|\bSEVERE\b"
    r"|Traceback \(most recent call last\)|\bException\b)"
)

MAX_READ_BYTES = 2 * 1024 * 1024


def threshold_severity(value: float, limits: dict) -> str | None:
    if value >= limits["critical"]:
        return "critical"
    if value >= limits["warning"]:
        return "warning"
    return None


def _base_name(name: str) -> str:
    base = name.strip().lower()
    if base.endswith(".exe"):
        base = base[:-4]
    return base


def running_process_names() -> set[str]:
    """Çalışan süreçlerin küçük harfli, .exe uzantısı atılmış adları."""
    names: set[str] = set()
    for p in psutil.process_iter(["name"]):
        name = p.info.get("name") or ""
        if name:
            names.add(_base_name(name))
    return names


def process_is_running(entry: dict, running: set[str]) -> bool:
    base = _base_name(entry["name"])
    if entry.get("contains"):
        return any(base in name for name in running)
    return base in running


def check_port(host: str, port: int, timeout: float = 2.0) -> bool:
    try:
        with socket.create_connection((host, int(port)), timeout=timeout):
            return True
    except OSError:
        return False


def _cert_expiry_days(host: str, port: int, timeout: float) -> float | None:
    """HTTPS sertifikasının kalan geçerlilik süresi (gün); alınamazsa None."""
    try:
        ctx = ssl.create_default_context()
        with socket.create_connection((host, port), timeout=timeout) as sock:
            with ctx.wrap_socket(sock, server_hostname=host) as ssock:
                cert = ssock.getpeercert()
        not_after = cert.get("notAfter")
        if not not_after:
            return None
        return (ssl.cert_time_to_seconds(not_after) - time.time()) / 86400.0
    except (OSError, ssl.SSLError, ValueError):
        return None


def check_http(entry: dict) -> dict:
    """URL'yi GET ile dener: durum kodu, yanıt süresi, içerik ve TLS sertifika süresi."""
    url = str(entry.get("url") or "")
    timeout = float(entry.get("timeout", 5.0))
    result: dict = {"ok": False, "status": None, "ms": None, "error": None, "cert_days": None}
    parts = urlsplit(url)
    if parts.scheme not in ("http", "https") or not parts.hostname:
        result["error"] = "geçersiz URL"
        return result

    if parts.scheme == "https":
        days = _cert_expiry_days(parts.hostname, parts.port or 443, timeout)
        result["cert_days"] = round(days, 1) if days is not None else None

    handlers = []
    if parts.scheme == "https":
        ctx = ssl.create_default_context()
        if not entry.get("verify_tls", True):
            ctx.check_hostname = False
            ctx.verify_mode = ssl.CERT_NONE
        handlers.append(urllib.request.HTTPSHandler(context=ctx))
    opener = urllib.request.build_opener(*handlers)
    req = urllib.request.Request(url, headers={"User-Agent": "sunucu-izleme/1.0"})
    max_bytes = int(entry.get("max_body_bytes", 262144))

    status = None
    body = b""
    start = time.monotonic()
    try:
        with opener.open(req, timeout=timeout) as resp:
            status = resp.status
            body = resp.read(max_bytes)
    except urllib.error.HTTPError as exc:  # 4xx/5xx de bir yanıttır, durum koduna göre değerlendirilir
        status = exc.code
        try:
            body = exc.read(max_bytes)
        except Exception:
            body = b""
    except urllib.error.URLError as exc:
        reason = exc.reason
        result["error"] = "zaman aşımı" if isinstance(reason, (TimeoutError, socket.timeout)) else str(reason)
        return result
    except (TimeoutError, socket.timeout):
        result["error"] = "zaman aşımı"
        return result
    except (OSError, ValueError) as exc:
        result["error"] = str(exc)
        return result

    result["status"] = status
    result["ms"] = round((time.monotonic() - start) * 1000, 1)

    expect_status = entry.get("expect_status")
    if expect_status in (None, ""):
        ok = 200 <= status < 400
    elif isinstance(expect_status, (list, tuple)):
        try:
            ok = status in [int(x) for x in expect_status]
        except (TypeError, ValueError):
            ok = 200 <= status < 400
    else:
        try:
            ok = status == int(expect_status)
        except (TypeError, ValueError):
            ok = 200 <= status < 400

    if not ok:
        result["error"] = f"HTTP {status} (beklenmeyen durum kodu)"
        return result
    expect_text = entry.get("expect_text")
    if expect_text:
        if str(expect_text) not in body.decode("utf-8", "replace"):
            result["error"] = f"içerikte '{expect_text}' bulunamadı"
            return result
    result["ok"] = True
    return result


def prepare_log_entries(raw_entries: list) -> list[dict]:
    """log_watch yapılandırmasını doğrular ve desenleri derler."""
    entries: list[dict] = []
    for raw in raw_entries or []:
        if not isinstance(raw, dict) or not raw.get("path"):
            continue
        entry = dict(raw)
        entry.setdefault("name", os.path.basename(entry["path"]))
        entry.setdefault("from_end", True)
        entry.setdefault("critical", True)
        pattern = entry.get("pattern") or DEFAULT_LOG_PATTERN
        try:
            entry["_pattern"] = re.compile(pattern)
        except re.error as exc:
            print(f"[uyarı] Geçersiz log deseni ({entry['name']}): {exc} — varsayılan kullanılıyor")
            entry["_pattern"] = re.compile(DEFAULT_LOG_PATTERN)
        entries.append(entry)
    return entries


class LogWatcher:
    """Log dosyalarına eklenen yeni satırlarda hata desenini arar."""

    def __init__(self, entries: list[dict]) -> None:
        self.entries = entries
        self._state: dict[str, dict] = {}

    def poll(self) -> list[dict]:
        results: list[dict] = []
        for entry in self.entries:
            name = entry["name"]
            path = entry["path"]
            state = self._state.setdefault(name, {"offset": None, "partial": b""})

            try:
                size = os.stat(path).st_size
            except OSError as exc:
                results.append({"entry": entry, "missing": exc.strerror or str(exc)})
                continue

            if state["offset"] is None:
                state["offset"] = size if entry.get("from_end", True) else 0

            if size < state["offset"]:  # dosya döndürülmüş / kısaltılmış
                state["offset"] = 0
                state["partial"] = b""

            if size == state["offset"]:
                continue

            try:
                with open(path, "rb") as fh:
                    fh.seek(state["offset"])
                    data = fh.read(MAX_READ_BYTES)
            except OSError:
                continue

            state["offset"] += len(data)
            lines = (state["partial"] + data).split(b"\n")
            state["partial"] = lines.pop()  # henüz tamamlanmamış satır

            pattern: re.Pattern = entry["_pattern"]
            matches = []
            for raw in lines:
                text = raw.decode("utf-8", "replace").strip()
                if text and pattern.search(text):
                    matches.append(text)

            if matches:
                results.append({"entry": entry, "matches": matches})

        return results
