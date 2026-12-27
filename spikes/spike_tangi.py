"""PineTangi Spike：万物皆旋钮（连续角解缠追踪）+ 掌心触控板（手掌局部坐标系）。

核心算法组件（纯标准库 + numpy + cv2，零 PIL）：
1. `TangibleKnobTracker`：从任意非圆形实物 ROI 提取主轴角（二阶中心矩 PCA），
   连续角度解缠（`unwrap`，消除 ±90° / ±180° 翻转跳变）+ EMA 平滑 + 滞回死区齿感步进 `tick(+1/-1)`，
   可无缝衔接 `pinecore.hid_bridge.HidBridge(dry_run=True)`；
2. `PalmpadTracker`：基于左手掌 4 个骨骼锚点（腕 `0`、食指 MCP `5`、中指 MCP `9`、小指 MCP `17`）
   构建旋转/缩放不变的 2D 掌心局部坐标系，依据指尖速度骤降与停留时长判别 `idle / hover / tap / drag`；
3. `run_benchmark()`：合成旋转物体 `0° → +240° → +120°`（含跨 180° 与光照抖动）与掌心交互基准，
   输出高清暗色工程仪表板 `artifacts/spikes/tangi_tracking.png`。
"""

from __future__ import annotations

import math
import time
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any, Dict, List, Optional, Sequence, Tuple

import cv2
import numpy as np

from pinecore.hid_bridge import (
    BTN_LEFT,
    BTN_NONE,
    HidBridge,
    KEY_DOWN,
    KEY_UP,
    MOD_NONE,
    RecordingTransport,
)

from . import (
    PALETTE_RGB,
    draw_badge,
    draw_chart_axes,
    draw_legend,
    draw_rounded_panel,
    plot_polyline,
    rgb_to_bgr,
    save_png_unicode,
)


def wrap_angle_delta(delta_deg: float, period_deg: float = 180.0) -> float:
    """将角度增量折叠到最小有向区间 `(-period/2, +period/2]`，防止周期边界跳变。"""
    p = float(period_deg)
    if p <= 0.0:
        raise ValueError(f"period_deg 必须为正数，实际 {period_deg}")
    half = 0.5 * p
    wrapped = (float(delta_deg) + half) % p - half
    if wrapped <= -half:
        wrapped += p
    return wrapped


@dataclass(frozen=True)
class KnobObservation:
    raw_angle_deg: float
    unwrapped_deg: float
    smoothed_deg: float
    delta_deg: float
    tick: int  # +1, -1, or 0
    total_ticks: int
    centroid_xy: Tuple[float, float]
    slider_delta_px: float
    tap_triggered: bool
    axis_ratio: float


class TangibleKnobTracker:
    """任意实物旋转主轴角提取、连续解缠与滞回齿感步进器。"""

    def __init__(
        self,
        *,
        period_deg: float = 180.0,
        ema_alpha: float = 0.45,
        step_deg: float = 15.0,
        hysteresis_deg: float = 3.0,
        max_step_deg: float = 55.0,
        min_axis_ratio: float = 1.15,
        tap_area_jump_ratio: float = 0.28,
        hid_bridge: Optional[HidBridge] = None,
        hid_mode: str = "keyboard",
    ) -> None:
        if period_deg not in (180.0, 360.0):
            raise ValueError(f"period_deg 仅支持 180.0 或 360.0，收到 {period_deg}")
        if not 0.05 <= ema_alpha <= 1.0:
            raise ValueError(f"ema_alpha 必须在 [0.05, 1.0]，实际 {ema_alpha}")
        if step_deg <= 0.0:
            raise ValueError(f"step_deg 必须为正数，实际 {step_deg}")

        self.period_deg = float(period_deg)
        self.ema_alpha = float(ema_alpha)
        self.step_deg = float(step_deg)
        self.hysteresis_deg = max(0.0, min(float(hysteresis_deg), self.step_deg * 0.45))
        self.max_step_deg = float(max_step_deg)
        self.min_axis_ratio = float(min_axis_ratio)
        self.tap_area_jump_ratio = float(tap_area_jump_ratio)
        self.hid_bridge = hid_bridge
        self.hid_mode = hid_mode

        self._initialized = False
        self._origin_raw_deg = 0.0
        self._unwrapped_deg = 0.0
        self._smoothed_deg = 0.0
        self._detent_anchor_deg = 0.0
        self._last_tick_dir = 0
        self._total_ticks = 0
        self._origin_cx = 0.0
        self._ema_area = 0.0
        self._prev_tap = False
        self.hid_events_sent = 0

    def reset(self) -> None:
        self._initialized = False
        self._origin_raw_deg = 0.0
        self._unwrapped_deg = 0.0
        self._smoothed_deg = 0.0
        self._detent_anchor_deg = 0.0
        self._last_tick_dir = 0
        self._total_ticks = 0
        self._origin_cx = 0.0
        self._ema_area = 0.0
        self._prev_tap = False
        self.hid_events_sent = 0

    @staticmethod
    def extract_object_pose(
        frame_bgr: np.ndarray,
        *,
        roi: Optional[Tuple[int, int, int, int]] = None,
        mask: Optional[np.ndarray] = None,
        min_contrast: float = 18.0,
    ) -> Tuple[float, Tuple[float, float], float, float]:
        """从图像帧或前景掩码提取物体二阶中心矩主轴角（deg in [0, 180)）、质心、面积与长短轴比。"""
        if mask is not None:
            bin_mask = (mask > 0).astype(np.uint8) * 255
            ox, oy = 0, 0
        else:
            if frame_bgr is None or frame_bgr.ndim < 2:
                raise ValueError("无效图像输入")
            gray = cv2.cvtColor(frame_bgr, cv2.COLOR_BGR2GRAY) if frame_bgr.ndim == 3 else frame_bgr
            h, w = gray.shape[:2]
            if roi is not None:
                ox, oy, rw, rh = roi
                patch = gray[max(0, oy) : min(h, oy + rh), max(0, ox) : min(w, ox + rw)]
            else:
                ox, oy = 0, 0
                patch = gray
            blur = cv2.GaussianBlur(patch, (5, 5), 0.9)
            # Otsu 自适应阈值对全局光照抖动天然鲁棒，但需过滤纯噪声空桌面
            _, bin_mask = cv2.threshold(blur, 0, 255, cv2.THRESH_BINARY + cv2.THRESH_OTSU)
            # 若前景反色（四角多为白说明背景更亮），则反转掩码
            corners = [
                int(bin_mask[0, 0]),
                int(bin_mask[0, -1]),
                int(bin_mask[-1, 0]),
                int(bin_mask[-1, -1]),
            ]
            if sum(1 for c in corners if c > 127) >= 3:
                bin_mask = cv2.bitwise_not(bin_mask)
            fg_pixels = blur[bin_mask > 127]
            bg_pixels = blur[bin_mask <= 127]
            if fg_pixels.size == 0 or bg_pixels.size == 0:
                raise ValueError("画面中未检测到实物前景轮廓")
            contrast = abs(float(np.mean(fg_pixels)) - float(np.mean(bg_pixels)))
            if contrast < float(min_contrast):
                raise ValueError(f"前景背景对比度不足 ({contrast:.1f} < {min_contrast:.1f})，疑似空桌面")
            kernel = cv2.getStructuringElement(cv2.MORPH_ELLIPSE, (3, 3))
            bin_mask = cv2.morphologyEx(bin_mask, cv2.MORPH_OPEN, kernel)
            bin_mask = cv2.morphologyEx(bin_mask, cv2.MORPH_CLOSE, kernel)

        contours, _ = cv2.findContours(bin_mask, cv2.RETR_EXTERNAL, cv2.CHAIN_APPROX_NONE)
        if not contours:
            raise ValueError("画面中未检测到实物前景轮廓")
        largest = max(contours, key=cv2.contourArea)
        m = cv2.moments(largest)
        area = float(m["m00"])
        if area < 25.0:
            raise ValueError(f"前景轮廓面积过小: {area:.1f}")

        cx = float(m["m10"] / area) + ox
        cy = float(m["m01"] / area) + oy
        mu20 = float(m["mu20"]) / area
        mu02 = float(m["mu02"]) / area
        mu11 = float(m["mu11"]) / area

        # 二阶中心矩特征值求长短轴比（避免近似正圆物体轴角退化）
        diff = mu20 - mu02
        root = math.hypot(diff, 2.0 * mu11)
        lam1 = max(1e-9, 0.5 * (mu20 + mu02 + root))
        lam2 = max(1e-9, 0.5 * (mu20 + mu02 - root))
        axis_ratio = math.sqrt(lam1 / lam2)

        # PCA 主轴角：0.5 * atan2(2*mu11, mu20 - mu02) 映射到 [0, 180)
        angle_rad = 0.5 * math.atan2(2.0 * mu11, diff)
        angle_deg = math.degrees(angle_rad) % 180.0
        return angle_deg, (cx, cy), area, axis_ratio

    def _emit_hid_tick(self, tick: int) -> None:
        if self.hid_bridge is None or tick == 0:
            return
        step_dir = 1 if tick > 0 else -1
        for _ in range(abs(int(tick))):
            if self.hid_mode == "wheel":
                self.hid_bridge.move_pointer(320, 240, width=640, height=480, buttons=BTN_NONE, wheel=step_dir * 2)
            else:
                key = KEY_UP if step_dir > 0 else KEY_DOWN
                self.hid_bridge.tap_combo(MOD_NONE, key, sleep_fn=None)
            self.hid_events_sent += 1

    def update_angle(
        self,
        raw_angle_deg: float,
        *,
        centroid_xy: Tuple[float, float] = (0.0, 0.0),
        area: float = 1000.0,
        axis_ratio: float = 2.0,
    ) -> KnobObservation:
        """更新单帧角度测量值，执行连续解缠、平滑与滞回齿感步进。"""
        raw = float(raw_angle_deg) % self.period_deg
        cx, cy = float(centroid_xy[0]), float(centroid_xy[1])

        if not self._initialized:
            self._initialized = True
            self._origin_raw_deg = raw
            self._unwrapped_deg = 0.0
            self._smoothed_deg = 0.0
            self._detent_anchor_deg = 0.0
            self._origin_cx = cx
            self._ema_area = max(1.0, float(area))
            return KnobObservation(
                raw_angle_deg=raw,
                unwrapped_deg=0.0,
                smoothed_deg=0.0,
                delta_deg=0.0,
                tick=0,
                total_ticks=0,
                centroid_xy=(cx, cy),
                slider_delta_px=0.0,
                tap_triggered=False,
                axis_ratio=float(axis_ratio),
            )

        # 相对上一个解缠位置的最小周期角差（无缝跨 90°/180° 边界）
        prev_expected_raw = (self._origin_raw_deg + self._unwrapped_deg) % self.period_deg
        delta = wrap_angle_delta(raw - prev_expected_raw, period_deg=self.period_deg)

        # 若长短轴接近正圆或瞬时毛刺超过最大角速度，拒绝极端跳变以防误触发
        if axis_ratio < self.min_axis_ratio or abs(delta) > self.max_step_deg:
            delta = 0.0

        self._unwrapped_deg += delta
        prev_smooth = self._smoothed_deg
        self._smoothed_deg = prev_smooth + self.ema_alpha * (self._unwrapped_deg - prev_smooth)

        # 滞回齿感步进（多步即时跟进，彻底消除高速旋转停手后的“幽灵续转”；反向须额外克服 hysteresis_deg）
        tick = 0
        while True:
            diff_from_anchor = self._smoothed_deg - self._detent_anchor_deg
            pos_thresh = self.step_deg + (self.hysteresis_deg if self._last_tick_dir < 0 else 0.0)
            neg_thresh = self.step_deg + (self.hysteresis_deg if self._last_tick_dir > 0 else 0.0)
            if diff_from_anchor >= pos_thresh:
                tick += 1
                self._detent_anchor_deg += self.step_deg
                self._last_tick_dir = 1
            elif diff_from_anchor <= -neg_thresh:
                tick -= 1
                self._detent_anchor_deg -= self.step_deg
                self._last_tick_dir = -1
            else:
                break

        if tick != 0:
            self._total_ticks += tick
            self._emit_hid_tick(tick)

        # 面积突变拍击判定（上升沿触发一次）
        area_ratio = abs(float(area) - self._ema_area) / max(1.0, self._ema_area)
        is_tap_now = area_ratio >= self.tap_area_jump_ratio
        tap_triggered = bool(is_tap_now and not self._prev_tap)
        self._prev_tap = is_tap_now
        self._ema_area = 0.85 * self._ema_area + 0.15 * max(1.0, float(area))

        return KnobObservation(
            raw_angle_deg=raw,
            unwrapped_deg=self._unwrapped_deg,
            smoothed_deg=self._smoothed_deg,
            delta_deg=delta,
            tick=tick,
            total_ticks=self._total_ticks,
            centroid_xy=(cx, cy),
            slider_delta_px=cx - self._origin_cx,
            tap_triggered=tap_triggered,
            axis_ratio=float(axis_ratio),
        )

    def update_frame(
        self,
        frame_bgr: np.ndarray,
        *,
        roi: Optional[Tuple[int, int, int, int]] = None,
        mask: Optional[np.ndarray] = None,
    ) -> KnobObservation:
        raw_deg, centroid, area, axis_ratio = self.extract_object_pose(frame_bgr, roi=roi, mask=mask)
        return self.update_angle(raw_deg, centroid_xy=centroid, area=area, axis_ratio=axis_ratio)


@dataclass(frozen=True)
class PalmAnchors:
    """左手掌 4 个核心骨骼锚点（对应 HandLandmarks 索引 0, 5, 9, 17）。"""

    wrist: Tuple[float, float]
    index_mcp: Tuple[float, float]
    middle_mcp: Tuple[float, float]
    pinky_mcp: Tuple[float, float]

    @classmethod
    def from_landmarks_21(cls, points: Sequence[Sequence[float]]) -> "PalmAnchors":
        if len(points) < 18:
            raise ValueError(f"HandLandmarks 至少需要 18 个点，实际 {len(points)}")
        return cls(
            wrist=(float(points[0][0]), float(points[0][1])),
            index_mcp=(float(points[5][0]), float(points[5][1])),
            middle_mcp=(float(points[9][0]), float(points[9][1])),
            pinky_mcp=(float(points[17][0]), float(points[17][1])),
        )


@dataclass(frozen=True)
class PalmpadEvent:
    timestamp_sec: float
    state: str  # "idle" | "hover" | "tap" | "drag"
    event: str  # "" | "tap" | "drag_start" | "drag_move" | "drag_end"
    u: float
    v: float
    du: float
    dv: float
    speed_norm_per_sec: float
    in_palm_bounds: bool


class PalmpadTracker:
    """基于左掌局部 2D 坐标系与右食指速度/停留状态机的肉身触控板追踪器。"""

    def __init__(
        self,
        *,
        dwell_speed_thresh: float = 0.25,
        tap_min_sec: float = 0.08,
        drag_hold_sec: float = 0.34,
        tap_cooldown_sec: float = 0.22,
        bounds_margin: float = 0.08,
        hid_bridge: Optional[HidBridge] = None,
        screen_width: int = 1920,
        screen_height: int = 1080,
    ) -> None:
        self.dwell_speed_thresh = float(dwell_speed_thresh)
        self.tap_min_sec = float(tap_min_sec)
        self.drag_hold_sec = float(drag_hold_sec)
        self.tap_cooldown_sec = float(tap_cooldown_sec)
        self.bounds_margin = float(bounds_margin)
        self.hid_bridge = hid_bridge
        self.screen_width = int(screen_width)
        self.screen_height = int(screen_height)

        self._prev_uv: Optional[Tuple[float, float]] = None
        self._prev_ts: Optional[float] = None
        self._dwell_start_ts: Optional[float] = None
        self._dwell_anchor_uv: Optional[Tuple[float, float]] = None
        self._dragging = False
        self._last_tap_ts = -1e9
        self.tap_count = 0
        self.drag_count = 0

    def reset(self) -> None:
        self._prev_uv = None
        self._prev_ts = None
        self._dwell_start_ts = None
        self._dwell_anchor_uv = None
        self._dragging = False
        self._last_tap_ts = -1e9
        self.tap_count = 0
        self.drag_count = 0

    @staticmethod
    def project_to_palm(
        palm: PalmAnchors,
        finger_xy: Tuple[float, float],
    ) -> Tuple[float, float]:
        """将右食指尖投影到左掌正交局部坐标系，输出归一化 `(u, v)`（掌心区域约为 `[0, 1]^2`）。"""
        w = np.asarray(palm.wrist, dtype=np.float64)
        idx = np.asarray(palm.index_mcp, dtype=np.float64)
        mid = np.asarray(palm.middle_mcp, dtype=np.float64)
        pnk = np.asarray(palm.pinky_mcp, dtype=np.float64)
        f = np.asarray(finger_xy, dtype=np.float64)

        vx = pnk - idx
        palm_w = float(np.linalg.norm(vx))
        if palm_w < 1e-6:
            raise ValueError("手掌宽度退化为 0，无法建立局部坐标系")
        ex = vx / palm_w

        vy_raw = mid - w
        # Gram-Schmidt 正交化保证 u/v 严格垂直
        vy_orth = vy_raw - float(np.dot(vy_raw, ex)) * ex
        palm_h = float(np.linalg.norm(vy_orth))
        if palm_h < 1e-6:
            raise ValueError("手掌高度退化为 0，无法建立局部坐标系")
        ey = vy_orth / palm_h

        center = 0.25 * (w + idx + mid + pnk)
        rel = f - center
        u = float(np.dot(rel, ex) / palm_w) + 0.5
        v = float(np.dot(rel, ey) / palm_h) + 0.5
        return (u, v)

    def update(
        self,
        palm: PalmAnchors,
        finger_xy: Optional[Tuple[float, float]],
        timestamp_sec: float,
    ) -> PalmpadEvent:
        """推进一帧掌心触控板状态机（支持 `idle / hover / tap / drag` 与可选 HID 输出）。"""
        ts = float(timestamp_sec)
        if finger_xy is None:
            event = "drag_end" if self._dragging else ""
            if self._dragging and self.hid_bridge is not None and self._prev_uv is not None:
                px = np.clip(self._prev_uv[0], 0.0, 1.0) * self.screen_width
                py = np.clip(self._prev_uv[1], 0.0, 1.0) * self.screen_height
                self.hid_bridge.move_pointer(px, py, width=self.screen_width, height=self.screen_height, buttons=BTN_NONE)
            self._dragging = False
            self._dwell_start_ts = None
            self._dwell_anchor_uv = None
            self._prev_uv = None
            self._prev_ts = ts
            return PalmpadEvent(ts, "idle", event, 0.0, 0.0, 0.0, 0.0, 0.0, False)

        u, v = self.project_to_palm(palm, finger_xy)
        m = self.bounds_margin
        in_bounds = (-m <= u <= 1.0 + m) and (-m <= v <= 1.0 + m)

        dt = (ts - self._prev_ts) if (self._prev_ts is not None and ts > self._prev_ts) else (1.0 / 30.0)
        has_prev_uv = self._prev_uv is not None
        if has_prev_uv:
            assert self._prev_uv is not None
            du = u - self._prev_uv[0]
            dv = v - self._prev_uv[1]
            speed = math.hypot(du, dv) / max(1e-4, dt)
        else:
            du, dv, speed = 0.0, 0.0, 0.0

        event = ""
        state = "idle"

        if not in_bounds:
            # 离开手掌区域：若此前处于短停留窗口内且未进拖拽，视为抬离完成 tap；若正在拖拽则释放
            if self._dragging:
                self._dragging = False
                event = "drag_end"
                if self.hid_bridge is not None:
                    px = np.clip(u, 0.0, 1.0) * self.screen_width
                    py = np.clip(v, 0.0, 1.0) * self.screen_height
                    self.hid_bridge.move_pointer(px, py, width=self.screen_width, height=self.screen_height, buttons=BTN_NONE)
            elif self._dwell_start_ts is not None:
                dwell_dur = ts - self._dwell_start_ts
                if self.tap_min_sec <= dwell_dur < self.drag_hold_sec and (ts - self._last_tap_ts) >= self.tap_cooldown_sec:
                    event = "tap"
                    state = "tap"
                    self.tap_count += 1
                    self._last_tap_ts = ts
                    if self.hid_bridge is not None and self._dwell_anchor_uv is not None:
                        px = np.clip(self._dwell_anchor_uv[0], 0.0, 1.0) * self.screen_width
                        py = np.clip(self._dwell_anchor_uv[1], 0.0, 1.0) * self.screen_height
                        self.hid_bridge.click_at(px, py, width=self.screen_width, height=self.screen_height, button=BTN_LEFT, sleep_fn=None)
            self._dwell_start_ts = None
            self._dwell_anchor_uv = None
        else:
            if self._dragging:
                state = "drag"
                event = "drag_move"
                if self.hid_bridge is not None:
                    px = np.clip(u, 0.0, 1.0) * self.screen_width
                    py = np.clip(v, 0.0, 1.0) * self.screen_height
                    self.hid_bridge.move_pointer(px, py, width=self.screen_width, height=self.screen_height, buttons=BTN_LEFT)
            elif not has_prev_uv:
                # 首次从外部/消失态入镜尚无真实速度样本，仅按 hover 记录起点，绝不误启停留计时
                state = "hover"
                if self.hid_bridge is not None:
                    px = np.clip(u, 0.0, 1.0) * self.screen_width
                    py = np.clip(v, 0.0, 1.0) * self.screen_height
                    self.hid_bridge.move_pointer(px, py, width=self.screen_width, height=self.screen_height, buttons=BTN_NONE)
            else:
                if speed <= self.dwell_speed_thresh:
                    if self._dwell_start_ts is None:
                        self._dwell_start_ts = ts
                        self._dwell_anchor_uv = (u, v)
                    dwell_dur = ts - self._dwell_start_ts
                    anchor_dist = (
                        math.hypot(u - self._dwell_anchor_uv[0], v - self._dwell_anchor_uv[1])
                        if self._dwell_anchor_uv is not None
                        else 0.0
                    )
                    if anchor_dist > 0.12:
                        # 漂移过大重置停留计时
                        self._dwell_start_ts = ts
                        self._dwell_anchor_uv = (u, v)
                        state = "hover"
                    elif dwell_dur >= self.drag_hold_sec:
                        self._dragging = True
                        self.drag_count += 1
                        state = "drag"
                        event = "drag_start"
                        if self.hid_bridge is not None:
                            px = np.clip(u, 0.0, 1.0) * self.screen_width
                            py = np.clip(v, 0.0, 1.0) * self.screen_height
                            self.hid_bridge.move_pointer(px, py, width=self.screen_width, height=self.screen_height, buttons=BTN_LEFT)
                    else:
                        state = "hover"
                else:
                    # 速度恢复上升：若刚刚经历了短暂速度骤降停留，判定为一次干净的 tap！
                    if self._dwell_start_ts is not None:
                        dwell_dur = ts - self._dwell_start_ts
                        if self.tap_min_sec <= dwell_dur < self.drag_hold_sec and (ts - self._last_tap_ts) >= self.tap_cooldown_sec:
                            event = "tap"
                            state = "tap"
                            self.tap_count += 1
                            self._last_tap_ts = ts
                            if self.hid_bridge is not None and self._dwell_anchor_uv is not None:
                                px = np.clip(self._dwell_anchor_uv[0], 0.0, 1.0) * self.screen_width
                                py = np.clip(self._dwell_anchor_uv[1], 0.0, 1.0) * self.screen_height
                                self.hid_bridge.click_at(
                                    px, py, width=self.screen_width, height=self.screen_height, button=BTN_LEFT, sleep_fn=None
                                )
                        else:
                            state = "hover"
                    else:
                        state = "hover"
                    self._dwell_start_ts = None
                    self._dwell_anchor_uv = None
                    if state == "hover" and self.hid_bridge is not None:
                        px = np.clip(u, 0.0, 1.0) * self.screen_width
                        py = np.clip(v, 0.0, 1.0) * self.screen_height
                        self.hid_bridge.move_pointer(px, py, width=self.screen_width, height=self.screen_height, buttons=BTN_NONE)

        self._prev_uv = (u, v)
        self._prev_ts = ts
        return PalmpadEvent(ts, state, event, u, v, du, dv, speed, in_bounds)


def _render_synthetic_knob_frame(
    angle_deg: float,
    *,
    size: int = 200,
    center_offset: Tuple[float, float] = (0.0, 0.0),
    illum_scale: float = 1.0,
    noise_sigma: float = 4.5,
    rng: Optional[np.random.Generator] = None,
) -> np.ndarray:
    """渲染模拟桌面上的任意非圆形实物（圆角矩形耳机盒 + 顶部指示刻度），用于旋钮追踪测试。"""
    canvas = np.full((size, size, 3), (26, 30, 36), dtype=np.float32)
    cx = size * 0.5 + center_offset[0]
    cy = size * 0.5 + center_offset[1]

    # 构造宽 108 × 高 54 的圆角矩形物体多边形，绕中心旋转 angle_deg
    rad = math.radians(angle_deg)
    ca, sa = math.cos(rad), math.sin(rad)
    half_l, half_w = 54.0, 26.0
    local_pts = np.array(
        [
            [-half_l, -half_w],
            [half_l, -half_w],
            [half_l, half_w],
            [-half_l, half_w],
        ],
        dtype=np.float64,
    )
    rot = np.array([[ca, -sa], [sa, ca]], dtype=np.float64)
    world_pts = (local_pts @ rot.T) + np.array([cx, cy])
    poly = np.rint(world_pts).astype(np.int32)

    obj_layer = np.zeros_like(canvas)
    cv2.fillConvexPoly(obj_layer, poly, (208, 214, 224), cv2.LINE_AA)
    # 沿主轴绘制柔和刻度条（增强拟真度，不影响外形轮廓）
    p1 = (int(round(cx + ca * 14)), int(round(cy + sa * 14)))
    p2 = (int(round(cx + ca * 44)), int(round(cy + sa * 44)))
    cv2.line(obj_layer, p1, p2, (242, 180, 62), 4, cv2.LINE_AA)

    mask = (obj_layer.sum(axis=2) > 0).astype(np.float32)[..., None]
    frame = canvas * (1.0 - mask) + obj_layer * mask
    frame *= float(illum_scale)
    if rng is not None and noise_sigma > 0.0:
        frame += rng.normal(0.0, noise_sigma, size=frame.shape).astype(np.float32)
    return np.clip(np.rint(frame), 0, 255).astype(np.uint8)


def _synthesize_palmpad_sequence(fps: float = 30.0) -> Tuple[List[PalmAnchors], List[Optional[Tuple[float, float]]], List[float], Dict[str, int]]:
    """构造 120 帧含手掌平移+旋转的掌心触控板基准（掌外 -> hover -> 2 次 tap -> drag）。"""
    n_frames = 120
    palms: List[PalmAnchors] = []
    fingers: List[Optional[Tuple[float, float]]] = []
    timestamps: List[float] = []

    # 局部坐标系中的预设手指轨迹 (u, v)，再经由旋转/平移后的左掌映射到世界像素坐标
    # 0..14: 掌外游走（应 0 触发）
    # 15..34: 掌内快速掠过 hover（应 0 误触）
    # 35..44: Tap #1 停留 (0.30s -> 释放加速 -> tap!)
    # 45..54: 快速移到新点
    # 55..62: Tap #2 停留 (0.23s -> 释放加速 -> tap!)
    # 63..71: 快速移到拖拽起点
    # 72..86: 长按停留 0.47s -> 触发 drag_start!
    # 87..109: 平滑对角拖拽 (0.25,0.28) -> (0.78,0.72)
    # 110..119: 抬手离开 -> drag_end
    for i in range(n_frames):
        ts = i / fps
        timestamps.append(ts)

        # 左掌同步缓慢平移与旋转 0° -> 20° 验证局部坐标系不变性
        palm_cx = 300.0 + 18.0 * math.sin(2.0 * math.pi * i / 120.0)
        palm_cy = 250.0 + 10.0 * math.cos(2.0 * math.pi * i / 120.0)
        theta = math.radians(20.0 * (i / 120.0))
        ca, sa = math.cos(theta), math.sin(theta)
        pw, ph = 110.0, 130.0

        def _to_world(u_val: float, v_val: float) -> Tuple[float, float]:
            lx = (u_val - 0.5) * pw
            ly = (v_val - 0.5) * ph
            wx = palm_cx + ca * lx - sa * ly
            wy = palm_cy + sa * lx + ca * ly
            return (wx, wy)

        palm = PalmAnchors(
            wrist=_to_world(0.5, 0.0),
            index_mcp=_to_world(0.0, 0.5),
            middle_mcp=_to_world(0.5, 1.0),
            pinky_mcp=_to_world(1.0, 0.5),
        )
        palms.append(palm)

        if i < 15:
            u, v = -0.35 + 0.015 * i, 0.25 + 0.01 * i
            fingers.append(_to_world(u, v))
        elif i < 35:
            # 快速掠过（速度 ~1.5/s >> 0.25/s），零误触
            frac = (i - 15) / 19.0
            fingers.append(_to_world(0.10 + 0.80 * frac, 0.20 + 0.15 * math.sin(math.pi * frac)))
        elif i < 44:
            # Tap #1：停留 9 帧 = 0.267s，位于 [0.08, 0.34)
            fingers.append(_to_world(0.32, 0.42))
        elif i < 55:
            frac = (i - 44) / 10.0
            fingers.append(_to_world(0.32 + 0.42 * frac, 0.42 + 0.14 * frac))
        elif i < 62:
            # Tap #2：停留 7 帧 = 0.200s
            fingers.append(_to_world(0.74, 0.56))
        elif i < 72:
            frac = (i - 62) / 9.0
            fingers.append(_to_world(0.74 - 0.49 * frac, 0.56 - 0.28 * frac))
        elif i < 87:
            # 长按锚定 15 帧 = 0.467s >= 0.34s -> 进入 drag
            fingers.append(_to_world(0.25, 0.28))
        elif i < 110:
            frac = (i - 87) / 22.0
            fingers.append(_to_world(0.25 + 0.53 * frac, 0.28 + 0.44 * frac))
        else:
            fingers.append(None)

    expected = {"expected_taps": 2, "expected_drags": 1}
    return palms, fingers, timestamps, expected


def _render_tangi_dashboard(
    out_path: Path,
    *,
    frame_indices: np.ndarray,
    true_angles: np.ndarray,
    unwrapped_angles: np.ndarray,
    smoothed_angles: np.ndarray,
    tick_events: List[Tuple[int, float, int]],
    illum_scales: np.ndarray,
    sample_thumbs: List[Tuple[str, np.ndarray]],
    palmpad_events: List[PalmpadEvent],
    angle_mae_deg: float,
    max_frame_jump: float,
    jump_180_count: int,
    pos_ticks: int,
    neg_ticks: int,
    tap_count: int,
    drag_frames: int,
) -> Path:
    """绘制 1280×760 PineTangi 工程验证仪表板并保存为 `tangi_tracking.png`。"""
    w, h = 1280, 760
    canvas = np.full((h, w, 3), rgb_to_bgr(PALETTE_RGB["bg"]), dtype=np.uint8)

    # 顶栏
    draw_rounded_panel(canvas, 16, 14, w - 32, 62, radius=10, fill_rgb=PALETTE_RGB["panel"], border_rgb=PALETTE_RGB["border"])
    cv2.rectangle(canvas, (28, 28), (34, 62), rgb_to_bgr(PALETTE_RGB["violet"]), -1)
    cv2.putText(
        canvas,
        "PineTangi Spike  |  Tangible Knob Continuous Unwrap + Palmpad Local 2D Frame",
        (46, 44),
        cv2.FONT_HERSHEY_SIMPLEX,
        0.64,
        rgb_to_bgr(PALETTE_RGB["text"]),
        2,
        cv2.LINE_AA,
    )
    cv2.putText(
        canvas,
        "PCA Principal Axis  |  0 -> +240 -> +120 deg Cross-180 Unwrap  |  Hysteresis Detents  |  Rotation-Invariant Palmpad",
        (46, 65),
        cv2.FONT_HERSHEY_SIMPLEX,
        0.41,
        rgb_to_bgr(PALETTE_RGB["muted"]),
        1,
        cv2.LINE_AA,
    )

    # KPI 徽章
    bx, by = 20, 86
    bx = draw_badge(
        canvas, bx, by,
        f"Angle MAE: {angle_mae_deg:.2f} deg (<=2.5)",
        accent_rgb=PALETTE_RGB["green"] if angle_mae_deg <= 2.5 else PALETTE_RGB["coral"],
    ) + 10
    bx = draw_badge(
        canvas, bx, by,
        f"180-deg Jumps: {jump_180_count} (Max step {max_frame_jump:.1f} deg)",
        accent_rgb=PALETTE_RGB["cyan"] if jump_180_count == 0 else PALETTE_RGB["coral"],
    ) + 10
    bx = draw_badge(
        canvas, bx, by,
        f"Detent Ticks: +{pos_ticks} / -{neg_ticks}",
        accent_rgb=PALETTE_RGB["amber"],
    ) + 10
    draw_badge(
        canvas, bx, by,
        f"Palmpad: {tap_count} Taps, {drag_frames} Drag Frames",
        accent_rgb=PALETTE_RGB["mint"],
    )

    top_y = 128
    row_h = 304
    col_w = 616
    left_x = 16
    right_x = 648
    bot_y = top_y + row_h + 12

    # 1) 左上：4 帧关键角度物体实景 + 主轴箭头标注
    draw_rounded_panel(canvas, left_x, top_y, col_w, row_h, radius=10, fill_rgb=PALETTE_RGB["panel"], border_rgb=PALETTE_RGB["border"])
    cv2.rectangle(canvas, (left_x + 12, top_y + 11), (left_x + 16, top_y + 27), rgb_to_bgr(PALETTE_RGB["violet"]), -1)
    cv2.putText(
        canvas,
        "1. Arbitrary Object Principal Axis Tracking (Cross-90 / Cross-180)",
        (left_x + 24, top_y + 25),
        cv2.FONT_HERSHEY_SIMPLEX,
        0.52,
        rgb_to_bgr(PALETTE_RGB["text"]),
        1,
        cv2.LINE_AA,
    )
    thumb_sz = 132
    gap_x = 14
    start_tx = left_x + (col_w - (4 * thumb_sz + 3 * gap_x)) // 2
    ty = top_y + 56
    for idx, (lbl, img) in enumerate(sample_thumbs[:4]):
        tx = start_tx + idx * (thumb_sz + gap_x)
        resized = cv2.resize(img, (thumb_sz, thumb_sz), interpolation=cv2.INTER_AREA)
        canvas[ty : ty + thumb_sz, tx : tx + thumb_sz] = resized
        cv2.rectangle(canvas, (tx, ty), (tx + thumb_sz, ty + thumb_sz), rgb_to_bgr(PALETTE_RGB["border"]), 1)
        cv2.putText(
            canvas,
            lbl,
            (tx + 4, ty + thumb_sz + 20),
            cv2.FONT_HERSHEY_SIMPLEX,
            0.40,
            rgb_to_bgr(PALETTE_RGB["text"]),
            1,
            cv2.LINE_AA,
        )
    # 底部简要说明条
    cv2.putText(
        canvas,
        "Cyan line: extracted PCA axis  |  Otsu adaptive mask rejects +/-14% illumination flicker",
        (left_x + 22, top_y + row_h - 24),
        cv2.FONT_HERSHEY_SIMPLEX,
        0.41,
        rgb_to_bgr(PALETTE_RGB["muted"]),
        1,
        cv2.LINE_AA,
    )

    # 2) 右上：True vs Unwrapped vs Smoothed 连续旋转曲线 + 180° 跨越虚线 + 齿感 tick 标
    pr2 = draw_chart_axes(
        canvas,
        (right_x, top_y, col_w, row_h),
        title="2. Continuous Angle Unwrap (0 -> +240 -> +120)",
        x_label="Frame Index",
        y_label="deg",
        x_ticks=["0", "36", "72", "108", "144", "180"],
        y_ticks=["0", "65", "130", "195", "260"],
        accent_rgb=PALETTE_RGB["cyan"],
    )
    px2, py2, pw2, ph2 = pr2
    # 标出 180° 跨越水平参考线
    y180 = int(round(py2 + (1.0 - 180.0 / 260.0) * ph2))
    cv2.line(canvas, (px2, y180), (px2 + pw2, y180), rgb_to_bgr(PALETTE_RGB["amber"]), 1, cv2.LINE_AA)
    cv2.putText(canvas, "180 deg boundary (0 flips)", (px2 + 8, y180 - 5), cv2.FONT_HERSHEY_SIMPLEX, 0.37, rgb_to_bgr(PALETTE_RGB["amber"]), 1, cv2.LINE_AA)

    plot_polyline(canvas, pr2, frame_indices, true_angles, x_lim=(0, len(frame_indices) - 1), y_lim=(0, 260), color_rgb=PALETTE_RGB["muted"], thickness=2)
    plot_polyline(canvas, pr2, frame_indices, unwrapped_angles, x_lim=(0, len(frame_indices) - 1), y_lim=(0, 260), color_rgb=PALETTE_RGB["cyan"], thickness=2)
    plot_polyline(canvas, pr2, frame_indices, smoothed_angles, x_lim=(0, len(frame_indices) - 1), y_lim=(0, 260), color_rgb=PALETTE_RGB["mint"], thickness=1)
    # 标出 tick 触发点
    for fidx, ang, tk in tick_events:
        gx = int(round(px2 + (fidx / max(1, len(frame_indices) - 1)) * pw2))
        gy = int(round(py2 + (1.0 - np.clip(ang / 260.0, 0.0, 1.0)) * ph2))
        col = PALETTE_RGB["green"] if tk > 0 else PALETTE_RGB["coral"]
        cv2.circle(canvas, (gx, gy), 3, rgb_to_bgr(col), -1, cv2.LINE_AA)
    draw_legend(
        canvas,
        px2 + 10,
        py2 + 18,
        [("Ground Truth", PALETTE_RGB["muted"]), ("Unwrapped", PALETTE_RGB["cyan"]), ("Tick +1/-1", PALETTE_RGB["green"])],
    )

    # 3) 左下：角度误差残差 + 光照抖动幅度
    err = unwrapped_angles - true_angles
    pr3 = draw_chart_axes(
        canvas,
        (left_x, bot_y, col_w, row_h),
        title="3. Angle Tracking Residual vs Illumination Flicker",
        x_label="Frame Index",
        y_label="err deg",
        x_ticks=["0", "36", "72", "108", "144", "180"],
        y_ticks=["-5.0", "-2.5", "0.0", "+2.5", "+5.0"],
        accent_rgb=PALETTE_RGB["amber"],
    )
    px3, py3, pw3, ph3 = pr3
    for bound in (-2.5, 2.5):
        gy = int(round(py3 + (1.0 - (bound + 5.0) / 10.0) * ph3))
        cv2.line(canvas, (px3, gy), (px3 + pw3, gy), rgb_to_bgr(PALETTE_RGB["coral"]), 1, cv2.LINE_AA)
    plot_polyline(canvas, pr3, frame_indices, err, x_lim=(0, len(frame_indices) - 1), y_lim=(-5.0, 5.0), color_rgb=PALETTE_RGB["cyan"], thickness=2)
    # 把光照抖动归一化到 ±2.0 叠加示意
    illum_vis = (illum_scales - 1.0) * 14.0
    plot_polyline(canvas, pr3, frame_indices, illum_vis, x_lim=(0, len(frame_indices) - 1), y_lim=(-5.0, 5.0), color_rgb=PALETTE_RGB["amber"], thickness=1)
    draw_legend(canvas, px3 + 10, py3 + 18, [("Angle Error (deg)", PALETTE_RGB["cyan"]), ("Illum Flicker (scaled)", PALETTE_RGB["amber"]), ("+/-2.5 Gate", PALETTE_RGB["coral"])])

    # 4) 右下：Palmpad 局部 2D 坐标系交互轨迹（hover / tap / drag；均匀 0.2 刻度严格对齐 [0, 1] 掌心框）
    pr4 = draw_chart_axes(
        canvas,
        (right_x, bot_y, col_w, row_h),
        title="4. Palmpad Local 2D Frame (Hover / Tap / Drag)",
        x_label="Palm Local U (Index MCP -> Pinky MCP)",
        y_label="Palm V",
        x_ticks=["-0.2", "0.0", "0.2", "0.4", "0.6", "0.8", "1.0", "1.2"],
        y_ticks=["0.0", "0.25", "0.50", "0.75", "1.0"],
        accent_rgb=PALETTE_RGB["mint"],
    )
    px4, py4, pw4, ph4 = pr4
    # 绘制掌心有效矩形框 [0, 1] x [0, 1]（严格与 0.0 和 1.0 垂直网格线重合）
    bx1 = int(round(px4 + (0.0 - (-0.2)) / 1.4 * pw4))
    bx2 = int(round(px4 + (1.0 - (-0.2)) / 1.4 * pw4))
    cv2.rectangle(canvas, (bx1, py4 + 2), (bx2, py4 + ph4 - 2), rgb_to_bgr(PALETTE_RGB["mint"]), 1)

    def _uv_to_px(u_val: float, v_val: float) -> Tuple[int, int]:
        gx = int(round(px4 + np.clip((u_val + 0.2) / 1.4, 0.0, 1.0) * pw4))
        gy = int(round(py4 + (1.0 - np.clip(v_val, 0.0, 1.0)) * ph4))
        return (gx, gy)

    prev_pt: Optional[Tuple[int, int]] = None
    tap_idx = 0
    for ev in palmpad_events:
        if ev.state == "idle" and ev.u == 0.0 and ev.v == 0.0:
            prev_pt = None
            continue
        pt = _uv_to_px(ev.u, ev.v)
        if prev_pt is not None:
            col = PALETTE_RGB["coral"] if ev.state == "drag" else (PALETTE_RGB["cyan"] if ev.in_palm_bounds else PALETTE_RGB["muted"])
            cv2.line(canvas, prev_pt, pt, rgb_to_bgr(col), 3 if ev.state == "drag" else 2, cv2.LINE_AA)
        if ev.event == "tap":
            tap_idx += 1
            cv2.circle(canvas, pt, 9, rgb_to_bgr(PALETTE_RGB["amber"]), 2, cv2.LINE_AA)
            cv2.circle(canvas, pt, 4, rgb_to_bgr(PALETTE_RGB["amber"]), -1, cv2.LINE_AA)
            ty_off = -12 if tap_idx == 1 else 18
            cv2.putText(canvas, f"TAP #{tap_idx}", (pt[0] + 10, pt[1] + ty_off), cv2.FONT_HERSHEY_SIMPLEX, 0.39, rgb_to_bgr(PALETTE_RGB["amber"]), 1, cv2.LINE_AA)
        elif ev.event == "drag_start":
            cv2.circle(canvas, pt, 7, rgb_to_bgr(PALETTE_RGB["coral"]), 2, cv2.LINE_AA)
            cv2.putText(canvas, "DRAG START", (pt[0] + 10, pt[1] + 14), cv2.FONT_HERSHEY_SIMPLEX, 0.38, rgb_to_bgr(PALETTE_RGB["coral"]), 1, cv2.LINE_AA)
        prev_pt = pt

    draw_legend(canvas, px4 + 10, py4 + 18, [("Out-of-Palm", PALETTE_RGB["muted"]), ("Hover", PALETTE_RGB["cyan"]), ("Tap", PALETTE_RGB["amber"]), ("Drag", PALETTE_RGB["coral"])])

    return save_png_unicode(canvas, out_path)


def run_benchmark(output_png: Optional[str | Path] = None) -> Dict[str, Any]:
    """运行 PineTangi 合成基准（旋钮 0°→+240°→+120° 跨 180° + 掌心触控板），返回指标。"""
    rng = np.random.default_rng(202603)
    n_frames = 180
    frame_indices = np.arange(n_frames, dtype=np.float64)

    # 构造 0° -> +240° (前 120 帧) -> +120° (后 60 帧) 平滑轨迹
    true_angles = np.concatenate(
        [
            np.linspace(0.0, 240.0, 120, endpoint=False),
            np.linspace(240.0, 120.0, 60, endpoint=True),
        ]
    )
    illum_scales = 1.0 + 0.14 * np.sin(2.0 * math.pi * frame_indices / 23.0)

    rec = RecordingTransport()
    hid = HidBridge(rec, dry_run=True)
    tracker = TangibleKnobTracker(
        period_deg=180.0,
        ema_alpha=0.55,
        step_deg=15.0,
        hysteresis_deg=3.0,
        hid_bridge=hid,
        hid_mode="keyboard",
    )

    unwrapped_angles = np.zeros(n_frames, dtype=np.float64)
    smoothed_angles = np.zeros(n_frames, dtype=np.float64)
    tick_events: List[Tuple[int, float, int]] = []
    sample_indices = {0: "0 deg", 45: "90 deg", 90: "180 deg", 120: "240 deg"}
    sample_thumbs: List[Tuple[str, np.ndarray]] = []
    max_frame_jump = 0.0
    jump_180_count = 0

    t0 = time.perf_counter()
    for i in range(n_frames):
        ang = float(true_angles[i])
        jitter = (float(1.4 * math.sin(i * 0.17)), float(1.4 * math.cos(i * 0.13)))
        frame = _render_synthetic_knob_frame(
            ang,
            size=200,
            center_offset=jitter,
            illum_scale=float(illum_scales[i]),
            noise_sigma=4.5,
            rng=rng,
        )
        obs = tracker.update_frame(frame)
        unwrapped_angles[i] = obs.unwrapped_deg
        smoothed_angles[i] = obs.smoothed_deg
        if i > 0:
            step = abs(obs.delta_deg)
            if step > max_frame_jump:
                max_frame_jump = step
            if step > 45.0:
                jump_180_count += 1
        if obs.tick != 0:
            tick_events.append((i, obs.smoothed_deg, obs.tick))

        if i in sample_indices:
            vis = frame.copy()
            cx, cy = int(round(obs.centroid_xy[0])), int(round(obs.centroid_xy[1]))
            rad = math.radians(obs.raw_angle_deg)
            p_a = (int(round(cx - 60 * math.cos(rad))), int(round(cy - 60 * math.sin(rad))))
            p_b = (int(round(cx + 60 * math.cos(rad))), int(round(cy + 60 * math.sin(rad))))
            cv2.line(vis, p_a, p_b, rgb_to_bgr(PALETTE_RGB["cyan"]), 2, cv2.LINE_AA)
            cv2.circle(vis, (cx, cy), 4, rgb_to_bgr(PALETTE_RGB["coral"]), -1, cv2.LINE_AA)
            sample_thumbs.append((f"{sample_indices[i]} -> {obs.unwrapped_deg:.1f}", vis))
    elapsed_sec = max(1e-6, time.perf_counter() - t0)
    knob_fps = n_frames / elapsed_sec
    knob_ms = (elapsed_sec / n_frames) * 1000.0

    angle_mae = float(np.mean(np.abs(unwrapped_angles - true_angles)))
    angle_max_err = float(np.max(np.abs(unwrapped_angles - true_angles)))
    pos_ticks = sum(tk for _, _, tk in tick_events if tk > 0)
    neg_ticks = sum(-tk for _, _, tk in tick_events if tk < 0)

    # 2) Palmpad 合成基准（同步接 dry-run HidBridge 验证 6B 触摸板报告）
    rec_tp = RecordingTransport()
    hid_tp = HidBridge(rec_tp, dry_run=True)
    palmpad = PalmpadTracker(hid_bridge=hid_tp)
    palms, fingers, timestamps, expected_palm = _synthesize_palmpad_sequence(fps=30.0)
    palm_events = [palmpad.update(p, f, ts) for p, f, ts in zip(palms, fingers, timestamps)]

    # 校验掌外与纯 hover 区间（帧 0..34）零误触
    false_triggers_before_tap = sum(1 for ev in palm_events[:35] if ev.event in ("tap", "drag_start"))
    drag_frames = sum(1 for ev in palm_events if ev.state == "drag")
    drag_end_count = sum(1 for ev in palm_events if ev.event == "drag_end")

    artifact_path_str: Optional[str] = None
    if output_png is not None:
        saved = _render_tangi_dashboard(
            Path(output_png),
            frame_indices=frame_indices,
            true_angles=true_angles,
            unwrapped_angles=unwrapped_angles,
            smoothed_angles=smoothed_angles,
            tick_events=tick_events,
            illum_scales=illum_scales,
            sample_thumbs=sample_thumbs,
            palmpad_events=palm_events,
            angle_mae_deg=angle_mae,
            max_frame_jump=max_frame_jump,
            jump_180_count=jump_180_count,
            pos_ticks=pos_ticks,
            neg_ticks=neg_ticks,
            tap_count=palmpad.tap_count,
            drag_frames=drag_frames,
        )
        artifact_path_str = str(saved)

    # Go/No-Go 门禁
    gate_mae = angle_mae <= 2.5
    gate_no_jump = jump_180_count == 0
    gate_ticks = (pos_ticks >= 14) and (neg_ticks >= 6) and (len(rec.keyboard_reports) == (pos_ticks + neg_ticks) * 2)
    gate_palmpad = (
        palmpad.tap_count == expected_palm["expected_taps"]
        and palmpad.drag_count == expected_palm["expected_drags"]
        and false_triggers_before_tap == 0
        and drag_frames >= 15
        and drag_end_count == 1
        and len(rec_tp.touchpad_reports) > 0
    )
    passed = bool(gate_mae and gate_no_jump and gate_ticks and gate_palmpad)

    return {
        "spike": "pinetangi",
        "passed": passed,
        "go_decision": "GO" if passed else "NO-GO",
        "knob": {
            "angle_mae_deg": round(angle_mae, 3),
            "angle_max_err_deg": round(angle_max_err, 3),
            "max_frame_step_deg": round(max_frame_jump, 3),
            "jump_180_count": jump_180_count,
            "pos_ticks": pos_ticks,
            "neg_ticks": neg_ticks,
            "net_ticks": pos_ticks - neg_ticks,
            "hid_keyboard_reports_sent": len(rec.keyboard_reports),
            "ms_per_frame_200x200": round(knob_ms, 3),
            "fps_200x200": round(knob_fps, 1),
        },
        "palmpad": {
            "tap_count": palmpad.tap_count,
            "expected_taps": expected_palm["expected_taps"],
            "drag_count": palmpad.drag_count,
            "drag_frames": drag_frames,
            "drag_end_count": drag_end_count,
            "false_triggers_in_idle_hover": false_triggers_before_tap,
            "hid_touchpad_reports_sent": len(rec_tp.touchpad_reports),
        },
        "gates": {
            "angle_mae_le_2_5deg": gate_mae,
            "zero_180_jump": gate_no_jump,
            "detent_ticks_and_hid_ok": gate_ticks,
            "palmpad_zero_false_trigger": gate_palmpad,
        },
        "artifact_png": artifact_path_str,
    }


if __name__ == "__main__":
    import json

    out = Path(__file__).resolve().parent.parent / "artifacts" / "spikes" / "tangi_tracking.png"
    print(json.dumps(run_benchmark(output_png=out), ensure_ascii=False, indent=2))
