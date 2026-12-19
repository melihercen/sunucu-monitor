"""Eşik, süreç, port ve log dosyası kontrolleri."""

from __future__ import annotations

import os
import re
import socket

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
