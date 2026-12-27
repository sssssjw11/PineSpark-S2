"""PineSight Pro 断网救命 TTC 碰撞引擎、误报抑制规则与 JSONL 审计日志。

工程纪律借鉴 `adas-zero`：
1. 追踪各安全区接近速率 `v = -dd/dt`（EMA 平滑），计算 TTC 碰撞倒计时与三级风险。
2. 完整误报抑制规则引擎：低置信深度过滤、剧烈甩头（角速度）抑制、连续帧确认、冷却时间去抖。
3. 每次决策与抑制原因写入 `.jsonl` 审计日志，支持触屏「误报反馈」一键标注记录样本。
4. 暗夜快速逼近时输出 B25 补光灯高频 PWM 频闪参数，反向警示迎面来车或行人。
"""

from __future__ import annotations

import json
import math
import threading
import time
from dataclasses import dataclass, field
from enum import Enum
from pathlib import Path
from typing import Any, Dict, List, Optional, Tuple

if __package__:
    from .depth_corridor import CorridorFrame, CorridorZone, ZoneReading
else:  # pragma: no cover - MaixApp 独立脚本启动路径
    from depth_corridor import CorridorFrame, CorridorZone, ZoneReading  # type: ignore


class RiskLevel(str, Enum):
    """三级碰撞风险等级。"""

    CLEAR = "clear"
    CAUTION = "caution"
    STOP = "stop"

    @property
    def label(self) -> str:
        if self == RiskLevel.STOP:
            return "停步"
        if self == RiskLevel.CAUTION:
            return "注意"
        return "安全"

    @property
    def rank(self) -> int:
        if self == RiskLevel.STOP:
            return 2
        if self == RiskLevel.CAUTION:
            return 1
        return 0


@dataclass(frozen=True)
class TtcConfig:
    """TTC 碰撞判定与误报抑制参数。"""

    stop_ttc_sec: float = 1.5
    caution_ttc_sec: float = 3.0
    stop_dist_m: float = 0.55
    caution_dist_m: float = 1.25
    max_ttc_range_stop_m: float = 3.2
    max_ttc_range_caution_m: float = 4.6
    min_closing_speed_mps: float = 0.15
    speed_ema_alpha: float = 0.45
    min_valid_ratio: float = 0.35
    max_gyro_rad_s: float = 2.2
    confirm_frames_stop: int = 2
    confirm_frames_caution: int = 3
    cooldown_sec_stop: float = 1.5
    cooldown_sec_caution: float = 2.5
    night_luma_threshold: float = 70.0
    night_fast_speed_mps: float = 0.9


@dataclass(frozen=True)
class ZoneDecision:
    """单扇区单帧 TTC 判定与抑制明细。"""

    zone: CorridorZone
    distance_m: float
    closing_speed_mps: float
    ttc_sec: float
    raw_risk: RiskLevel
    confirmed_risk: RiskLevel
    alert_emitted: bool
    suppression_reason: str = ""
    drop_off_risk: bool = False


@dataclass(frozen=True)
class StrobeCommand:
    """B25 补光灯暗夜双向警示高频频闪指令。"""

    enabled: bool
    freq_hz: float
    duty_pct: float
    reason: str = ""


@dataclass(frozen=True)
class TtcDecision:
    """全帧综合碰撞判定结果。"""

    timestamp: float
    overall_risk: RiskLevel
    primary_zone: Optional[CorridorZone]
    min_ttc_sec: float
    zones: Dict[CorridorZone, ZoneDecision]
    strobe: StrobeCommand
    alert_zones: Tuple[CorridorZone, ...] = ()
    gyro_norm: float = 0.0
    summary_text: str = "前方通道安全"


def compute_warning_strobe(
    ambient_luma: float,
    risk_level: RiskLevel,
    max_closing_speed_mps: float,
    min_ttc_sec: float,
    *,
    night_luma_threshold: float = 70.0,
    night_fast_speed_mps: float = 0.9,
) -> StrobeCommand:
    """暗夜环境 + 快速逼近时生成 B25 补光灯反向警示 PWM 频闪参数。"""
    if not math.isfinite(ambient_luma) or ambient_luma > night_luma_threshold:
        return StrobeCommand(enabled=False, freq_hz=0.0, duty_pct=0.0, reason="ambient_bright")

    fast_approach = math.isfinite(max_closing_speed_mps) and max_closing_speed_mps >= night_fast_speed_mps
    if risk_level == RiskLevel.STOP or (fast_approach and math.isfinite(min_ttc_sec) and min_ttc_sec <= 1.5):
        return StrobeCommand(enabled=True, freq_hz=10.0, duty_pct=100.0, reason="night_stop_strobe")
    if risk_level == RiskLevel.CAUTION or fast_approach:
        return StrobeCommand(enabled=True, freq_hz=4.0, duty_pct=75.0, reason="night_caution_strobe")
    return StrobeCommand(enabled=False, freq_hz=0.0, duty_pct=0.0, reason="night_clear")


class AuditLogger:
    """JSONL 决策审计与触屏「误报反馈」记录器。"""

    def __init__(self, log_path: Optional[str | Path] = None) -> None:
        self.log_path = Path(log_path) if log_path else None
        self._lock = threading.Lock()
        self.records_written = 0
        self.feedback_count = 0
        self._last_snapshot: Dict[str, Any] = {}

    def _append(self, entry: Dict[str, Any]) -> None:
        with self._lock:
            self.records_written += 1
            if self.log_path is None:
                return
            try:
                self.log_path.parent.mkdir(parents=True, exist_ok=True)
                line = json.dumps(entry, ensure_ascii=False)
                with self.log_path.open("a", encoding="utf-8") as fh:
                    fh.write(line + "\n")
            except OSError:
                # 审计写盘失败绝不拖垮离线实时避障主循环
                return

    def log_decision(self, decision: TtcDecision) -> None:
        zones_compact: Dict[str, Any] = {}
        suppressed: Dict[str, str] = {}
        for z, zd in decision.zones.items():
            zones_compact[z.value] = {
                "d": None if not math.isfinite(zd.distance_m) else round(zd.distance_m, 3),
                "v": round(zd.closing_speed_mps, 3),
                "ttc": None if not math.isfinite(zd.ttc_sec) else round(zd.ttc_sec, 3),
                "raw": zd.raw_risk.value,
                "risk": zd.confirmed_risk.value,
                "emit": zd.alert_emitted,
                "drop": zd.drop_off_risk,
            }
            if zd.suppression_reason:
                suppressed[z.value] = zd.suppression_reason

        entry = {
            "event": "ttc_decision",
            "ts": round(decision.timestamp, 3),
            "overall": decision.overall_risk.value,
            "primary_zone": decision.primary_zone.value if decision.primary_zone else None,
            "min_ttc_sec": None if not math.isfinite(decision.min_ttc_sec) else round(decision.min_ttc_sec, 3),
            "alert_zones": [z.value for z in decision.alert_zones],
            "suppressed": suppressed,
            "gyro_norm": round(decision.gyro_norm, 3),
            "strobe": {
                "enabled": decision.strobe.enabled,
                "freq_hz": decision.strobe.freq_hz,
                "duty_pct": decision.strobe.duty_pct,
                "reason": decision.strobe.reason,
            },
            "zones": zones_compact,
        }
        with self._lock:
            self._last_snapshot = dict(entry)
        self._append(entry)

    def record_false_positive(self, zone: Optional[CorridorZone] = None, note: str = "") -> Dict[str, Any]:
        """一键记录误报样本（附带最近一帧走廊距离/速度/TTC/IMU 快照）。"""
        with self._lock:
            self.feedback_count += 1
            snap_copy = dict(self._last_snapshot)
        entry = {
            "event": "false_positive_feedback",
            "ts": round(time.time(), 3),
            "zone": zone.value if zone else (snap_copy.get("primary_zone") or "all"),
            "note": str(note)[:120],
            "context": snap_copy,
        }
        self._append(entry)
        return entry


@dataclass
class _ZoneTrack:
    last_ts: Optional[float] = None
    last_dist_m: Optional[float] = None
    ema_speed_mps: float = 0.0
    streak_level: RiskLevel = RiskLevel.CLEAR
    streak_count: int = 0
    last_alert_ts: float = -1e9
    last_alert_level: RiskLevel = RiskLevel.CLEAR


class TtcEngine:
    """多扇区 TTC 碰撞倒计时与误报抑制核心引擎。"""

    def __init__(
        self,
        config: Optional[TtcConfig] = None,
        audit_logger: Optional[AuditLogger] = None,
    ) -> None:
        self.config = config or TtcConfig()
        self.audit = audit_logger
        self._tracks: Dict[CorridorZone, _ZoneTrack] = {z: _ZoneTrack() for z in CorridorZone}
        self._last_decision: Optional[TtcDecision] = None

    @property
    def last_decision(self) -> Optional[TtcDecision]:
        return self._last_decision

    def reset(self) -> None:
        self._tracks = {z: _ZoneTrack() for z in CorridorZone}
        self._last_decision = None

    def _raw_risk_for(self, reading: ZoneReading, closing_speed: float, ttc_sec: float) -> RiskLevel:
        cfg = self.config
        d = reading.min_distance_m
        # 1. 极近静态硬红线兜底（避免贴墙静止时 TTC=inf 漏报）
        if d <= cfg.stop_dist_m:
            return RiskLevel.STOP
        # 2. 地面台阶/坑洞防踩空落差
        if reading.zone == CorridorZone.GROUND and reading.drop_off_risk:
            if reading.drop_off_delta_m >= 0.9 or d <= cfg.caution_dist_m:
                return RiskLevel.STOP
            return RiskLevel.CAUTION
        # 3. 动态 TTC 碰撞倒计时
        if closing_speed >= cfg.min_closing_speed_mps:
            if d <= cfg.max_ttc_range_stop_m and ttc_sec <= cfg.stop_ttc_sec:
                return RiskLevel.STOP
            if d <= cfg.max_ttc_range_caution_m and ttc_sec <= cfg.caution_ttc_sec:
                return RiskLevel.CAUTION
        # 4. 中近静态注意距离
        if d <= cfg.caution_dist_m:
            return RiskLevel.CAUTION
        return RiskLevel.CLEAR

    def _build_summary(
        self,
        overall: RiskLevel,
        primary_zone: Optional[CorridorZone],
        min_ttc: float,
        zones: Dict[CorridorZone, ZoneDecision],
    ) -> str:
        if overall == RiskLevel.CLEAR or primary_zone is None:
            return "前方通道安全"
        zd = zones[primary_zone]
        if zd.drop_off_risk and primary_zone == CorridorZone.GROUND:
            return f"注意台阶落差！{zd.distance_m:.1f}m"
        tag = "立即停步" if overall == RiskLevel.STOP else "注意减速"
        if math.isfinite(min_ttc) and min_ttc < 9.9:
            return f"{primary_zone.label}侧{tag} {zd.distance_m:.1f}m (TTC {min_ttc:.1f}s)"
        return f"{primary_zone.label}侧{tag} 距离{zd.distance_m:.1f}m"

    def update(
        self,
        frame: CorridorFrame,
        *,
        gyro: Tuple[float, float, float] = (0.0, 0.0, 0.0),
    ) -> TtcDecision:
        cfg = self.config
        ts = float(frame.timestamp)
        gyro_norm = math.sqrt(sum(float(v) * float(v) for v in gyro)) if all(math.isfinite(v) for v in gyro) else 999.0
        head_shaking = gyro_norm >= cfg.max_gyro_rad_s

        decisions: Dict[CorridorZone, ZoneDecision] = {}
        alert_zones: List[CorridorZone] = []
        overall = RiskLevel.CLEAR
        primary_zone: Optional[CorridorZone] = None
        min_ttc = math.inf
        min_any_ttc = math.inf
        max_closing = 0.0
        primary_score = (-1, math.inf, math.inf)  # (rank, ttc, dist)

        for zone in CorridorZone:
            reading = frame.readings.get(zone)
            track = self._tracks[zone]
            if reading is None:
                decisions[zone] = ZoneDecision(
                    zone=zone,
                    distance_m=float("nan"),
                    closing_speed_mps=0.0,
                    ttc_sec=math.inf,
                    raw_risk=RiskLevel.CLEAR,
                    confirmed_risk=RiskLevel.CLEAR,
                    alert_emitted=False,
                    suppression_reason="missing_zone",
                )
                continue

            d = reading.min_distance_m
            # 规则 1：低置信深度过滤（重置速度与锚点，避免恢复首帧算出跨时段假速度）
            if not math.isfinite(d) or d <= 0.0 or reading.valid_ratio < cfg.min_valid_ratio:
                track.last_ts = None
                track.last_dist_m = None
                track.ema_speed_mps = 0.0
                track.streak_level = RiskLevel.CLEAR
                track.streak_count = 0
                decisions[zone] = ZoneDecision(
                    zone=zone,
                    distance_m=d,
                    closing_speed_mps=0.0,
                    ttc_sec=math.inf,
                    raw_risk=RiskLevel.CLEAR,
                    confirmed_risk=RiskLevel.CLEAR,
                    alert_emitted=False,
                    suppression_reason="low_confidence_depth",
                    drop_off_risk=reading.drop_off_risk,
                )
                continue

            # 规则 2：时间戳异常跳变保护
            if track.last_ts is not None and ts <= track.last_ts:
                decisions[zone] = ZoneDecision(
                    zone=zone,
                    distance_m=d,
                    closing_speed_mps=track.ema_speed_mps,
                    ttc_sec=math.inf,
                    raw_risk=RiskLevel.CLEAR,
                    confirmed_risk=RiskLevel.CLEAR,
                    alert_emitted=False,
                    suppression_reason="non_positive_dt",
                    drop_off_risk=reading.drop_off_risk,
                )
                continue

            # 规则 3：剧烈甩头（IMU 角速度）抑制 —— 清零旧速度和位移锚点，防甩完头残留假速度
            if head_shaking:
                track.last_ts = None
                track.last_dist_m = None
                track.ema_speed_mps = 0.0
                track.streak_level = RiskLevel.CLEAR
                track.streak_count = 0
                decisions[zone] = ZoneDecision(
                    zone=zone,
                    distance_m=d,
                    closing_speed_mps=0.0,
                    ttc_sec=math.inf,
                    raw_risk=RiskLevel.CLEAR,
                    confirmed_risk=RiskLevel.CLEAR,
                    alert_emitted=False,
                    suppression_reason="head_shake_veto",
                    drop_off_risk=reading.drop_off_risk,
                )
                continue

            # 计算平滑接近速率 v = -dd/dt
            if track.last_ts is not None and track.last_dist_m is not None:
                dt = max(1e-3, ts - track.last_ts)
                inst_speed = -(d - track.last_dist_m) / dt
                # 钳位物理合理上限（防止单帧深度跳变炸出 50m/s）
                inst_speed = max(-8.0, min(8.0, inst_speed))
                alpha = max(0.05, min(1.0, cfg.speed_ema_alpha))
                track.ema_speed_mps = alpha * inst_speed + (1.0 - alpha) * track.ema_speed_mps
            else:
                track.ema_speed_mps = 0.0

            track.last_ts = ts
            track.last_dist_m = d
            closing_speed = track.ema_speed_mps
            ttc_sec = (d / closing_speed) if closing_speed >= cfg.min_closing_speed_mps else math.inf
            max_closing = max(max_closing, closing_speed)
            min_any_ttc = min(min_any_ttc, ttc_sec)

            raw_risk = self._raw_risk_for(reading, closing_speed, ttc_sec)
            suppression = ""
            confirmed = RiskLevel.CLEAR
            alert_emitted = False

            if raw_risk == RiskLevel.CLEAR:
                track.streak_level = RiskLevel.CLEAR
                track.streak_count = 0
            else:
                # 若连续处于 STOP/CAUTION 均计入连续风险帧，但升级时记录新等级
                if track.streak_level.rank > 0:
                    track.streak_count += 1
                else:
                    track.streak_count = 1
                track.streak_level = raw_risk
                need_frames = cfg.confirm_frames_stop if raw_risk == RiskLevel.STOP else cfg.confirm_frames_caution
                # 规则 4：连续帧确认
                if track.streak_count < max(1, need_frames):
                    suppression = f"unconfirmed_frames:{track.streak_count}/{need_frames}"
                else:
                    confirmed = raw_risk
                    # 规则 5：冷却期抑制（紧急升级 CAUTION -> STOP 可击穿冷却！）
                    cooldown = cfg.cooldown_sec_stop if confirmed == RiskLevel.STOP else cfg.cooldown_sec_caution
                    elapsed = ts - track.last_alert_ts
                    upgraded = confirmed.rank > track.last_alert_level.rank
                    if elapsed < cooldown and not upgraded:
                        suppression = f"cooldown_active:{cooldown - elapsed:.2f}s"
                    else:
                        alert_emitted = True
                        track.last_alert_ts = ts
                        track.last_alert_level = confirmed
                        alert_zones.append(zone)

            decisions[zone] = ZoneDecision(
                zone=zone,
                distance_m=d,
                closing_speed_mps=closing_speed,
                ttc_sec=ttc_sec,
                raw_risk=raw_risk,
                confirmed_risk=confirmed,
                alert_emitted=alert_emitted,
                suppression_reason=suppression,
                drop_off_risk=reading.drop_off_risk,
            )

            if confirmed.rank > 0:
                score = (-confirmed.rank, ttc_sec, d)
                # 选最高风险 -> 最短 TTC -> 最近距离；完全打平时优先报正前方 CENTER
                tie_prefer_center = (
                    confirmed.rank == overall.rank
                    and (ttc_sec, d) == (primary_score[1], primary_score[2])
                    and zone == CorridorZone.CENTER
                    and primary_zone != CorridorZone.CENTER
                )
                if (
                    confirmed.rank > overall.rank
                    or (confirmed.rank == overall.rank and (ttc_sec, d) < (primary_score[1], primary_score[2]))
                    or tie_prefer_center
                ):
                    overall = confirmed
                    primary_zone = zone
                    primary_score = score
                    min_ttc = ttc_sec

        strobe = compute_warning_strobe(
            frame.ambient_luma,
            overall,
            max_closing,
            min(min_ttc, min_any_ttc),
            night_luma_threshold=cfg.night_luma_threshold,
            night_fast_speed_mps=cfg.night_fast_speed_mps,
        )
        summary = self._build_summary(overall, primary_zone, min_ttc, decisions)
        decision = TtcDecision(
            timestamp=ts,
            overall_risk=overall,
            primary_zone=primary_zone,
            min_ttc_sec=min_ttc,
            zones=decisions,
            strobe=strobe,
            alert_zones=tuple(alert_zones),
            gyro_norm=gyro_norm,
            summary_text=summary,
        )
        self._last_decision = decision
        if self.audit is not None:
            self.audit.log_decision(decision)
        return decision
