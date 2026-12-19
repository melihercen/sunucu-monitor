#!/usr/bin/env python3
"""Sunucu İzleme — CPU, RAM, disk, süreç, port ve log tabanlı alarm sistemi."""

from __future__ import annotations

import argparse
import json
import sys
import threading
import time
from pathlib import Path

BASE_DIR = Path(__file__).resolve().parent
if str(BASE_DIR) not in sys.path:
    sys.path.insert(0, str(BASE_DIR))

from sunucu.agent import AgentServer  # noqa: E402
from sunucu.collector import host_info  # noqa: E402
from sunucu.config import load_config  # noqa: E402
from sunucu.dashboard import DashboardServer  # noqa: E402
from sunucu.engine import MonitorEngine  # noqa: E402


def _setup_console() -> None:
    for stream in (sys.stdout, sys.stderr):
        try:
            stream.reconfigure(encoding="utf-8", errors="replace")
        except Exception:
            pass


def run_agent(cfg: dict, args) -> int:
    acfg = cfg["agent"]
    token = args.token or acfg.get("token", "")
    if len(token) < 8:
        print("Hata: ajan için en az 8 karakterlik bir anahtar gerekli.\n"
              "  config.json -> agent.token alanına ortak bir anahtar yazın ya da --token verin.\n"
              "  Örnek: python monitor.py --agent --token BenimGizliAnahtarim123", file=sys.stderr)
        return 1
    host = acfg.get("host", "0.0.0.0")
    port = args.agent_port or int(acfg.get("port", 9100))
    agent = AgentServer(cfg, host, port, token)
    try:
        agent.start()
    except OSError as exc:
        print(f"Hata: ajan {host}:{port} adresinde başlatılamadı: {exc}", file=sys.stderr)
        return 1
    info = host_info()
    print("=" * 64)
    print(f"  Sunucu İzleme AJANI çalışıyor — {info['hostname']} ({info['platform']})")
    print(f"  Dinlenen adres: http://{host}:{port}/metrics")
    print("  Merkezdeki config.json -> nodes listesine şunu ekleyin:")
    print(f'    {{"name": "{info["hostname"]}", "url": "http://<bu-makinenin-IP-adresi>:{port}", "token": "{token}"}}')
    print(f"  İzlenen log dosyası: {len(cfg.get('log_watch', []))} | Durdurmak için Ctrl+C")
    print("=" * 64, flush=True)
    try:
        while True:
            time.sleep(1)
    except KeyboardInterrupt:
        print("\nAjan durduruluyor...")
    finally:
        agent.stop()
    return 0


def main(argv: list[str] | None = None) -> int:
    _setup_console()
    parser = argparse.ArgumentParser(description="Sunucu İzleme ve Alarm Sistemi")
    parser.add_argument("--config", default=str(BASE_DIR / "config.json"),
                        help="Yapılandırma dosyası (varsayılan: config.json)")
    parser.add_argument("--once", action="store_true", help="Tek ölçüm al, yazdır ve çık")
    parser.add_argument("--no-dashboard", action="store_true", help="Web panelini başlatma")
    parser.add_argument("--port", type=int, help="Panel portu (config değerini geçersiz kılar)")
    parser.add_argument("--agent", action="store_true",
                        help="Bu makineyi uzak ajan olarak yayınla (/metrics ucu, merkezden izlenmek için)")
    parser.add_argument("--token", help="Ajan ortak anahtarı (config agent.token yerine)")
    parser.add_argument("--agent-port", type=int, help="Ajan portu (config agent.port yerine)")
    args = parser.parse_args(argv)

    cfg = load_config(Path(args.config))

    if args.agent:
        return run_agent(cfg, args)

    engine = MonitorEngine(cfg, BASE_DIR)

    if args.once:
        print(json.dumps(engine.collector.collect(), indent=2, ensure_ascii=False))
        engine.close()
        return 0

    info = host_info()
    print("=" * 64)
    print(f"  Sunucu İzleme başladı — {info['hostname']} ({info['platform']})")
    print(f"  Ölçüm aralığı: {cfg['interval_seconds']} sn | "
          f"Alarm soğuma: {cfg['alert_cooldown_seconds']} sn")
    print(f"  İzlenen: {len(cfg['processes'])} süreç, {len(cfg['ports'])} port, "
          f"{len(cfg['log_watch'])} log dosyası")

    dash: DashboardServer | None = None
    dash_cfg = cfg["dashboard"]
    if dash_cfg.get("enabled") and not args.no_dashboard:
        host = dash_cfg.get("host", "127.0.0.1")
        base_port = args.port or int(dash_cfg.get("port", 8765))
        for offset in range(10):
            try:
                dash = DashboardServer(engine, host, base_port + offset)
                dash.start()
                break
            except OSError:
                dash = None
        if dash:
            print(f"  Panel: http://{host}:{dash.port}/")
        else:
            print("  [uyarı] Panel başlatılamadı (portlar meşgul), izleme devam ediyor.")
    print("=" * 64)
    print("  Durdurmak için Ctrl+C\n", flush=True)

    stop = threading.Event()
    interval = cfg["interval_seconds"]

    def loop() -> None:
        next_t = time.monotonic()
        while not stop.is_set():
            try:
                engine.tick()
            except Exception as exc:
                print(f"[hata] Ölçüm döngüsü hatası: {exc}", file=sys.stderr)
            next_t += interval
            now = time.monotonic()
            if next_t < now:
                next_t = now
            stop.wait(max(0.1, next_t - now))

    runner = threading.Thread(target=loop, name="monitor", daemon=True)
    runner.start()
    try:
        while runner.is_alive():
            runner.join(timeout=0.5)
    except KeyboardInterrupt:
        print("\nDurduruluyor...")
    finally:
        stop.set()
        runner.join(timeout=5)
        engine.close()
        if dash:
            dash.stop()
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
