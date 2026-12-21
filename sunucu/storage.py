"""Geçmiş ölçümlerin SQLite kalıcı deposu."""

from __future__ import annotations

import sqlite3
import threading
import time
from pathlib import Path

_COLS = ("cpu", "ram", "swap", "net_recv", "net_sent", "disk_read", "disk_write")


class HistoryStore:
    """Ölçüm örneklerini SQLite'ta tutar; düğüm bazında aralık ve uptime sorgusu sunar."""

    def __init__(self, path: Path, retention_days: float = 7) -> None:
        self.path = path
        self.retention_seconds = max(0.1, float(retention_days)) * 86400
        self._lock = threading.RLock()
        self._conn = sqlite3.connect(str(path), check_same_thread=False, timeout=10)
        self._conn.execute("PRAGMA journal_mode=WAL")
        self._conn.execute("PRAGMA synchronous=NORMAL")
        self._conn.execute(
            """CREATE TABLE IF NOT EXISTS samples (
                node TEXT NOT NULL,
                t REAL NOT NULL,
                online INTEGER NOT NULL,
                cpu REAL, ram REAL, swap REAL,
                net_recv REAL, net_sent REAL, disk_read REAL, disk_write REAL,
                PRIMARY KEY (node, t)
            )"""
        )
        self._conn.execute("CREATE INDEX IF NOT EXISTS idx_samples_t ON samples(t)")
        self._conn.commit()
        self._last_prune = 0.0
        self._prune_locked(time.time())

    def close(self) -> None:
        with self._lock:
            try:
                self._conn.close()
            except sqlite3.Error:
                pass

    def add(self, node_id: str, sample: dict | None) -> None:
        """Örnek ekler; sample None ise düğüm erişilemez (online=0) olarak kaydedilir."""
        now = time.time()
        with self._lock:
            if sample is None:
                self._conn.execute(
                    "INSERT OR REPLACE INTO samples (node, t, online) VALUES (?, ?, 0)",
                    (node_id, round(now, 3)),
                )
            else:
                self._conn.execute(
                    "INSERT OR REPLACE INTO samples "
                    "(node, t, online, cpu, ram, swap, net_recv, net_sent, disk_read, disk_write) "
                    "VALUES (?, ?, 1, ?, ?, ?, ?, ?, ?, ?)",
                    (node_id, round(float(sample["t"]), 3),
                     *(sample[c] for c in _COLS)),
                )
            self._conn.commit()
            if now - self._last_prune >= 3600:
                self._prune_locked(now)

    def _prune_locked(self, now: float) -> None:
        cutoff = now - self.retention_seconds
        self._conn.execute("DELETE FROM samples WHERE t < ?", (cutoff,))
        self._conn.commit()
        self._last_prune = now

    @staticmethod
    def _rows_to_dicts(rows) -> list[dict]:
        out = []
        for r in rows:
            item = {"t": round(r[0], 3)}
            for idx, col in enumerate(_COLS, start=1):
                item[col] = round(r[idx], 2) if r[idx] is not None else 0.0
            out.append(item)
        return out

    def samples(self, node_id: str, since: float, max_points: int = 720) -> list[dict]:
        """since'ten sonraki çevrimiçi örnekler; grafik için en fazla max_points noktaya indirgenir."""
        with self._lock:
            rows = self._conn.execute(
                "SELECT t, cpu, ram, swap, net_recv, net_sent, disk_read, disk_write "
                "FROM samples WHERE node = ? AND t >= ? AND online = 1 ORDER BY t",
                (node_id, since),
            ).fetchall()
        if len(rows) > max_points:
            rows = self._downsample(rows, max_points)
        return self._rows_to_dicts(rows)

    @staticmethod
    def _downsample(rows, max_points: int) -> list[tuple]:
        n = len(rows)
        bucket = n / max_points
        out: list[tuple] = []
        for i in range(max_points):
            start = int(i * bucket)
            end = int((i + 1) * bucket)
            if end <= start:
                end = start + 1
            chunk = rows[start:end]
            if not chunk:
                continue
            cnt = len(chunk)
            out.append((sum(r[0] for r in chunk) / cnt,
                        *(sum(r[k] for r in chunk) / cnt for k in range(1, 8))))
        return out

    def recent(self, node_id: str, limit: int = 720) -> list[dict]:
        """Son çevrimiçi örnekler (artan zaman sırasıyla) — başlangıçta grafiği doldurmak için."""
        with self._lock:
            rows = self._conn.execute(
                "SELECT t, cpu, ram, swap, net_recv, net_sent, disk_read, disk_write "
                "FROM samples WHERE node = ? AND online = 1 ORDER BY t DESC LIMIT ?",
                (node_id, int(limit)),
            ).fetchall()
        rows.reverse()
        return self._rows_to_dicts(rows)

    def uptime(self, node_id: str, since: float) -> dict:
        """Aralıktaki erişilebilirlik yüzdesi (online örnek oranı)."""
        with self._lock:
            row = self._conn.execute(
                "SELECT COUNT(*), SUM(online) FROM samples WHERE node = ? AND t >= ?",
                (node_id, since),
            ).fetchone()
        total = int(row[0] or 0)
        online = int(row[1] or 0)
        return {
            "samples": total,
            "online": online,
            "uptime_pct": round(online * 100.0 / total, 2) if total else None,
        }
