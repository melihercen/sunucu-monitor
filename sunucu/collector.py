"""Sistem metriklerini psutil üzerinden toplar."""

from __future__ import annotations

import platform
import socket
import time

import psutil

# Salt okunur sanal/salt paket bağlantıları: dolu görünürler ama diski temsil etmezler
# (Snap paketleri, ISO/squashfs imajları, loop aygıtları).
_SKIP_FSTYPES = {"squashfs", "iso9660", "udf", "erofs", "cramfs"}


def _skip_partition(part) -> bool:
    if "cdrom" in part.opts or not part.fstype:
        return True
    if part.fstype in _SKIP_FSTYPES:
        return True
    if part.device.startswith("/dev/loop"):
        return True
    mount = part.mountpoint.replace("\\", "/")
    if mount == "/snap" or mount.startswith("/snap/"):
        return True
    # Salt okunur bağlanmış bölümler (ro) doluluk takibi için anlamsız
    if "ro" in part.opts.split(","):
        return True
    return False


class Collector:
    """CPU, RAM, disk, ağ ve süreç metriklerini örnekler."""

    def __init__(self) -> None:
        self._prev_net = None
        self._prev_net_t = 0.0
        self._prev_disk = None
        self._prev_disk_t = 0.0
        # İlk cpu_percent çağrıları 0 döner; başlangıç referansını şimdi al.
        psutil.cpu_percent(interval=None)
        psutil.cpu_percent(interval=None, percpu=True)

    def collect(self) -> dict:
        now = time.time()
        cpu_total = psutil.cpu_percent(interval=None)
        cpu_cores = psutil.cpu_percent(interval=None, percpu=True)
        vm = psutil.virtual_memory()
        sm = psutil.swap_memory()

        disks = []
        for part in psutil.disk_partitions(all=False):
            if _skip_partition(part):
                continue
            try:
                usage = psutil.disk_usage(part.mountpoint)
            except (PermissionError, OSError):
                continue
            if usage.total <= 0:
                continue
            disks.append({
                "mountpoint": part.mountpoint,
                "device": part.device,
                "fstype": part.fstype,
                "total": usage.total,
                "used": usage.used,
                "percent": round(usage.percent, 1),
            })

        net = psutil.net_io_counters()
        net_sent_bps = net_recv_bps = 0.0
        if net is not None:
            if self._prev_net is not None:
                dt = now - self._prev_net_t
                if dt > 0:
                    net_sent_bps = max(0.0, (net.bytes_sent - self._prev_net.bytes_sent) / dt)
                    net_recv_bps = max(0.0, (net.bytes_recv - self._prev_net.bytes_recv) / dt)
            self._prev_net = net
            self._prev_net_t = now

        dio = psutil.disk_io_counters()
        disk_read_bps = disk_write_bps = 0.0
        if dio is not None:
            if self._prev_disk is not None:
                dt = now - self._prev_disk_t
                if dt > 0:
                    disk_read_bps = max(0.0, (dio.read_bytes - self._prev_disk.read_bytes) / dt)
                    disk_write_bps = max(0.0, (dio.write_bytes - self._prev_disk.write_bytes) / dt)
            self._prev_disk = dio
            self._prev_disk_t = now

        try:
            load = [round(x, 2) for x in psutil.getloadavg()]
            if now - psutil.boot_time() < 120:
                load = None  # Windows'ta yeni açılışta güvenilir değil
        except (OSError, AttributeError, RuntimeError):
            load = None

        procs = []
        total_procs = 0
        for p in psutil.process_iter(["pid", "name", "cpu_percent", "memory_percent"]):
            info = p.info
            total_procs += 1
            name = info["name"] or "?"
            # Boşta kalma sürecini listeye katma (CPU yüzdesi yanıltıcı olur)
            if info["pid"] == 0 or name in ("System Idle Process", "Idle"):
                continue
            procs.append({
                "pid": info["pid"],
                "name": name,
                "cpu": round(info["cpu_percent"] or 0.0, 1),
                "mem": round(info["memory_percent"] or 0.0, 1),
            })
        procs.sort(key=lambda x: (x["cpu"], x["mem"]), reverse=True)

        try:
            uptime = max(0.0, now - psutil.boot_time())
        except Exception:
            uptime = None

        return {
            "t": now,
            "cpu": {
                "percent": round(cpu_total, 1),
                "cores": len(cpu_cores),
                "load": load,
            },
            "ram": {
                "percent": round(vm.percent, 1),
                "total": vm.total,
                "used": vm.used,
                "available": vm.available,
            },
            "swap": {
                "percent": round(sm.percent, 1),
                "total": sm.total,
                "used": sm.used,
            },
            "disks": disks,
            "net": {
                "sent_kb": round(net_sent_bps / 1024, 1),
                "recv_kb": round(net_recv_bps / 1024, 1),
            },
            "disk_io": {
                "read_kb": round(disk_read_bps / 1024, 1),
                "write_kb": round(disk_write_bps / 1024, 1),
            },
            "top_processes": procs[:5],
            "process_count": total_procs,
            "uptime": uptime,
        }


def host_info() -> dict:
    return {
        "hostname": socket.gethostname(),
        "platform": f"{platform.system()} {platform.release()}",
        "python": platform.python_version(),
    }
