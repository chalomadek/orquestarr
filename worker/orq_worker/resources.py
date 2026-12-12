"""Memoria disponible y límites del contenedor (cgroup v2/v1)."""
from __future__ import annotations

import os
from pathlib import Path


def _read(path: str) -> str | None:
    try:
        return Path(path).read_text().strip()
    except OSError:
        return None


def meminfo_available() -> int:
    for line in (_read("/proc/meminfo") or "").splitlines():
        if line.startswith("MemAvailable:"):
            return int(line.split()[1]) * 1024
    return 0


def cgroup_limit() -> int | None:
    v = _read("/sys/fs/cgroup/memory.max") or _read("/sys/fs/cgroup/memory/memory.limit_in_bytes")
    if v and v.isdigit() and int(v) < 1 << 60:
        return int(v)
    return None


def cgroup_current() -> int | None:
    v = _read("/sys/fs/cgroup/memory.current") or _read("/sys/fs/cgroup/memory/memory.usage_in_bytes")
    return int(v) if v and v.isdigit() else None


def cgroup_inactive_file() -> int:
    """Caché de página recuperable dentro del cgroup (no cuenta como presión real)."""
    stat = _read("/sys/fs/cgroup/memory.stat") or _read("/sys/fs/cgroup/memory/memory.stat") or ""
    for line in stat.splitlines():
        k, _, v = line.partition(" ")
        if k in ("inactive_file", "total_inactive_file") and v.isdigit():
            return int(v)
    return 0


def available_memory() -> int:
    """Memoria utilizable: mínimo entre la del host y la que queda bajo el límite del contenedor."""
    host = meminfo_available()
    limit = cgroup_limit()
    if limit is None:
        return host
    used = max(0, (cgroup_current() or 0) - cgroup_inactive_file())
    container = max(0, limit - used)
    return min(host, container) if host else container


def memory_pressure_some_avg10() -> float | None:
    """PSI de memoria (si el kernel lo expone): % de tiempo con tareas esperando memoria."""
    text = _read("/sys/fs/cgroup/memory.pressure") or _read("/proc/pressure/memory")
    if not text:
        return None
    for line in text.splitlines():
        if line.startswith("some"):
            for part in line.split():
                if part.startswith("avg10="):
                    try:
                        return float(part[6:])
                    except ValueError:
                        return None
    return None


def cpu_limit() -> float | None:
    v = _read("/sys/fs/cgroup/cpu.max")
    if v:
        q, _, p = v.partition(" ")
        if q.isdigit() and p.isdigit():
            return round(int(q) / int(p), 2)
    return None


def process_rss() -> int:
    v = _read(f"/proc/{os.getpid()}/status") or ""
    for line in v.splitlines():
        if line.startswith("VmRSS:"):
            return int(line.split()[1]) * 1024
    return 0


def peak_rss_of(pid: int) -> int:
    v = _read(f"/proc/{pid}/status") or ""
    for line in v.splitlines():
        if line.startswith("VmHWM:"):
            return int(line.split()[1]) * 1024
    return 0


def check_memory(min_free_mb: int) -> tuple[bool, str]:
    avail = available_memory()
    psi = memory_pressure_some_avg10()
    if avail < min_free_mb * 1024 * 1024:
        return False, f"memoria disponible {avail // 2**20} MB < mínimo {min_free_mb} MB"
    if psi is not None and psi > 20:
        return False, f"presión de memoria alta (PSI some avg10={psi:.1f}%)"
    return True, f"{avail // 2**20} MB disponibles"
