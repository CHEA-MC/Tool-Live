"""
core/monitor.py
================
Server and process resource monitoring using psutil.
No GUI / X11 dependency - works over plain SSH.
"""

from __future__ import annotations

import os
import time
from dataclasses import dataclass
from typing import Optional

import psutil


@dataclass
class ServerStats:
    cpu_percent: float
    ram_used_mb: float
    ram_total_mb: float
    ram_percent: float
    disk_used_gb: float
    disk_total_gb: float
    disk_percent: float
    load_avg: tuple[float, float, float]
    net_upload_kbps: float
    net_download_kbps: float
    uptime_seconds: float
    temperature_c: Optional[float]


@dataclass
class ProcessStats:
    pid: int
    cpu_percent: float
    ram_mb: float
    running: bool


class SystemMonitor:
    """Stateful monitor - tracks previous network counters to compute rates."""

    def __init__(self):
        self._last_net = psutil.net_io_counters()
        self._last_time = time.time()
        self._boot_time = psutil.boot_time()

    def sample(self) -> ServerStats:
        now = time.time()
        elapsed = max(now - self._last_time, 0.001)

        cpu_percent = psutil.cpu_percent(interval=None)

        vmem = psutil.virtual_memory()
        disk = psutil.disk_usage("/")

        try:
            load1, load5, load15 = os.getloadavg()
        except (OSError, AttributeError):
            load1 = load5 = load15 = 0.0

        net = psutil.net_io_counters()
        upload_kbps = ((net.bytes_sent - self._last_net.bytes_sent) * 8 / 1024) / elapsed
        download_kbps = ((net.bytes_recv - self._last_net.bytes_recv) * 8 / 1024) / elapsed
        self._last_net = net
        self._last_time = now

        temperature = self._read_temperature()

        return ServerStats(
            cpu_percent=cpu_percent,
            ram_used_mb=vmem.used / (1024 ** 2),
            ram_total_mb=vmem.total / (1024 ** 2),
            ram_percent=vmem.percent,
            disk_used_gb=disk.used / (1024 ** 3),
            disk_total_gb=disk.total / (1024 ** 3),
            disk_percent=disk.percent,
            load_avg=(load1, load5, load15),
            net_upload_kbps=max(upload_kbps, 0.0),
            net_download_kbps=max(download_kbps, 0.0),
            uptime_seconds=now - self._boot_time,
            temperature_c=temperature,
        )

    @staticmethod
    def _read_temperature() -> Optional[float]:
        try:
            temps = psutil.sensors_temperatures()
        except (AttributeError, OSError):
            return None
        for entries in temps.values():
            for entry in entries:
                if entry.current:
                    return float(entry.current)
        return None

    @staticmethod
    def process_stats(pid: Optional[int]) -> ProcessStats:
        if not pid:
            return ProcessStats(pid=0, cpu_percent=0.0, ram_mb=0.0, running=False)
        try:
            proc = psutil.Process(pid)
            with proc.oneshot():
                cpu = proc.cpu_percent(interval=None)
                ram = proc.memory_info().rss / (1024 ** 2)
            return ProcessStats(pid=pid, cpu_percent=cpu, ram_mb=ram, running=True)
        except (psutil.NoSuchProcess, psutil.AccessDenied):
            return ProcessStats(pid=pid, cpu_percent=0.0, ram_mb=0.0, running=False)

    @staticmethod
    def check_minimum_resources(min_disk_mb: int, min_ram_mb: int) -> list[str]:
        """Return a list of human-readable warnings if resources are low."""
        warnings: list[str] = []
        disk = psutil.disk_usage("/")
        free_disk_mb = disk.free / (1024 ** 2)
        if free_disk_mb < min_disk_mb:
            warnings.append(
                f"Low disk space: {free_disk_mb:.0f} MB free (minimum {min_disk_mb} MB)."
            )
        vmem = psutil.virtual_memory()
        free_ram_mb = vmem.available / (1024 ** 2)
        if free_ram_mb < min_ram_mb:
            warnings.append(
                f"Low available RAM: {free_ram_mb:.0f} MB free (minimum {min_ram_mb} MB)."
            )
        return warnings

    @staticmethod
    def check_network_connectivity(host: str = "8.8.8.8", port: int = 53, timeout: float = 3.0) -> bool:
        import socket

        try:
            with socket.create_connection((host, port), timeout=timeout):
                return True
        except OSError:
            return False
