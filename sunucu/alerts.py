"""Alarm kanalları: konsol, ses, JSONL günlüğü ve webhook."""

from __future__ import annotations

import json
import os
import queue
import sys
import threading
import time
import urllib.request
from datetime import datetime
from pathlib import Path

SEVERITY = {
    "critical": {"icon": "🔴", "label": "KRİTİK", "ansi": "\033[1;31m"},
    "warning": {"icon": "🟠", "label": "UYARI", "ansi": "\033[1;33m"},
    "resolved": {"icon": "🟢", "label": "ÇÖZÜLDÜ", "ansi": "\033[1;32m"},
    "info": {"icon": "🔵", "label": "BİLGİ", "ansi": "\033[1;36m"},
}
RESET = "\033[0m"


def _enable_ansi() -> bool:
    if os.name != "nt":
        return True
    try:
        import ctypes

        kernel32 = ctypes.windll.kernel32
        handle = kernel32.GetStdHandle(-11)  # STD_OUTPUT_HANDLE
        mode = ctypes.c_ulong()
        if kernel32.GetConsoleMode(handle, ctypes.byref(mode)):
            return bool(kernel32.SetConsoleMode(handle, mode.value | 0x0004))
    except Exception:
        pass
    return False


def format_text(event: dict, hostname: str) -> str:
    meta = SEVERITY.get(event.get("severity", "info"), SEVERITY["info"])
    ts = datetime.fromtimestamp(event.get("t", time.time())).strftime("%Y-%m-%d %H:%M:%S")
    return f"{meta['icon']} {meta['label']} | {hostname} | {event['title']}: {event['message']} | {ts}"


class AlertDispatcher:
    def __init__(self, cfg: dict, base_dir: Path, hostname: str) -> None:
        self.cfg = cfg
        self.hostname = hostname
        self.log_path: Path | None = None
        log_file = cfg.get("log_file")
        if log_file:
            path = Path(log_file)
            if not path.is_absolute():
                path = base_dir / path
            self.log_path = path
        self._lock = threading.Lock()
        self._use_color = bool(cfg.get("console")) and _enable_ansi()
        self._queue: queue.Queue = queue.Queue()
        self._worker = threading.Thread(target=self._work, name="alert-worker", daemon=True)
        self._worker.start()

    def dispatch(self, event: dict) -> None:
        event.setdefault("t", time.time())
        if self.cfg.get("console"):
            self._print(event)
        if self.log_path:
            try:
                with self._lock:
                    with open(self.log_path, "a", encoding="utf-8") as fh:
                        fh.write(json.dumps(event, ensure_ascii=False) + "\n")
            except OSError as exc:
                print(f"[uyarı] Alarm günlüğüne yazılamadı: {exc}", file=sys.stderr)
        if self.cfg.get("sound") or self._webhook_enabled():
            self._queue.put(event)

    def close(self) -> None:
        self._queue.put(None)
        self._worker.join(timeout=2)

    # ---- dahili ----

    def _print(self, event: dict) -> None:
        text = format_text(event, self.hostname)
        if self._use_color:
            color = SEVERITY.get(event.get("severity", "info"), SEVERITY["info"])["ansi"]
            line = f"{color}{text}{RESET}"
        else:
            line = text
        try:
            print(line, flush=True)
        except UnicodeEncodeError:
            # Konsol/yonlendirme UTF-8 değilse (ör. cp1252) kaybetmeden yaz.
            enc = getattr(sys.stdout, "encoding", None) or "ascii"
            safe = line.encode(enc, "replace").decode(enc, "replace")
            print(safe, flush=True)

    def _work(self) -> None:
        while True:
            try:
                event = self._queue.get(timeout=0.3)
            except queue.Empty:
                continue
            if event is None:
                break
            if self.cfg.get("sound"):
                self._play_sound(event.get("severity", "info"))
            if self._webhook_enabled():
                self._send_webhook(event)

    def _play_sound(self, severity: str) -> None:
        if os.name == "nt":
            try:
                import winsound

                if severity == "critical":
                    winsound.Beep(1000, 200)
                    winsound.Beep(1400, 200)
                    winsound.Beep(1000, 200)
                elif severity == "warning":
                    winsound.MessageBeep(0x30)  # MB_ICONEXCLAMATION
                else:
                    winsound.MessageBeep(0x40)  # MB_ICONASTERISK
            except Exception:
                pass
        else:
            try:
                print("\a", end="", flush=True)
            except Exception:
                pass

    def _webhook_enabled(self) -> bool:
        wh = self.cfg.get("webhook") or {}
        if not wh.get("enabled"):
            return False
        if (wh.get("type") or "generic").lower() == "telegram":
            return bool(wh.get("bot_token") and wh.get("chat_id"))
        return bool(wh.get("url"))

    def _send_webhook(self, event: dict) -> None:
        wh = self.cfg.get("webhook") or {}
        text = format_text(event, self.hostname)
        kind = (wh.get("type") or "generic").lower()
        if kind == "telegram":
            url = f"https://api.telegram.org/bot{wh['bot_token']}/sendMessage"
            payload = {"chat_id": wh["chat_id"], "text": text, "disable_web_page_preview": True}
        elif kind == "discord":
            url = wh["url"]
            payload = {"content": text}
        elif kind == "slack":
            url = wh["url"]
            payload = {"text": text}
        else:
            url = wh["url"]
            payload = {"text": text, "event": event}
        data = json.dumps(payload, ensure_ascii=False).encode("utf-8")
        req = urllib.request.Request(
            url,
            data=data,
            headers={"Content-Type": "application/json", "User-Agent": "sunucu-izleme/1.0"},
            method="POST",
        )
        try:
            with urllib.request.urlopen(req, timeout=8) as resp:
                resp.read()
        except Exception as exc:
            print(f"[uyarı] Webhook gönderilemedi: {exc}", file=sys.stderr)
