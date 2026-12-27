"""松果 CAM 运行期轻量硬件遥测采集（CPU 温度 / 内存余量 / Wi-Fi RSSI / LAN IP）。

特性：
- 严格节流（默认 2.0s 刷新一次），零阻塞主视觉渲染循环；
- 在 PC / 非 Linux 环境优雅回退安全默认值，绝不抛异常；
- 提供 `temp_badge()` 直接适配 `pinecore.ui.draw_top_bar(telemetry=...)`。
"""

from __future__ import annotations

import os
import re
import socket
import subprocess
import time
from dataclasses import dataclass
from pathlib import Path
from typing import Callable, Optional, Tuple

RgbColor = Tuple[int, int, int]

DEFAULT_THERMAL_PATHS = (
    "/sys/class/thermal/thermal_zone0/temp",
    "/sys/class/thermal/thermal_zone1/temp",
)
DEFAULT_MEMINFO_PATH = "/proc/meminfo"

_COLOR_COOL: RgbColor = (136, 154, 178)
_COLOR_WARM: RgbColor = (245, 158, 11)
_COLOR_HOT: RgbColor = (239, 68, 68)


@dataclass(frozen=True)
class TelemetrySnapshot:
    cpu_temp_c: float = 36.0
    mem_avail_mb: int = 300
    mem_total_mb: int = 447
    wifi_rssi_dbm: Optional[int] = -60
    wifi_ssid: str = ""
    lan_ip: str = "127.0.0.1"
    updated_at: float = 0.0

    def temp_badge(self) -> Tuple[str, RgbColor]:
        t = float(self.cpu_temp_c)
        if t >= 78.0:
            col = _COLOR_HOT
        elif t >= 65.0:
            col = _COLOR_WARM
        else:
            col = _COLOR_COOL
        return (f"{round(t):.0f}°C", col)


def _detect_lan_ip() -> str:
    s = socket.socket(socket.AF_INET, socket.SOCK_DGRAM)
    try:
        s.connect(("192.168.31.1", 80))
        ip = s.getsockname()[0]
        if ip and not ip.startswith("127."):
            return ip
    except OSError:
        pass
    finally:
        s.close()
    return "127.0.0.1"


def _read_cpu_temp(thermal_paths: Tuple[str, ...]) -> float:
    for p in thermal_paths:
        fp = Path(p)
        if not fp.is_file():
            continue
        try:
            raw = fp.read_text(encoding="utf-8", errors="ignore").strip()
            val = float(raw)
            if val > 200.0:
                val /= 1000.0
            if 0.0 < val < 140.0:
                return round(val, 1)
        except (OSError, ValueError):
            continue
    return 36.0


def _read_mem_mb(meminfo_path: str) -> Tuple[int, int]:
    fp = Path(meminfo_path)
    if not fp.is_file():
        return (300, 447)
    try:
        total_kb = 0
        avail_kb = 0
        for line in fp.read_text(encoding="utf-8", errors="ignore").splitlines():
            if line.startswith("MemTotal:"):
                m = re.search(r"(\d+)", line)
                if m:
                    total_kb = int(m.group(1))
            elif line.startswith("MemAvailable:"):
                m = re.search(r"(\d+)", line)
                if m:
                    avail_kb = int(m.group(1))
            if total_kb and avail_kb:
                break
        if total_kb > 0:
            return (max(0, avail_kb // 1024), max(1, total_kb // 1024))
    except OSError:
        pass
    return (300, 447)


def _read_wifi_link(iface: str = "wlan0") -> Tuple[Optional[int], str]:
    if os.name != "posix":
        return (-60, "")
    try:
        proc = subprocess.run(
            ["iw", "dev", iface, "link"],
            capture_output=True,
            text=True,
            timeout=0.4,
            check=False,
        )
        if proc.returncode != 0 or not proc.stdout:
            return (None, "")
        ssid = ""
        rssi: Optional[int] = None
        m_ssid = re.search(r"SSID:\s*(.+)", proc.stdout)
        if m_ssid:
            ssid = m_ssid.group(1).strip()
        m_sig = re.search(r"signal:\s*(-?\d+)\s*dBm", proc.stdout)
        if m_sig:
            rssi = int(m_sig.group(1))
        return (rssi, ssid)
    except (OSError, subprocess.SubprocessError):
        return (None, "")


class BoardTelemetry:
    """带节流缓存的板端遥测采集器（默认每 2 秒采样一次）。"""

    def __init__(
        self,
        *,
        interval_sec: float = 2.0,
        thermal_paths: Tuple[str, ...] = DEFAULT_THERMAL_PATHS,
        meminfo_path: str = DEFAULT_MEMINFO_PATH,
        enable_wifi_probe: bool = True,
        wifi_iface: str = "wlan0",
        clock: Callable[[], float] = time.monotonic,
    ) -> None:
        self.interval_sec = max(0.2, float(interval_sec))
        self.thermal_paths = thermal_paths
        self.meminfo_path = meminfo_path
        self.enable_wifi_probe = bool(enable_wifi_probe)
        self.wifi_iface = wifi_iface
        self._clock = clock
        self._last_ts: float = -1e9
        self._snap = TelemetrySnapshot()

    def sample(self, now: Optional[float] = None, *, force: bool = False) -> TelemetrySnapshot:
        cur = self._clock() if now is None else float(now)
        if not force and (cur - self._last_ts) < self.interval_sec:
            return self._snap
        temp = _read_cpu_temp(self.thermal_paths)
        avail_mb, total_mb = _read_mem_mb(self.meminfo_path)
        rssi, ssid = _read_wifi_link(self.wifi_iface) if self.enable_wifi_probe else (None, "")
        lan_ip = _detect_lan_ip()
        self._snap = TelemetrySnapshot(
            cpu_temp_c=temp,
            mem_avail_mb=avail_mb,
            mem_total_mb=total_mb,
            wifi_rssi_dbm=rssi,
            wifi_ssid=ssid,
            lan_ip=lan_ip,
            updated_at=cur,
        )
        self._last_ts = cur
        return self._snap

    def temp_badge(self, now: Optional[float] = None) -> Tuple[str, RgbColor]:
        return self.sample(now).temp_badge()
