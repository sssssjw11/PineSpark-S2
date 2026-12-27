"""PineLockOn 四维物理哨兵判定引擎（纯 Python，配合 MixFormerV2 任意物体追踪）。

四维告警维度：
1. `fence_breach` — 电子围栏越界（目标中心离开安全区）
2. `moved`        — 静止防移动（目标中心位移超阈值）
3. `swelled`      — 溢锅/形变膨胀（目标面积比基准膨胀 >= 阈值）
4. `lost`         — 目标丢失/遮挡（连续丢帧达到阈值）
"""

from __future__ import annotations

import math
import time
from collections import deque
from dataclasses import dataclass
from typing import Any, Deque, Dict, List, Optional, Tuple

BBox = Tuple[int, int, int, int]   # (x, y, w, h)

PRESET_PROFILES: Dict[str, Dict[str, Any]] = {
    "boil_watch": {
        "label": "溢锅看护",
        "desc": "面积暴涨 ≥1.42× 或越灶口报警",
        "move_px": 95.0,
        "area_ratio_max": 1.42,
        "lost_frames": 8,
        "check_fence": True,
        "check_moved": False,
        "check_swelled": True,
        "fence_norm": (0.20, 0.14, 0.80, 0.88),
    },
    "desk_guard": {
        "label": "桌面防盗",
        "desc": "位移 ≥38px 或连续丢锁报警",
        "move_px": 38.0,
        "area_ratio_max": 2.20,
        "lost_frames": 6,
        "check_fence": True,
        "check_moved": True,
        "check_swelled": False,
        "fence_norm": (0.12, 0.12, 0.88, 0.88),
    },
    "pet_fence": {
        "label": "萌宠禁区",
        "desc": "宠物越出安全电子围栏报警",
        "move_px": 240.0,
        "area_ratio_max": 3.00,
        "lost_frames": 10,
        "check_fence": True,
        "check_moved": False,
        "check_swelled": False,
        "fence_norm": (0.18, 0.18, 0.82, 0.82),
    },
    "print_watch": {
        "label": "打印监工",
        "desc": "模型偏移或膨胀异常立即预警",
        "move_px": 56.0,
        "area_ratio_max": 1.55,
        "lost_frames": 7,
        "check_fence": True,
        "check_moved": True,
        "check_swelled": True,
        "fence_norm": (0.16, 0.16, 0.84, 0.86),
    },
}

ALERT_ZH: Dict[str, str] = {
    "fence_breach": "越界告警",
    "moved": "位移告警",
    "swelled": "膨胀/溢锅",
    "lost": "目标丢失",
}


@dataclass(frozen=True)
class SentinelAlert:
    alert_id: int
    ts: float
    kind: str
    preset: str
    message: str
    score: float
    bbox: Optional[BBox]

    def to_dict(self) -> Dict[str, Any]:
        return {
            "alert_id": self.alert_id,
            "ts": round(self.ts, 1),
            "kind": self.kind,
            "kind_zh": ALERT_ZH.get(self.kind, self.kind),
            "preset": self.preset,
            "message": self.message,
            "score": round(self.score, 2),
            "bbox": list(self.bbox) if self.bbox else None,
        }


@dataclass(frozen=True)
class SentinelStatus:
    state: str                 # "idle" | "tracking" | "alert"
    preset: str
    preset_label: str
    bbox: Optional[BBox]
    fence: BBox
    score: float
    displacement_px: float
    area_ratio: float
    lost_streak: int
    active_alert: Optional[SentinelAlert]
    new_alert: Optional[SentinelAlert]


def compute_fence_rect(preset_key: str, frame_w: int = 640, frame_h: int = 480) -> BBox:
    prof = PRESET_PROFILES.get(preset_key, PRESET_PROFILES["boil_watch"])
    x1, y1, x2, y2 = prof["fence_norm"]
    rx = round(frame_w * x1)
    ry = round(frame_h * y1)
    rw = max(60, round(frame_w * (x2 - x1)))
    rh = max(60, round(frame_h * (y2 - y1)))
    return (rx, ry, rw, rh)


def _center(box: BBox) -> Tuple[float, float]:
    return (box[0] + box[2] * 0.5, box[1] + box[3] * 0.5)


class LockOnSentinel:
    """带连续帧防抖（2 帧）与冷却防风暴（4.0s）的四维哨兵状态机。"""

    def __init__(
        self,
        *,
        preset: str = "boil_watch",
        frame_w: int = 640,
        frame_h: int = 480,
        confirm_frames: int = 2,
        cooldown_sec: float = 4.0,
    ) -> None:
        self.frame_w = int(frame_w)
        self.frame_h = int(frame_h)
        self.preset = preset if preset in PRESET_PROFILES else "boil_watch"
        self.confirm_frames = max(1, int(confirm_frames))
        self.cooldown_sec = max(0.5, float(cooldown_sec))

        self.armed: bool = False
        self.init_bbox: Optional[BBox] = None
        self.init_area: float = 1.0
        self.fence: BBox = compute_fence_rect(self.preset, self.frame_w, self.frame_h)
        self.trail: Deque[Tuple[int, int]] = deque(maxlen=18)
        self.alerts: Deque[SentinelAlert] = deque(maxlen=24)

        self._alert_seq = 0
        self._lost_streak = 0
        self._pending_kind: str = ""
        self._pending_count: int = 0
        self._last_alert_ts: float = -1e9
        self.active_alert: Optional[SentinelAlert] = None
        self.last_bbox: Optional[BBox] = None
        self.last_score: float = 0.0

    def set_preset(self, preset_key: str) -> None:
        if preset_key in PRESET_PROFILES:
            self.preset = preset_key
            self.fence = compute_fence_rect(preset_key, self.frame_w, self.frame_h)
            self._pending_kind = ""
            self._pending_count = 0

    def arm(self, init_bbox: BBox, *, now: Optional[float] = None) -> None:
        x, y, w, h = (int(v) for v in init_bbox)
        w = max(16, min(self.frame_w, w))
        h = max(16, min(self.frame_h, h))
        x = max(0, min(self.frame_w - w, x))
        y = max(0, min(self.frame_h - h, y))
        self.init_bbox = (x, y, w, h)
        self.last_bbox = self.init_bbox
        self.init_area = float(max(1, w * h))
        self.last_score = 1.0
        self.armed = True
        self._lost_streak = 0
        self._pending_kind = ""
        self._pending_count = 0
        self.active_alert = None
        self.trail.clear()
        cx, cy = _center(self.init_bbox)
        self.trail.append((round(cx), round(cy)))
        if now is not None:
            self._last_alert_ts = float(now) - self.cooldown_sec

    def disarm(self) -> None:
        self.armed = False
        self.init_bbox = None
        self.last_bbox = None
        self.active_alert = None
        self._lost_streak = 0
        self._pending_kind = ""
        self._pending_count = 0
        self.trail.clear()

    def acknowledge(self) -> None:
        self.active_alert = None
        self._pending_kind = ""
        self._pending_count = 0

    def _emit(self, kind: str, message: str, score: float, bbox: Optional[BBox], now: float) -> SentinelAlert:
        self._alert_seq += 1
        alert = SentinelAlert(
            alert_id=self._alert_seq,
            ts=float(now),
            kind=kind,
            preset=self.preset,
            message=message,
            score=float(score),
            bbox=bbox,
        )
        self.active_alert = alert
        self.alerts.append(alert)
        self._last_alert_ts = float(now)
        return alert

    def update(
        self,
        bbox: Optional[BBox],
        score: float,
        now: Optional[float] = None,
    ) -> SentinelStatus:
        cur = time.time() if now is None else float(now)
        prof = PRESET_PROFILES[self.preset]
        if not self.armed or self.init_bbox is None:
            return SentinelStatus(
                state="idle",
                preset=self.preset,
                preset_label=str(prof["label"]),
                bbox=None,
                fence=self.fence,
                score=0.0,
                displacement_px=0.0,
                area_ratio=1.0,
                lost_streak=0,
                active_alert=None,
                new_alert=None,
            )

        self.last_score = max(0.0, min(1.0, float(score)))
        disp_px = 0.0
        area_ratio = 1.0
        trig_kind = ""
        trig_msg = ""

        if bbox is None or self.last_score < 0.20:
            self._lost_streak += 1
            if self._lost_streak >= int(prof["lost_frames"]):
                trig_kind = "lost"
                trig_msg = f"目标已连续丢失 {self._lost_streak} 帧"
        else:
            self._lost_streak = 0
            bx, by, bw, bh = (int(v) for v in bbox)
            bw = max(4, bw)
            bh = max(4, bh)
            self.last_bbox = (bx, by, bw, bh)
            cx, cy = _center(self.last_bbox)
            self.trail.append((round(cx), round(cy)))
            ix, iy = _center(self.init_bbox)
            disp_px = math.hypot(cx - ix, cy - iy)
            area_ratio = (bw * bh) / max(1.0, self.init_area)

            fx, fy, fw, fh = self.fence
            in_fence = (fx <= cx <= fx + fw) and (fy <= cy <= fy + fh)
            if prof["check_swelled"] and area_ratio >= float(prof["area_ratio_max"]):
                trig_kind = "swelled"
                trig_msg = f"目标膨胀至 {area_ratio:.2f}×（疑溢锅/变形）"
            elif prof["check_fence"] and not in_fence:
                trig_kind = "fence_breach"
                trig_msg = f"目标已越出「{prof['label']}」电子围栏"
            elif prof["check_moved"] and disp_px >= float(prof["move_px"]):
                trig_kind = "moved"
                trig_msg = f"目标位移 {disp_px:.0f}px（超阈值 {prof['move_px']:.0f}px）"

        new_alert: Optional[SentinelAlert] = None
        if trig_kind:
            if trig_kind == self._pending_kind:
                self._pending_count += 1
            else:
                self._pending_kind = trig_kind
                self._pending_count = 1
            need = 1 if trig_kind == "lost" else self.confirm_frames
            if self._pending_count >= need and (cur - self._last_alert_ts) >= self.cooldown_sec:
                new_alert = self._emit(trig_kind, trig_msg, self.last_score, self.last_bbox, cur)
                self._pending_count = 0
        else:
            self._pending_kind = ""
            self._pending_count = 0

        state = "alert" if self.active_alert is not None else "tracking"
        return SentinelStatus(
            state=state,
            preset=self.preset,
            preset_label=str(prof["label"]),
            bbox=self.last_bbox,
            fence=self.fence,
            score=self.last_score,
            displacement_px=disp_px,
            area_ratio=area_ratio,
            lost_streak=self._lost_streak,
            active_alert=self.active_alert,
            new_alert=new_alert,
        )
