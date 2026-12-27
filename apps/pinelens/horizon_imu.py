"""PineLens Pro 热靴 6 轴电子水平仪与机械快门微震动峰值检测器。

设计原则：
- 严格复用 `pinecore.hardware.ImuTracker`（内部走 `from maix.ext_dev import imu`
  与官方参数 `calib_gryo=True`）及 `ShutterShockDetector`；
- 绝不依赖麦克风听快门声，彻底避免与 O5 全双工双边导演抢占单声卡；
- 支持三种主动截帧触发源：机身 `Func` 键（431）、触屏快门、IMU 快门震动峰值，
  另支持构图全绿灯自动触发与 O5 工具调用触发。
"""

from __future__ import annotations

import math
from dataclasses import dataclass
from enum import Enum
from typing import Any, Optional, Tuple

try:
    from pinecore.hardware import ImuSample, ImuTracker, ShutterShockDetector
except ImportError:  # pragma: no cover
    raise RuntimeError("PineLens 依赖 pinecore 底座，请确认部署包内包含 pinecore/")


class TriggerSource(str, Enum):
    """决定性瞬间截帧触发来源（全部避开麦克风独占）。"""

    FUNC_KEY = "func_key"
    TOUCH = "touch"
    IMU_SHOCK = "imu_shock"
    AUTO_GREEN = "auto_green"
    O5_TOOL = "o5_tool"

    @property
    def label(self) -> str:
        return {
            TriggerSource.FUNC_KEY: "侧键",
            TriggerSource.TOUCH: "触屏",
            TriggerSource.IMU_SHOCK: "快门震",
            TriggerSource.AUTO_GREEN: "全绿自拍",
            TriggerSource.O5_TOOL: "导演喊咔",
        }[self]


@dataclass
class HorizonConfig:
    """机顶热靴电子水平仪阈值配置（支持 O5 双边导演动态微调）。"""

    roll_ok_deg: float = 1.0
    roll_alert_deg: float = 2.0
    pitch_sweet_min_deg: float = -8.0
    pitch_sweet_max_deg: float = 3.0
    # 轻微俯仰或过仰/过俯容忍区间
    pitch_warn_margin_deg: float = 6.0
    smoothing_alpha: float = 0.35
    roll_zero_offset_deg: float = 0.0
    pitch_zero_offset_deg: float = 0.0
    # 机械快门震动检测参数
    shock_spike_g: float = 0.28
    shock_gyro_veto_rad: float = 3.5
    shock_cooldown_sec: float = 0.45

    def to_dict(self) -> dict[str, float]:
        return {
            "roll_ok_deg": round(self.roll_ok_deg, 2),
            "roll_alert_deg": round(self.roll_alert_deg, 2),
            "pitch_sweet_min_deg": round(self.pitch_sweet_min_deg, 2),
            "pitch_sweet_max_deg": round(self.pitch_sweet_max_deg, 2),
            "smoothing_alpha": round(self.smoothing_alpha, 2),
            "roll_zero_offset_deg": round(self.roll_zero_offset_deg, 2),
            "pitch_zero_offset_deg": round(self.pitch_zero_offset_deg, 2),
        }


@dataclass(frozen=True)
class HorizonState:
    """单帧热靴水平仪解算结果。"""

    roll_deg: float
    pitch_deg: float
    yaw_deg: float
    roll_level: str          # "ok" | "warn" | "alert"
    pitch_zone: str          # "sweet" | "too_low" | "too_high"
    level_ok: bool
    pitch_ok: bool
    shutter_shock: bool
    acc_norm_g: float
    gyro_norm_rad: float
    hint_text: str
    timestamp: float

    @property
    def all_ok(self) -> bool:
        return self.level_ok and self.pitch_ok

    def to_dict(self) -> dict[str, Any]:
        return {
            "roll_deg": round(self.roll_deg, 2),
            "pitch_deg": round(self.pitch_deg, 2),
            "yaw_deg": round(self.yaw_deg, 2),
            "roll_level": self.roll_level,
            "pitch_zone": self.pitch_zone,
            "level_ok": self.level_ok,
            "pitch_ok": self.pitch_ok,
            "shutter_shock": self.shutter_shock,
            "acc_norm_g": round(self.acc_norm_g, 3),
            "gyro_norm_rad": round(self.gyro_norm_rad, 3),
            "hint_text": self.hint_text,
            "timestamp": round(self.timestamp, 3),
        }


def compute_horizon_line_endpoints(
    cx: float,
    cy: float,
    half_len: float,
    roll_deg: float,
    pitch_deg: float = 0.0,
    *,
    pitch_px_per_deg: float = 2.6,
    max_pitch_px: float = 48.0,
) -> Tuple[Tuple[int, int], Tuple[int, int]]:
    """根据 Roll / Pitch 计算 HUD 电子水平仪线段的两个像素端点。"""
    safe_roll = float(roll_deg) if math.isfinite(roll_deg) else 0.0
    safe_pitch = float(pitch_deg) if math.isfinite(pitch_deg) else 0.0
    rad = math.radians(max(-45.0, min(45.0, safe_roll)))
    dy_pitch = max(-max_pitch_px, min(max_pitch_px, safe_pitch * pitch_px_per_deg))
    dx = math.cos(rad) * half_len
    dy = math.sin(rad) * half_len
    p1 = (int(round(cx - dx)), int(round(cy + dy_pitch - dy)))
    p2 = (int(round(cx + dx)), int(round(cy + dy_pitch + dy)))
    return p1, p2


class HorizonMonitor:
    """机顶 6 轴电子水平仪与机械快门微震动监测器。"""

    def __init__(
        self,
        config: Optional[HorizonConfig] = None,
        *,
        imu_tracker: Optional[ImuTracker] = None,
        shock_detector: Optional[ShutterShockDetector] = None,
    ) -> None:
        self.config = config or HorizonConfig()
        self.imu_tracker = imu_tracker
        self.shock_detector = shock_detector or ShutterShockDetector(
            spike_threshold_g=self.config.shock_spike_g,
            gyro_veto_rad=self.config.shock_gyro_veto_rad,
            cooldown_sec=self.config.shock_cooldown_sec,
        )
        self._roll_filt: Optional[float] = None
        self._pitch_filt: Optional[float] = None
        self._yaw_filt: Optional[float] = None
        self.last_state: Optional[HorizonState] = None

    def calibrate_zero(self) -> None:
        """将当前持机姿态设为热靴零位偏置。"""
        if self.last_state is None:
            return
        self.config.roll_zero_offset_deg += self.last_state.roll_deg
        self.config.pitch_zero_offset_deg += self.last_state.pitch_deg
        self._roll_filt = 0.0
        self._pitch_filt = 0.0

    def reset_filter(self) -> None:
        self._roll_filt = None
        self._pitch_filt = None
        self._yaw_filt = None
        self.shock_detector.reset()

    def update(
        self,
        *,
        roll_deg: float,
        pitch_deg: float,
        yaw_deg: float = 0.0,
        acc: Tuple[float, float, float] = (0.0, 0.0, 1.0),
        gyro: Tuple[float, float, float] = (0.0, 0.0, 0.0),
        timestamp: float = 0.0,
    ) -> HorizonState:
        """处理一帧 6 轴采样并输出电子水平仪状态与快门震动触发标志。"""
        cfg = self.config
        alpha = max(0.05, min(1.0, float(cfg.smoothing_alpha)))

        raw_roll = (float(roll_deg) if math.isfinite(roll_deg) else 0.0) - cfg.roll_zero_offset_deg
        raw_pitch = (float(pitch_deg) if math.isfinite(pitch_deg) else 0.0) - cfg.pitch_zero_offset_deg
        raw_yaw = float(yaw_deg) if math.isfinite(yaw_deg) else 0.0

        if self._roll_filt is None:
            self._roll_filt = raw_roll
            self._pitch_filt = raw_pitch
            self._yaw_filt = raw_yaw
        else:
            self._roll_filt = (1.0 - alpha) * self._roll_filt + alpha * raw_roll
            self._pitch_filt = (1.0 - alpha) * self._pitch_filt + alpha * raw_pitch
            self._yaw_filt = (1.0 - alpha) * self._yaw_filt + alpha * raw_yaw

        r = self._roll_filt
        p = self._pitch_filt
        y = self._yaw_filt

        abs_roll = abs(r)
        if abs_roll > cfg.roll_alert_deg:
            roll_level = "alert"
            level_ok = False
        elif abs_roll > cfg.roll_ok_deg:
            roll_level = "warn"
            # >1° <=2° 仍属轻微倾斜警告但未触发红警；仅红警否决水平
            level_ok = True
        else:
            roll_level = "ok"
            level_ok = True

        # Pitch 显腿长仰角甜区 -8° ~ +3°（负值微仰拍人物更显腿长）
        if p < cfg.pitch_sweet_min_deg:
            pitch_zone = "too_low"
            pitch_ok = False
        elif p > cfg.pitch_sweet_max_deg:
            pitch_zone = "too_high"
            pitch_ok = False
        else:
            pitch_zone = "sweet"
            pitch_ok = True

        shock = self.shock_detector.update(acc, gyro, timestamp)
        acc_norm = math.sqrt(sum(v * v for v in acc)) if all(math.isfinite(v) for v in acc) else 0.0
        gyro_norm = math.sqrt(sum(v * v for v in gyro)) if all(math.isfinite(v) for v in gyro) else 0.0

        hints = []
        if roll_level == "alert":
            hints.append(f"地平线歪{r:+.1f}°({'左高右低' if r > 0 else '左低右高'})")
        elif roll_level == "warn":
            hints.append(f"微倾{r:+.1f}°")
        if pitch_zone == "too_high":
            hints.append(f"压低抬头({p:+.1f}°)")
        elif pitch_zone == "too_low":
            hints.append(f"仰角过低({p:+.1f}°)")
        if shock:
            hints.append("检测到快门震动")
        hint_text = " · ".join(hints) if hints else "水平与仰角已入甜区"

        state = HorizonState(
            roll_deg=r,
            pitch_deg=p,
            yaw_deg=y,
            roll_level=roll_level,
            pitch_zone=pitch_zone,
            level_ok=level_ok,
            pitch_ok=pitch_ok,
            shutter_shock=shock,
            acc_norm_g=acc_norm,
            gyro_norm_rad=gyro_norm,
            hint_text=hint_text,
            timestamp=float(timestamp),
        )
        self.last_state = state
        return state

    def poll_tracker(self) -> Optional[HorizonState]:
        """直接从绑定的 `ImuTracker` 读取一帧并解算。"""
        if self.imu_tracker is None:
            return None
        sample: ImuSample = self.imu_tracker.read()
        return self.update(
            roll_deg=sample.roll_deg,
            pitch_deg=sample.pitch_deg,
            yaw_deg=sample.yaw_deg,
            acc=sample.acc,
            gyro=sample.gyro,
            timestamp=sample.timestamp,
        )
