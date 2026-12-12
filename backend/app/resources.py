"""Lectura de recursos del sistema y límites cgroup (v2 y v1)."""
from __future__ import annotations

import os
import shutil
from pathlib import Path


def _read(path: str) -> str | None:
    try:
        return Path(path).read_text().strip()
    except OSError:
        return None


def meminfo() -> dict:
    out: dict[str, int] = {}
    text = _read("/proc/meminfo") or ""
    for line in text.splitlines():
        parts = line.split()
        if len(parts) >= 2 and parts[1].isdigit():
            out[parts[0].rstrip(":")] = int(parts[1]) * 1024
    return out


def cgroup_memory() -> dict:
    """Límite y uso de memoria del contenedor, si existe."""
    limit = _read("/sys/fs/cgroup/memory.max")
    current = _read("/sys/fs/cgroup/memory.current")
    if limit is None:  # cgroup v1
        limit = _read("/sys/fs/cgroup/memory/memory.limit_in_bytes")
        current = _read("/sys/fs/cgroup/memory/memory.usage_in_bytes")
    res: dict = {}
    if limit and limit != "max" and limit.isdigit() and int(limit) < 1 << 60:
        res["limit"] = int(limit)
    if current and current.isdigit():
        res["current"] = int(current)
    return res


def cgroup_cpu() -> float | None:
    v = _read("/sys/fs/cgroup/cpu.max")
    if v:
        quota, _, period = v.partition(" ")
        if quota != "max" and quota.isdigit() and period.isdigit():
            return round(int(quota) / int(period), 2)
        return None
    q, p = _read("/sys/fs/cgroup/cpu/cpu.cfs_quota_us"), _read("/sys/fs/cgroup/cpu/cpu.cfs_period_us")
    if q and p and q.lstrip("-").isdigit() and int(q) > 0:
        return round(int(q) / int(p), 2)
    return None


def available_memory() -> int:
    """Memoria realmente disponible para este contenedor (mínimo entre host y cgroup)."""
    mi = meminfo()
    host_avail = mi.get("MemAvailable", 0)
    cg = cgroup_memory()
    if "limit" in cg:
        cg_avail = max(0, cg["limit"] - cg.get("current", 0))
        return min(host_avail, cg_avail) if host_avail else cg_avail
    return host_avail


def snapshot(paths: dict[str, Path] | None = None) -> dict:
    mi = meminfo()
    load = os.getloadavg() if hasattr(os, "getloadavg") else (0, 0, 0)
    out = {
        "host_memory_total": mi.get("MemTotal"),
        "host_memory_available": mi.get("MemAvailable"),
        "container_memory": cgroup_memory(),
        "cpu_limit": cgroup_cpu(),
        "cpu_count": os.cpu_count(),
        "load_avg": [round(x, 2) for x in load],
        "disks": {},
    }
    for name, p in (paths or {}).items():
        try:
            du = shutil.disk_usage(p)
            out["disks"][name] = {"total": du.total, "used": du.used, "free": du.free}
        except OSError:
            pass
    return out


def dir_size(path: Path, limit_files: int = 200_000) -> int:
    total = 0
    n = 0
    for root, _dirs, files in os.walk(path):
        for f in files:
            try:
                total += os.lstat(os.path.join(root, f)).st_size
            except OSError:
                pass
            n += 1
            if n > limit_files:
                return total
    return total
