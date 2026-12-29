"""PineSight Pro 5 区 3D 走廊深度分析与伪彩 HUD 模块。

严格遵守硬件接口红线：
- 主用 `nn.YOLO26Depth("/root/models/yolo26n_depth_640x480.mud")`（直接输出真实米数）。
- 调用 `get_distance(depth, x, y, image_width, image_height, fit)` 时，第 4/5 参数永远是
  源图宽高（640, 480），绝非检测框宽高！
- 结合 `ImuTracker` 的 Pitch / Roll 姿态对 5 个安全区做地平线动态补偿。
- 5 个 3D 走廊安全区：左 / 中 / 右 / 悬空防撞头 / 地面台阶防踩空。
"""

from __future__ import annotations

import math
from dataclasses import dataclass, field
from enum import Enum
from typing import Any, Callable, Dict, List, Optional, Sequence, Tuple

try:
    from pinecore.config import MODEL_PATHS
    from pinecore.hardware import calibrate_depth_value
except ImportError:  # pragma: no cover
    MODEL_PATHS = {"yolo26_depth": "/root/models/yolo26n_depth_640x480.mud"}

    def calibrate_depth_value(raw_depth: float, cal_a: float = 1.0, cal_b: float = 0.0) -> float:
        if not math.isfinite(raw_depth) or raw_depth <= 0.0:
            return float("nan")
        return math.exp(cal_a * math.log(raw_depth) + cal_b)


class CorridorZone(str, Enum):
    """5 个 3D 走廊安全区。"""

    LEFT = "left"
    CENTER = "center"
    RIGHT = "right"
    OVERHEAD = "overhead"
    GROUND = "ground"

    @property
    def label(self) -> str:
        labels = {
            CorridorZone.LEFT: "左",
            CorridorZone.CENTER: "中",
            CorridorZone.RIGHT: "右",
            CorridorZone.OVERHEAD: "头顶",
            CorridorZone.GROUND: "台阶",
        }
        return labels[self]


@dataclass(frozen=True)
class ZoneBox:
    """像素坐标矩形安全区（供采样与 HUD 框选绘制）。"""

    zone: CorridorZone
    x1: int
    y1: int
    x2: int
    y2: int

    @property
    def w(self) -> int:
        return max(1, self.x2 - self.x1)

    @property
    def h(self) -> int:
        return max(1, self.y2 - self.y1)


@dataclass(frozen=True)
class ZoneLayout:
    """经 IMU Pitch / Roll 补偿后的 5 区走廊划分。"""

    width: int
    height: int
    pitch_deg: float
    roll_deg: float
    horizon_shift_px: int
    roll_shift_px: int
    boxes: Dict[CorridorZone, ZoneBox]


@dataclass(frozen=True)
class ZoneReading:
    """单个安全区的深度聚合统计（单位：米）。"""

    zone: CorridorZone
    min_distance_m: float
    median_distance_m: float
    valid_ratio: float
    sample_count: int
    valid_count: int
    drop_off_risk: bool = False
    drop_off_delta_m: float = 0.0


@dataclass(frozen=True)
class CorridorFrame:
    """单帧 5 区深度走廊分析完整输出。"""

    timestamp: float
    layout: ZoneLayout
    readings: Dict[CorridorZone, ZoneReading]
    ambient_luma: float = 128.0
    is_synthetic: bool = False


def compute_horizon_shift(
    pitch_deg: float,
    *,
    v_fov_deg: float = 56.0,
    height: int = 480,
    max_ratio: float = 0.16,
) -> int:
    """根据俯仰角计算走廊地平线垂直像素偏移（抬头 pitch>0 -> 分割线下移）。"""
    if not math.isfinite(pitch_deg) or v_fov_deg <= 0 or height <= 0:
        return 0
    raw = (float(pitch_deg) / float(v_fov_deg)) * float(height)
    limit = float(height) * max(0.05, min(0.28, float(max_ratio)))
    return int(round(max(-limit, min(limit, raw))))


def compute_roll_offset(
    roll_deg: float,
    *,
    width: int = 640,
    max_shift_px: float = 48.0,
) -> int:
    """根据横滚角计算安全走廊水平微偏补偿，防歪头时误切左右区。"""
    if not math.isfinite(roll_deg) or width <= 0:
        return 0
    ratio = max(-1.0, min(1.0, float(roll_deg) / 35.0))
    return int(round(ratio * min(max_shift_px, width * 0.12)))


def build_corridor_layout(
    width: int = 640,
    height: int = 480,
    *,
    pitch_deg: float = 0.0,
    roll_deg: float = 0.0,
) -> ZoneLayout:
    """划分左 / 中 / 右 / 悬空防撞头 / 地面台阶防踩空 5 个不重叠安全区。"""
    w = max(60, int(width))
    h = max(60, int(height))
    dy = compute_horizon_shift(pitch_deg, height=h)
    dx = compute_roll_offset(roll_deg, width=w)

    # 保持悬空区、主走廊区、地面区各自最小高度，防止极限俯仰时扇区塌缩
    min_band = max(16, int(h * 0.16))
    top_y = max(min_band, min(h - 2 * min_band, round(h * 0.25) + dy))
    bot_y = max(top_y + min_band, min(h - min_band, round(h * 0.72) + dy))

    min_col = max(16, int(w * 0.18))
    left_x = max(min_col, min(w - 2 * min_col, round(w * 0.32) + dx))
    right_x = max(left_x + min_col, min(w - min_col, round(w * 0.68) + dx))

    boxes = {
        CorridorZone.OVERHEAD: ZoneBox(CorridorZone.OVERHEAD, 0, 0, w, top_y),
        CorridorZone.LEFT: ZoneBox(CorridorZone.LEFT, 0, top_y, left_x, bot_y),
        CorridorZone.CENTER: ZoneBox(CorridorZone.CENTER, left_x, top_y, right_x, bot_y),
        CorridorZone.RIGHT: ZoneBox(CorridorZone.RIGHT, right_x, top_y, w, bot_y),
        CorridorZone.GROUND: ZoneBox(CorridorZone.GROUND, 0, bot_y, w, h),
    }
    return ZoneLayout(
        width=w,
        height=h,
        pitch_deg=float(pitch_deg) if math.isfinite(pitch_deg) else 0.0,
        roll_deg=float(roll_deg) if math.isfinite(roll_deg) else 0.0,
        horizon_shift_px=dy,
        roll_shift_px=dx,
        boxes=boxes,
    )


def _percentile(sorted_vals: Sequence[float], q: float) -> float:
    """无依赖线性插值分位数（要求 `sorted_vals` 已升序且非空）。"""
    n = len(sorted_vals)
    if n == 1:
        return sorted_vals[0]
    pos = max(0.0, min(1.0, q)) * (n - 1)
    lo = int(math.floor(pos))
    hi = min(n - 1, lo + 1)
    frac = pos - lo
    return sorted_vals[lo] * (1.0 - frac) + sorted_vals[hi] * frac


def _query_depth(
    depth_model: Any,
    depth_tensor: Any,
    x: int,
    y: int,
    image_width: int,
    image_height: int,
    fit: Any = None,
) -> float:
    """安全调用 `YOLO26Depth.get_distance(depth, x, y, image_width, image_height, fit)`。"""
    if fit is None:
        return float(depth_model.get_distance(depth_tensor, x, y, image_width, image_height))
    return float(depth_model.get_distance(depth_tensor, x, y, image_width, image_height, fit))


def distance_to_turbo_rgb(
    dist_m: float,
    *,
    min_m: float = 0.35,
    max_m: float = 5.0,
) -> Tuple[int, int, int]:
    """低眩光暗调科学伪彩深度映射（近珊瑚红/暖琥珀 -> 中沉稳青蓝 -> 远深靛黑）。"""
    if not math.isfinite(dist_m) or dist_m <= 0.0:
        return (36, 40, 48)
    span = max(0.2, max_m - min_m)
    t = max(0.0, min(1.0, (dist_m - min_m) / span))
    # 6 段暗调 Inferno/Turbo 科学色带，消除刺眼明黄马赛克，融入深曜石仪器底色
    stops = (
        (0.00, (224, 74, 48)),    # 极近警报低噪珊瑚红
        (0.18, (228, 124, 44)),   # 近距暖橙
        (0.36, (214, 158, 42)),   # 中近暗琥珀
        (0.56, (52, 130, 146)),   # 安全沉稳青蓝
        (0.78, (28, 68, 118)),    # 较远深钴蓝
        (1.00, (18, 38, 92)),     # 远距沉入深靛蓝（满足 far_B > near_B）
    )
    for i in range(len(stops) - 1):
        t0, c0 = stops[i]
        t1, c1 = stops[i + 1]
        if t <= t1:
            u = (t - t0) / max(1e-6, t1 - t0)
            return (
                round(c0[0] + (c1[0] - c0[0]) * u),
                round(c0[1] + (c1[1] - c0[1]) * u),
                round(c0[2] + (c1[2] - c0[2]) * u),
            )
    return stops[-1][1]


class SyntheticDepthField:
    """PC 单测与 `--dry-run` 演练用合成深度场（兼容 `get_distance` 官方 5/6 参签名）。"""

    def __init__(
        self,
        *,
        default_m: float = 3.2,
        zone_fn: Optional[Callable[[int, int, int, int], float]] = None,
    ) -> None:
        self.default_m = float(default_m)
        self._zone_fn = zone_fn

    def get_distance(
        self,
        depth_tensor: Any,
        x: int,
        y: int,
        image_width: int,
        image_height: int,
        fit: Any = None,
    ) -> float:
        _ = (depth_tensor, fit)
        if self._zone_fn is not None:
            return float(self._zone_fn(x, y, image_width, image_height))
        if isinstance(depth_tensor, dict):
            # 按归一化坐标区域精确匹配对应键；未指定的区回退 default_m，不向邻区泄漏
            nx = x / max(1, image_width)
            ny = y / max(1, image_height)
            if ny < 0.25:
                return float(depth_tensor.get("overhead", self.default_m))
            if ny >= 0.72:
                val = depth_tensor.get("ground", self.default_m)
                if callable(val):
                    return float(val(nx, ny))
                return float(val)
            if nx < 0.32:
                return float(depth_tensor.get("left", self.default_m))
            if nx >= 0.68:
                return float(depth_tensor.get("right", self.default_m))
            return float(depth_tensor.get("center", self.default_m))
        return self.default_m


class DepthCorridorAnalyzer:
    """5 区 3D 走廊距离聚合器（含可靠分位数过滤、台阶落差防踩空与地面基线自适应）。"""

    def __init__(
        self,
        *,
        width: int = 640,
        height: int = 480,
        grid_x: int = 5,
        grid_y: int = 4,
        quantile: float = 0.15,
        min_valid_m: float = 0.12,
        max_valid_m: float = 15.0,
        ground_drop_ratio: float = 1.45,
        ground_drop_min_delta_m: float = 0.45,
        cal_a: float = 1.0,
        cal_b: float = 0.0,
        fit: Any = None,
    ) -> None:
        self.width = int(width)
        self.height = int(height)
        self.grid_x = max(2, int(grid_x))
        self.grid_y = max(2, int(grid_y))
        self.quantile = max(0.0, min(0.5, float(quantile)))
        self.min_valid_m = float(min_valid_m)
        self.max_valid_m = float(max_valid_m)
        self.ground_drop_ratio = max(1.1, float(ground_drop_ratio))
        self.ground_drop_min_delta_m = max(0.15, float(ground_drop_min_delta_m))
        self.cal_a = float(cal_a)
        self.cal_b = float(cal_b)
        self.fit = fit
        self._ground_baseline_m: Optional[float] = None

    def reset_baseline(self) -> None:
        self._ground_baseline_m = None

    def _sample_zone(self, depth_model: Any, depth_tensor: Any, box: ZoneBox) -> ZoneReading:
        vals: List[float] = []
        row_buckets: List[List[float]] = [[] for _ in range(self.grid_y)]
        total = 0

        pad_x = max(2, box.w // 12)
        pad_y = max(2, box.h // 12)
        x_start = box.x1 + pad_x
        x_end = max(x_start, box.x2 - pad_x - 1)
        y_start = box.y1 + pad_y
        y_end = max(y_start, box.y2 - pad_y - 1)

        for gy in range(self.grid_y):
            ty = gy / max(1, self.grid_y - 1)
            y = max(0, min(self.height - 1, round(y_start + (y_end - y_start) * ty)))
            for gx in range(self.grid_x):
                tx = gx / max(1, self.grid_x - 1)
                x = max(0, min(self.width - 1, round(x_start + (x_end - x_start) * tx)))
                total += 1
                raw = _query_depth(depth_model, depth_tensor, x, y, self.width, self.height, self.fit)
                dist = raw if (self.cal_a == 1.0 and self.cal_b == 0.0) else calibrate_depth_value(raw, self.cal_a, self.cal_b)
                if math.isfinite(dist) and self.min_valid_m <= dist <= self.max_valid_m:
                    vals.append(dist)
                    if box.zone == CorridorZone.GROUND:
                        row_buckets[gy].append(dist)

        valid_count = len(vals)
        valid_ratio = valid_count / max(1, total)
        if valid_count == 0:
            return ZoneReading(
                zone=box.zone,
                min_distance_m=float("nan"),
                median_distance_m=float("nan"),
                valid_ratio=0.0,
                sample_count=total,
                valid_count=0,
            )

        vals.sort()
        min_d = _percentile(vals, self.quantile)
        med_d = _percentile(vals, 0.5)

        drop_risk = False
        drop_delta = 0.0
        if box.zone == CorridorZone.GROUND and valid_ratio >= 0.35:
            # 1. 与历史平地基线对比，检测前方整体骤降（向下台阶/坑洞）
            if self._ground_baseline_m is not None:
                delta_vs_base = med_d - self._ground_baseline_m
                if delta_vs_base >= self.ground_drop_min_delta_m and med_d >= self._ground_baseline_m * self.ground_drop_ratio:
                    drop_risk = True
                    drop_delta = max(drop_delta, delta_vs_base)
            # 2. 同一帧地面行间深度阶跃检测（仅响应陡峭台阶跳变，抑制正常平地线性透视坡度误报）
            row_medians: List[float] = []
            for bucket in row_buckets:
                if bucket:
                    bucket.sort()
                    row_medians.append(_percentile(bucket, 0.5))
            if len(row_medians) >= 3:
                # row_medians[0] 为最远（上沿），row_medians[-1] 为最近（脚前）
                # step > 0 表示从脚前向远方距离增加（可能为向下落差）
                steps = [row_medians[i] - row_medians[i + 1] for i in range(len(row_medians) - 1)]
                max_step = max(steps)
                max_idx = steps.index(max_step)
                other_steps = sorted(abs(s) for i, s in enumerate(steps) if i != max_idx)
                other_med = _percentile(other_steps, 0.5) if other_steps else 0.0
                far_med = row_medians[max_idx]
                near_med = row_medians[max_idx + 1]
                # 必须同时满足：绝对跳变够大 + 比值达标 + 显著陡于其余行的正常透视渐变（>= 2x）
                if (
                    max_step >= self.ground_drop_min_delta_m
                    and far_med >= max(self.min_valid_m, near_med) * self.ground_drop_ratio
                    and max_step >= max(self.ground_drop_min_delta_m * 0.75, other_med * 2.0)
                ):
                    drop_risk = True
                    drop_delta = max(drop_delta, max_step)
            elif len(row_medians) == 2:
                u_med, l_med = row_medians[0], row_medians[1]
                delta_row = u_med - l_med
                if delta_row >= self.ground_drop_min_delta_m and u_med >= max(self.min_valid_m, l_med) * self.ground_drop_ratio:
                    drop_risk = True
                    drop_delta = max(drop_delta, delta_row)
            # 仅在非落差帧平滑更新地面基线，避免台阶把基线拉偏
            if not drop_risk:
                if self._ground_baseline_m is None:
                    self._ground_baseline_m = med_d
                else:
                    self._ground_baseline_m = 0.85 * self._ground_baseline_m + 0.15 * med_d

        return ZoneReading(
            zone=box.zone,
            min_distance_m=min_d,
            median_distance_m=med_d,
            valid_ratio=valid_ratio,
            sample_count=total,
            valid_count=valid_count,
            drop_off_risk=drop_risk,
            drop_off_delta_m=drop_delta,
        )

    def analyze(
        self,
        depth_model: Any,
        depth_tensor: Any,
        *,
        timestamp: float,
        pitch_deg: float = 0.0,
        roll_deg: float = 0.0,
        ambient_luma: float = 128.0,
        is_synthetic: bool = False,
    ) -> CorridorFrame:
        layout = build_corridor_layout(self.width, self.height, pitch_deg=pitch_deg, roll_deg=roll_deg)
        readings: Dict[CorridorZone, ZoneReading] = {}
        for zone, box in layout.boxes.items():
            readings[zone] = self._sample_zone(depth_model, depth_tensor, box)
        return CorridorFrame(
            timestamp=float(timestamp),
            layout=layout,
            readings=readings,
            ambient_luma=float(ambient_luma),
            is_synthetic=bool(is_synthetic),
        )


def render_depth_pseudocolor_grid(
    depth_model: Any,
    depth_tensor: Any,
    canvas,
    *,
    view_x: int = 0,
    view_y: int = 44,
    view_w: int = 640,
    view_h: int = 312,
    image_width: int = 640,
    image_height: int = 480,
    cols: int = 16,
    rows: int = 8,
    fit: Any = None,
) -> None:
    """用暗调科学伪彩线性插值渲染平滑深度热图（消除马赛克，零 Pillow 依赖）。"""
    if canvas is None:
        return
    try:
        from pinecore.ui import make_color
    except ImportError:  # pragma: no cover
        return
    # 优先用 cv2 线性插值消除块状马赛克（640×306 上 <2ms）
    try:
        import cv2  # type: ignore
        import numpy as np  # type: ignore
        from maix import image as maix_image  # type: ignore

        gc_n = max(2, int(cols))
        gr_n = max(2, int(rows))
        small = np.zeros((gr_n, gc_n, 3), dtype=np.uint8)
        for r in range(gr_n):
            sy = max(0, min(image_height - 1, round((r + 0.5) / gr_n * image_height)))
            for c in range(gc_n):
                sx = max(0, min(image_width - 1, round((c + 0.5) / gc_n * image_width)))
                d = _query_depth(depth_model, depth_tensor, sx, sy, image_width, image_height, fit)
                small[r, c] = distance_to_turbo_rgb(d)
        smooth = cv2.resize(small, (int(view_w), int(view_h)), interpolation=cv2.INTER_LINEAR)
        mimg = maix_image.cv2image(np.ascontiguousarray(smooth), bgr=False, copy=True)
        canvas.draw_image(int(view_x), int(view_y), mimg)
        return
    except Exception:
        pass
    cell_w = max(1, view_w // max(1, cols))
    cell_h = max(1, view_h // max(1, rows))
    for r in range(rows):
        sy = max(0, min(image_height - 1, round((r + 0.5) / rows * image_height)))
        dy = view_y + r * cell_h
        h = (view_y + view_h - dy) if r == rows - 1 else cell_h
        for c in range(cols):
            sx = max(0, min(image_width - 1, round((c + 0.5) / cols * image_width)))
            dx = view_x + c * cell_w
            w = (view_x + view_w - dx) if c == cols - 1 else cell_w
            d = _query_depth(depth_model, depth_tensor, sx, sy, image_width, image_height, fit)
            rgb = distance_to_turbo_rgb(d)
            canvas.draw_rect(dx, dy, w, h, color=make_color(rgb), thickness=-1)
