"""PineSight Pro 隐藏大招：Odradek 开放词表 3D 雷达。

融合 `nn.YOLOWorld` 开放词表检测 + `YOLO26Depth` 真实米数 + `ImuTracker` 陀螺仪准星 HUD：
- 锁定目标后越靠近声纳脉冲与 `B25` 战术灯频闪越急促；
- 兼容板端无自定义文本 feature 或缺少模型时的优雅回退（退至中心准星测距雷达），
  确保零道具开机即跑不崩。
"""

from __future__ import annotations

import math
import os
import struct
import tempfile
import wave
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any, List, Optional, Sequence, Tuple

try:
    from pinecore.config import MODEL_PATHS
    from pinecore.hardware import sample_depth_median
except ImportError:  # pragma: no cover
    MODEL_PATHS = {
        "yolo_world_4": "/root/models/yolo-world_4_class.mud",
        "yolo_world_1": "/root/models/yolo-world_1_class.mud",
    }
    sample_depth_median = None  # type: ignore[assignment]


DEFAULT_RADAR_LABELS = ("cup", "keys", "phone", "bottle")


@dataclass(frozen=True)
class PulsePattern:
    """声纳脉冲与 B25 战术灯频闪节奏。"""

    active: bool
    interval_sec: float
    tone_hz: float
    duration_ms: int
    light_duty: float


@dataclass(frozen=True)
class RadarDetection:
    """雷达探测到的 3D 开放词表目标。"""

    label: str
    cx: int
    cy: int
    w: int
    h: int
    score: float
    distance_m: float
    bearing_hint: str


@dataclass(frozen=True)
class RadarState:
    """单帧 Odradek 雷达输出状态。"""

    mode_label: str
    backend_ready: bool
    target_label: str
    locked: bool
    reticle_xy: Tuple[int, int]
    distance_m: float
    pulse: PulsePattern
    detections: Tuple[RadarDetection, ...] = ()
    status_hint: str = ""


def compute_odradek_pulse(
    distance_m: float,
    *,
    locked: bool = True,
    near_m: float = 0.4,
    far_m: float = 4.0,
) -> PulsePattern:
    """根据锁定目标距离计算声纳脉冲与 B25 战术灯频闪节奏。

    - 未锁定：低频待机呼吸节奏；
    - 已锁定：距离越近，脉冲间隔单调缩短（1.25s -> 0.12s）、音调升高（520Hz -> 1600Hz）、
      灯效占空比增强（22% -> 100%）。
    """
    if not locked or not math.isfinite(distance_m) or distance_m <= 0.0:
        return PulsePattern(active=False, interval_sec=1.8, tone_hz=420.0, duration_ms=45, light_duty=0.0)

    span = max(0.2, float(far_m) - float(near_m))
    # norm: 0.0 = 极近, 1.0 = 远
    norm = max(0.0, min(1.0, (float(distance_m) - float(near_m)) / span))
    # 二次曲线让 1.5m 内急促感更明显，戏剧张力极强
    eased = norm * norm
    interval = 0.12 + eased * (1.25 - 0.12)
    tone_hz = 1600.0 - norm * (1600.0 - 520.0)
    duration_ms = round(35 + (1.0 - norm) * 45)
    light_duty = round(100.0 - norm * 78.0, 1)
    return PulsePattern(
        active=True,
        interval_sec=round(interval, 3),
        tone_hz=round(tone_hz, 1),
        duration_ms=int(duration_ms),
        light_duty=max(0.0, min(100.0, light_duty)),
    )


def reticle_offset(
    roll_deg: float,
    pitch_deg: float,
    *,
    width: int = 640,
    height: int = 480,
    max_shift_px: float = 54.0,
) -> Tuple[int, int]:
    """根据 IMU 姿态计算陀螺仪稳定准星屏幕坐标。"""
    cx = width // 2
    cy = height // 2
    r = float(roll_deg) if math.isfinite(roll_deg) else 0.0
    p = float(pitch_deg) if math.isfinite(pitch_deg) else 0.0
    ox = round(max(-max_shift_px, min(max_shift_px, (r / 30.0) * max_shift_px)))
    oy = round(max(-max_shift_px, min(max_shift_px, (-p / 30.0) * max_shift_px)))
    return (max(20, min(width - 20, cx + ox)), max(20, min(height - 20, cy + oy)))


def _bearing_text(cx: int, cy: int, width: int, height: int) -> str:
    dx = cx - width * 0.5
    dy = cy - height * 0.5
    parts: List[str] = []
    if abs(dx) > width * 0.12:
        parts.append("偏左" if dx < 0 else "偏右")
    if abs(dy) > height * 0.16:
        parts.append("偏上" if dy < 0 else "偏下")
    return "".join(parts) if parts else "正前"


def generate_sonar_beep_wav(
    output_path: str | Path,
    *,
    freq_hz: float = 880.0,
    duration_ms: int = 60,
    sample_rate: int = 16000,
    volume: float = 0.45,
) -> Path:
    """用纯 Python 标准库生成带淡入淡出包络的 PCM 声纳蜂鸣 WAV（免外置素材）。"""
    out = Path(output_path)
    out.parent.mkdir(parents=True, exist_ok=True)
    sr = max(8000, int(sample_rate))
    freq = max(120.0, min(sr * 0.4, float(freq_hz)))
    dur_ms = max(15, min(500, int(duration_ms)))
    n_samples = int(sr * dur_ms / 1000.0)
    amp = max(0.05, min(0.95, float(volume))) * 32767.0
    fade = max(8, min(n_samples // 4, int(sr * 0.008)))

    buf = bytearray()
    omega = 2.0 * math.pi * freq / sr
    for i in range(n_samples):
        env = 1.0
        if i < fade:
            env = i / fade
        elif i >= n_samples - fade:
            env = (n_samples - 1 - i) / fade
        val = int(round(amp * env * math.sin(omega * i)))
        buf.extend(struct.pack("<h", max(-32768, min(32767, val))))

    with tempfile.NamedTemporaryFile(
        mode="wb",
        prefix=".sonar-",
        suffix=".wav",
        dir=out.parent,
        delete=False,
    ) as tmp:
        tmp_path = Path(tmp.name)
    try:
        with wave.open(str(tmp_path), "wb") as wf:
            wf.setnchannels(1)
            wf.setsampwidth(2)
            wf.setframerate(sr)
            wf.writeframes(bytes(buf))
        os.replace(tmp_path, out)
    except Exception:
        if tmp_path.exists():
            tmp_path.unlink()
        raise
    return out


class OdradekRadar:
    """Odradek 开放词表 3D 雷达（自动兼容 YOLOWorld 可用/不可用场景）。"""

    def __init__(
        self,
        *,
        labels: Sequence[str] = DEFAULT_RADAR_LABELS,
        detector: Any = None,
        width: int = 640,
        height: int = 480,
    ) -> None:
        self.labels = [str(x).strip() for x in labels if str(x).strip()] or list(DEFAULT_RADAR_LABELS)
        self._detector = detector
        self._target_idx = 0
        self.width = int(width)
        self.height = int(height)
        self._last_beep_ts: float = -1e9
        self._mode_label = "中心准星雷达（回退）"
        self._backend_ready = detector is not None
        self._labels_verified = bool(detector is not None and getattr(detector, "labels", None))
        if detector is not None:
            self._mode_label = "YOLOWorld 开放词表" if self._labels_verified else "YOLOWorld（标签未校验，回退准星）"

    @property
    def target_label(self) -> str:
        return self.labels[self._target_idx % len(self.labels)]

    def cycle_target(self) -> str:
        self._target_idx = (self._target_idx + 1) % len(self.labels)
        return self.target_label

    def try_load_board_model(self) -> bool:
        """尝试在真机加载 YOLOWorld 开放词表模型（优先匹配官方 text_feature + labels 签名）。"""
        if self._detector is not None:
            return self._labels_verified
        candidates = (
            MODEL_PATHS.get("yolo_world_4", "/root/models/yolo-world_4_class.mud"),
            MODEL_PATHS.get("yolo_world_1", "/root/models/yolo-world_1_class.mud"),
        )
        existing = next((p for p in candidates if Path(p).is_file()), None)
        if not existing:
            self._mode_label = "中心准星雷达（无词表模型）"
            self._backend_ready = False
            self._labels_verified = False
            return False
        # 查找与官方 Sipeed 文档一致的配套 text_feature.bin 与 labels.txt
        model_dir = Path(existing).parent
        stem = Path(existing).stem
        feat_candidates = (
            model_dir / f"{stem}_person.bin",
            model_dir / f"{stem}_feature.bin",
            model_dir / "yolo_4_class_feature.bin",
            model_dir / "yolo_1_class_feature.bin",
        )
        lbl_candidates = (
            model_dir / f"{stem}_person.txt",
            model_dir / f"{stem}_labels.txt",
            model_dir / "labels.txt",
        )
        feat_path = next((str(p) for p in feat_candidates if p.is_file()), None)
        lbl_path = next((str(p) for p in lbl_candidates if p.is_file()), None)
        try:
            from maix import nn  # type: ignore

            if feat_path and lbl_path:
                model = nn.YOLOWorld(model=existing, text_feature=feat_path, labels=lbl_path, dual_buff=True)
                self._detector = model
                self._backend_ready = True
                self._labels_verified = bool(getattr(model, "labels", None))
                self._mode_label = "YOLOWorld 开放词表" if self._labels_verified else "YOLOWorld（默认准星）"
                return self._labels_verified

            model = nn.YOLOWorld(existing, dual_buff=True)
            model_labels = getattr(model, "labels", None)
            if model_labels:
                self._detector = model
                self._backend_ready = True
                self._labels_verified = True
                self._mode_label = "YOLOWorld（默认类别）"
                return True
            if hasattr(model, "learn") and callable(model.learn):
                try:
                    model.learn(self.labels)
                    self._detector = model
                    self._backend_ready = True
                    self._labels_verified = True
                    self._mode_label = "YOLOWorld 开放词表"
                    return True
                except Exception:
                    pass
            # 无配套特征文件且无内置 labels：绝不把用户预设词表张冠李戴给未知 class_id
            self._detector = None
            self._backend_ready = False
            self._labels_verified = False
            self._mode_label = "中心准星雷达（缺词表特征）"
            return False
        except Exception:
            self._detector = None
            self._backend_ready = False
            self._labels_verified = False
            self._mode_label = "中心准星雷达（回退）"
            return False

    def should_emit_beep(self, pattern: PulsePattern, now_ts: float) -> bool:
        if not pattern.active:
            return False
        if (now_ts - self._last_beep_ts) >= pattern.interval_sec:
            self._last_beep_ts = now_ts
            return True
        return False

    def update(
        self,
        cam_img: Any,
        depth_model: Any,
        depth_tensor: Any,
        *,
        roll_deg: float = 0.0,
        pitch_deg: float = 0.0,
        fit: Any = None,
    ) -> RadarState:
        reticle = reticle_offset(roll_deg, pitch_deg, width=self.width, height=self.height)
        detections: List[RadarDetection] = []

        if self._detector is not None and self._labels_verified and cam_img is not None and sample_depth_median is not None:
            try:
                objs = self._detector.detect(cam_img, conf_th=0.45, iou_th=0.45)
            except Exception:
                objs = []
            model_labels = getattr(self._detector, "labels", None)
            if model_labels:
                for obj in objs or []:
                    cid = int(getattr(obj, "class_id", -1))
                    if not (0 <= cid < len(model_labels)):
                        continue
                    cx = max(0, min(self.width - 1, int(obj.x + obj.w * 0.5)))
                    cy = max(0, min(self.height - 1, int(obj.y + obj.h * 0.5)))
                    dist = sample_depth_median(
                        depth_model,
                        depth_tensor,
                        cx,
                        cy,
                        self.width,
                        self.height,
                        radius_px=6,
                        grid=3,
                        fit=fit,
                    )
                    lbl = str(model_labels[cid])
                    detections.append(
                        RadarDetection(
                            label=lbl,
                            cx=cx,
                            cy=cy,
                            w=int(obj.w),
                            h=int(obj.h),
                            score=float(getattr(obj, "score", 0.0)),
                            distance_m=dist,
                            bearing_hint=_bearing_text(cx, cy, self.width, self.height),
                        )
                    )

        # 若检测到匹配目标词则锁定最近目标，否则回退至准星中心真实深度测距
        target_lbl = self.target_label.lower()
        matched = [d for d in detections if d.label.lower() == target_lbl and math.isfinite(d.distance_m)]
        if matched:
            best = min(matched, key=lambda d: d.distance_m)
            pulse = compute_odradek_pulse(best.distance_m, locked=True)
            return RadarState(
                mode_label=self._mode_label,
                backend_ready=self._backend_ready,
                target_label=self.target_label,
                locked=True,
                reticle_xy=(best.cx, best.cy),
                distance_m=best.distance_m,
                pulse=pulse,
                detections=tuple(detections),
                status_hint=f"锁定 {best.label} {best.bearing_hint} {best.distance_m:.2f}m",
            )

        # 回退：对准陀螺仪准星中心采样真实深度，零道具下一样可用！
        center_dist = float("nan")
        if depth_model is not None and depth_tensor is not None and sample_depth_median is not None:
            center_dist = sample_depth_median(
                depth_model,
                depth_tensor,
                reticle[0],
                reticle[1],
                self.width,
                self.height,
                radius_px=10,
                grid=3,
                fit=fit,
            )
        locked_fallback = math.isfinite(center_dist) and center_dist > 0.0
        pulse = compute_odradek_pulse(center_dist, locked=locked_fallback)
        hint = (
            f"准星测距 {center_dist:.2f}m（寻:{self.target_label}）"
            if locked_fallback
            else f"搜索 {self.target_label} 中..."
        )
        return RadarState(
            mode_label=self._mode_label,
            backend_ready=self._backend_ready,
            target_label=self.target_label,
            locked=locked_fallback,
            reticle_xy=reticle,
            distance_m=center_dist,
            pulse=pulse,
            detections=tuple(detections),
            status_hint=hint,
        )
