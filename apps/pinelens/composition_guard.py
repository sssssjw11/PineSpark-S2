"""PineLens Pro 端侧毫秒级骨架构图守门与 3D 景深杂物分离引擎。

模型接口核实（对照 MaixPy 4.12.6 官方文档与板端 `/root/models/`）：
1. `nn.YOLO11("/root/models/yolo11n_pose.mud", dual_buff=True)`：
   - `obj.points` 为扁平 17 点 COCO 骨架数组 `[x0, y0, x1, y1, ..., x16, y16]`；
   - 坐标 `< 0` 或非有限值代表无效/遮挡关键点。
2. `nn.DepthAnything("/root/models/depth_anything_v2_vits.mud", dual_buff=True)`：
   - 仅输出相对深度（非绝对米数！），默认视差语义 `closer_is_larger=True`；
   - 专门用于衡量人物头部与头顶上方/周围背景的相对景深分离度，抓出“头顶长电线杆/紧贴杂物”。
3. 全绿灯达标连续保持后触发 `FillLight` B25 眼神光短闪，并支持默认关闭的可选 USB HID 手机快门。
"""

from __future__ import annotations

import math
import statistics
from dataclasses import dataclass, field
from typing import Any, Dict, List, Optional, Sequence, Tuple

# 标准 COCO-17 关键点索引
KP_NOSE = 0
KP_LEFT_EYE = 1
KP_RIGHT_EYE = 2
KP_LEFT_EAR = 3
KP_RIGHT_EAR = 4
KP_LEFT_SHOULDER = 5
KP_RIGHT_SHOULDER = 6
KP_LEFT_ELBOW = 7
KP_RIGHT_ELBOW = 8
KP_LEFT_WRIST = 9
KP_RIGHT_WRIST = 10
KP_LEFT_HIP = 11
KP_RIGHT_HIP = 12
KP_LEFT_KNEE = 13
KP_RIGHT_KNEE = 14
KP_LEFT_ANKLE = 15
KP_RIGHT_ANKLE = 16

JOINT_NAMES_ZH: Dict[int, str] = {
    KP_LEFT_ELBOW: "左肘",
    KP_RIGHT_ELBOW: "右肘",
    KP_LEFT_WRIST: "左腕",
    KP_RIGHT_WRIST: "右腕",
    KP_LEFT_KNEE: "左膝",
    KP_RIGHT_KNEE: "右膝",
    KP_LEFT_ANKLE: "左踝",
    KP_RIGHT_ANKLE: "右踝",
}

# 默认严格监控的下半身切关节禁区（膝盖/脚踝）
CRITICAL_BOTTOM_JOINTS = (KP_LEFT_KNEE, KP_RIGHT_KNEE, KP_LEFT_ANKLE, KP_RIGHT_ANKLE)

# 标准三分法 4 个黄金交点（归一化）
RULE_OF_THIRDS_POINTS: Tuple[Tuple[float, float], ...] = (
    (1.0 / 3.0, 1.0 / 3.0),
    (2.0 / 3.0, 1.0 / 3.0),
    (1.0 / 3.0, 2.0 / 3.0),
    (2.0 / 3.0, 2.0 / 3.0),
)

# USB HID Boot Keyboard Page 0x07 Volume Up 键码（部分手机支持快门；默认关闭防误触）
HID_USAGE_VOLUME_UP = 0x80


@dataclass
class CompositionConfig:
    """构图守门阈值（支持 O5 双边导演动态调优）。"""

    headroom_min: float = 0.06
    headroom_max: float = 0.18
    cut_joint_bottom_margin: float = 0.065   # 底边 6.5% 禁区切膝盖/脚踝红警
    cut_joint_side_margin: float = 0.025     # 左右边切肘腕预警
    thirds_good_radius: float = 0.12         # 三分法交点达标归一化偏移
    # DepthAnything 相对景深防“头顶长棍/贴杂物”参数
    closer_is_larger: bool = True
    clutter_close_delta: float = 0.16        # 归一化相对深度差 <= 0.16 视为与头近距粘连
    clutter_area_ratio_alert: float = 0.12   # 头顶扇区粘连像素占比超 12% 报警
    clutter_pole_column_ratio: float = 0.45  # 单列竖向连续粘连 >= 45% 判定为“电线杆/立柱”干扰
    # 决定性瞬间全绿灯保持与冷却
    green_hold_sec: float = 0.45
    green_cooldown_sec: float = 2.0
    enable_hid_shutter: bool = False         # 默认关闭，防误触连线手机

    def to_dict(self) -> Dict[str, Any]:
        return {
            "headroom_min": round(self.headroom_min, 3),
            "headroom_max": round(self.headroom_max, 3),
            "cut_joint_bottom_margin": round(self.cut_joint_bottom_margin, 3),
            "thirds_good_radius": round(self.thirds_good_radius, 3),
            "closer_is_larger": self.closer_is_larger,
            "clutter_close_delta": round(self.clutter_close_delta, 3),
            "clutter_area_ratio_alert": round(self.clutter_area_ratio_alert, 3),
            "green_hold_sec": round(self.green_hold_sec, 2),
            "enable_hid_shutter": self.enable_hid_shutter,
        }


@dataclass(frozen=True)
class PoseKeypoints:
    """安全解析后的 COCO-17 关键点快照（None 表示无效或被遮挡）。"""

    points: Tuple[Optional[Tuple[float, float]], ...]
    bbox: Optional[Tuple[int, int, int, int]] = None
    score: float = 0.0

    def get(self, idx: int) -> Optional[Tuple[float, float]]:
        if 0 <= idx < len(self.points):
            return self.points[idx]
        return None

    def valid_count(self) -> int:
        return sum(1 for p in self.points if p is not None)


@dataclass(frozen=True)
class DepthClutterResult:
    """头顶与周边 3D 相对景深分离度分析结果。"""

    evaluated: bool
    separation_score: float       # [0, 1]，越大越干净分离
    clutter_ratio: float          # 头顶区域与头部同深度的像素占比
    pole_detected: bool           # 是否检出“头顶长电线杆/立柱”细长干扰
    alert: bool
    head_rel_depth: float
    bg_rel_depth: float
    message: str


@dataclass(frozen=True)
class CompositionMetrics:
    """单帧构图硬指标全量快照（供 HUD / 场记卡 / O5 双边导演共用）。"""

    has_person: bool
    headroom_ratio: Optional[float]
    headroom_status: str          # "ok" | "too_tight" | "too_loose" | "unknown"
    cut_joints: Tuple[str, ...]
    thirds_offset: Optional[float]
    thirds_target: Tuple[float, float]
    thirds_status: str            # "ok" | "offset" | "unknown"
    thirds_hint: str
    clutter: DepthClutterResult
    horizon_ok: bool
    pitch_ok: bool
    all_green: bool
    advice: str
    head_center_px: Optional[Tuple[int, int]] = None
    head_top_y_px: Optional[int] = None
    subject_center_px: Optional[Tuple[int, int]] = None

    def to_dict(self) -> Dict[str, Any]:
        return {
            "has_person": self.has_person,
            "headroom_ratio": None if self.headroom_ratio is None else round(self.headroom_ratio, 4),
            "headroom_status": self.headroom_status,
            "cut_joints": list(self.cut_joints),
            "thirds_offset": None if self.thirds_offset is None else round(self.thirds_offset, 4),
            "thirds_status": self.thirds_status,
            "thirds_hint": self.thirds_hint,
            "depth_evaluated": self.clutter.evaluated,
            "depth_separation": round(self.clutter.separation_score, 3),
            "depth_clutter_ratio": round(self.clutter.clutter_ratio, 3),
            "depth_pole_detected": self.clutter.pole_detected,
            "depth_alert": self.clutter.alert,
            "depth_message": self.clutter.message,
            "horizon_ok": self.horizon_ok,
            "pitch_ok": self.pitch_ok,
            "all_green": self.all_green,
            "advice": self.advice,
        }


def _safe_xy(x: Any, y: Any) -> Optional[Tuple[float, float]]:
    if isinstance(x, bool) or isinstance(y, bool):
        return None
    try:
        fx, fy = float(x), float(y)
    except (TypeError, ValueError):
        return None
    if not (math.isfinite(fx) and math.isfinite(fy)):
        return None
    # MaixPy YOLO11Pose 文档规定：关键点坐标 < 0 代表无效/低于阈值
    if fx < 0.0 or fy < 0.0:
        return None
    return (fx, fy)


def parse_yolo11_pose_points(
    points: Sequence[Any],
    *,
    bbox: Optional[Tuple[int, int, int, int]] = None,
    score: float = 0.0,
) -> PoseKeypoints:
    """安全解析 `nn.YOLO11` pose 扁平 `obj.points` (`[x0, y0, ..., x16, y16]`)。

    同时兼容点元组/字典列表 `[(x, y), ...]`，无效点统一转为 `None`（绝不越界报错）。
    """
    slots: List[Optional[Tuple[float, float]]] = [None] * 17
    if not points:
        return PoseKeypoints(points=tuple(slots), bbox=bbox, score=float(score))

    first = points[0]
    if isinstance(first, (int, float)) and not isinstance(first, bool):
        pairs = min(17, len(points) // 2)
        for i in range(pairs):
            slots[i] = _safe_xy(points[2 * i], points[2 * i + 1])
    else:
        count = min(17, len(points))
        for i in range(count):
            pt = points[i]
            if isinstance(pt, (tuple, list)) and len(pt) >= 2:
                slots[i] = _safe_xy(pt[0], pt[1])
            elif isinstance(pt, dict) and "x" in pt and "y" in pt:
                slots[i] = _safe_xy(pt["x"], pt["y"])
            elif hasattr(pt, "x") and hasattr(pt, "y"):
                slots[i] = _safe_xy(pt.x, pt.y)
    return PoseKeypoints(points=tuple(slots), bbox=bbox, score=float(score))


def _estimate_head_geometry(pose: PoseKeypoints, img_w: int, img_h: int) -> Tuple[Optional[Tuple[int, int]], Optional[int], int]:
    """根据鼻/眼/耳与肩宽估算 `(head_center_px, head_top_y_px, head_radius_px)`。"""
    head_pts = [p for idx in (KP_NOSE, KP_LEFT_EYE, KP_RIGHT_EYE, KP_LEFT_EAR, KP_RIGHT_EAR) if (p := pose.get(idx)) is not None]
    ls, rs = pose.get(KP_LEFT_SHOULDER), pose.get(KP_RIGHT_SHOULDER)

    if not head_pts:
        if pose.bbox is not None:
            bx, by, bw, bh = pose.bbox
            if bw > 4 and bh > 4:
                r = max(10, int(round(min(bw, bh) * 0.16)))
                return (int(round(bx + bw * 0.5)), int(round(by + r))), max(0, int(round(by))), r
        return None, None, 0

    hx = sum(p[0] for p in head_pts) / len(head_pts)
    hy = sum(p[1] for p in head_pts) / len(head_pts)

    # 估算头半径：优先用肩宽 / 2.6，其次用眼距 * 1.6，最后用 bbox 高度比例
    radius = 0.0
    if ls is not None and rs is not None:
        shoulder_w = math.hypot(rs[0] - ls[0], rs[1] - ls[1])
        radius = shoulder_w * 0.36
    le, re = pose.get(KP_LEFT_EYE), pose.get(KP_RIGHT_EYE)
    if radius < 8.0 and le is not None and re is not None:
        eye_d = math.hypot(re[0] - le[0], re[1] - le[1])
        radius = eye_d * 1.85
    if radius < 8.0 and pose.bbox is not None:
        radius = pose.bbox[3] * 0.11
    if radius < 8.0:
        radius = min(img_w, img_h) * 0.065

    radius_i = max(8, min(int(round(radius)), int(min(img_w, img_h) * 0.25)))
    # 眼/鼻位于头高度中下部，头顶向上外推约 1.15 倍半径
    head_top = int(round(hy - radius_i * 1.15))
    if pose.bbox is not None and pose.bbox[1] >= 0:
        # 结合检测框上沿做保守平滑，避免纯鼻点外推过度偏上
        head_top = min(head_top, int(round(pose.bbox[1]))) if head_top > pose.bbox[1] else max(pose.bbox[1] - int(radius_i * 0.15), head_top)
    cx = max(0, min(img_w - 1, int(round(hx))))
    cy = max(0, min(img_h - 1, int(round(hy))))
    return (cx, cy), head_top, radius_i


def _normalize_depth_2d(depth_map: Any) -> Optional[Tuple[List[List[float]], int, int]]:
    """把 2D numpy 数组或嵌套列表统一转为只读 float 矩阵与 `(rows, cols)`。"""
    if depth_map is None:
        return None
    # 兼容 numpy ndarray（无硬依赖 numpy）
    shape = getattr(depth_map, "shape", None)
    if shape is not None and len(shape) >= 2:
        rows = int(shape[0])
        cols = int(shape[1])
        if rows <= 0 or cols <= 0:
            return None
        # 若为 (1, H, W) 或 (H, W, 1) 挤压维度
        arr = depth_map
        if len(shape) == 3:
            if shape[0] == 1:
                arr = depth_map[0]
                rows, cols = int(shape[1]), int(shape[2])
            elif shape[2] == 1:
                rows, cols = int(shape[0]), int(shape[1])
                data_list = [[float(depth_map[r, c, 0]) for c in range(cols)] for r in range(rows)]
                return data_list, rows, cols
            else:
                return None
        # 快速转为 Python list（避免大量标量 __getitem__ 开销）
        if hasattr(arr, "tolist"):
            raw_list = arr.tolist()
            if raw_list and isinstance(raw_list[0], (list, tuple)):
                return [[float(v) for v in row] for row in raw_list], len(raw_list), len(raw_list[0])
        return [[float(arr[r, c]) for c in range(cols)] for r in range(rows)], rows, cols

    if isinstance(depth_map, (list, tuple)) and depth_map and isinstance(depth_map[0], (list, tuple)):
        rows = len(depth_map)
        cols = len(depth_map[0])
        if cols <= 0:
            return None
        return [[float(v) for v in row[:cols]] for row in depth_map], rows, cols
    return None


def _extract_depth_array_2d(depth_map: Any) -> Any:
    """若存在 NumPy 且输入为 ndarray，直接返回 2D float32 视图（零大列表拷贝）；否则返回 None。"""
    shape = getattr(depth_map, "shape", None)
    if shape is None or not hasattr(depth_map, "dtype"):
        return None
    try:
        import numpy as np  # type: ignore

        arr = np.asarray(depth_map, dtype=np.float32)
    except Exception:
        return None
    if arr.ndim == 3:
        if arr.shape[0] == 1:
            arr = arr[0]
        elif arr.shape[2] == 1:
            arr = arr[:, :, 0]
        else:
            return None
    if arr.ndim != 2 or arr.shape[0] <= 0 or arr.shape[1] <= 0:
        return None
    return arr


def _evaluate_depth_clutter_numpy(
    arr: Any,
    head_center_px: Tuple[int, int],
    head_top_y_px: int,
    head_radius_px: int,
    image_width: int,
    image_height: int,
    cfg: CompositionConfig,
) -> DepthClutterResult:
    """向量化 NumPy 景深杂物分离快路径（480×640 下 <1ms 且无 Python 对象风暴）。"""
    import numpy as np  # type: ignore

    rows, cols = int(arr.shape[0]), int(arr.shape[1])
    stride_r = max(1, rows // 40)
    stride_c = max(1, cols // 40)
    sub = arr[::stride_r, ::stride_c]
    finite_sub = sub[np.isfinite(sub)]
    if finite_sub.size < 6:
        return DepthClutterResult(
            evaluated=False, separation_score=1.0, clutter_ratio=0.0,
            pole_detected=False, alert=False, head_rel_depth=0.0, bg_rel_depth=0.0,
            message="景深值无效",
        )
    d_min = float(np.min(finite_sub))
    d_max = float(np.max(finite_sub))
    span = d_max - d_min
    if span < 1e-5:
        return DepthClutterResult(
            evaluated=True, separation_score=0.0, clutter_ratio=0.0,
            pole_detected=False, alert=False, head_rel_depth=0.5, bg_rel_depth=0.5,
            message="景深平坦无分层",
        )

    def _norm_patch(patch: Any) -> Any:
        n = (patch - d_min) / span
        return n if cfg.closer_is_larger else (1.0 - n)

    def _px_to_rc(px: float, py: float) -> Tuple[int, int]:
        c = max(0, min(cols - 1, int(round(px / max(1, image_width) * (cols - 1)))))
        r = max(0, min(rows - 1, int(round(py / max(1, image_height) * (rows - 1)))))
        return r, c

    hx, hy = head_center_px
    r_head = max(6, head_radius_px)
    hr1, hc1 = _px_to_rc(hx - r_head * 0.45, hy - r_head * 0.45)
    hr2, hc2 = _px_to_rc(hx + r_head * 0.45, hy + r_head * 0.35)
    head_patch = arr[hr1 : max(hr1, hr2) + 1, hc1 : max(hc1, hc2) + 1]
    head_fin = head_patch[np.isfinite(head_patch)]
    if head_fin.size == 0:
        return DepthClutterResult(
            evaluated=False, separation_score=1.0, clutter_ratio=0.0,
            pole_detected=False, alert=False, head_rel_depth=0.0, bg_rel_depth=0.0,
            message="头部景深无效",
        )
    head_d = float(np.median(_norm_patch(head_fin)))

    if head_top_y_px <= 2:
        return DepthClutterResult(
            evaluated=False, separation_score=1.0, clutter_ratio=0.0,
            pole_detected=False, alert=False, head_rel_depth=head_d, bg_rel_depth=0.0,
            message="头顶贴近上边沿",
        )
    top_y_start = max(0, head_top_y_px - int(r_head * 2.2))
    top_y_end = max(top_y_start, head_top_y_px - max(3, int(r_head * 0.42)))
    ar1, ac1 = _px_to_rc(hx - r_head * 1.15, top_y_start)
    ar2, ac2 = _px_to_rc(hx + r_head * 1.15, top_y_end)
    if ar2 >= hr1 and ar2 > 0:
        ar2 = max(0, hr1 - 1)
    if ar1 > ar2:
        return DepthClutterResult(
            evaluated=False, separation_score=1.0, clutter_ratio=0.0,
            pole_detected=False, alert=False, head_rel_depth=head_d, bg_rel_depth=0.0,
            message="头顶余量不足采样",
        )

    above_patch = arr[ar1 : max(ar1, ar2) + 1, ac1 : max(ac1, ac2) + 1]
    valid_mask = np.isfinite(above_patch)
    valid_count = int(np.count_nonzero(valid_mask))
    if valid_count == 0:
        return DepthClutterResult(
            evaluated=False, separation_score=1.0, clutter_ratio=0.0,
            pole_detected=False, alert=False, head_rel_depth=head_d, bg_rel_depth=0.0,
            message="头顶超出画面",
        )

    norm_above = _norm_patch(above_patch)
    close_mask = valid_mask & (norm_above >= (head_d - cfg.clutter_close_delta))
    col_totals = np.count_nonzero(valid_mask, axis=0)
    col_closes = np.count_nonzero(close_mask, axis=0)
    pole_ratio_thr = max(0.05, min(1.0, float(cfg.clutter_pole_column_ratio)))
    pole_cols = (col_totals >= 2) & ((col_closes / np.maximum(1, col_totals)) >= pole_ratio_thr)
    pole_detected = bool(np.any(pole_cols))

    bg_d = float(np.median(norm_above[valid_mask]))
    clutter_ratio = float(np.count_nonzero(close_mask)) / max(1, valid_count)
    raw_sep = max(0.0, min(1.0, (head_d - bg_d) * 1.8))
    alert = pole_detected or (clutter_ratio >= cfg.clutter_area_ratio_alert)
    if pole_detected:
        msg = "警惕:头顶疑似长出电线杆/立柱"
    elif alert:
        msg = f"背景紧贴头部({clutter_ratio * 100:.0f}%)"
    else:
        msg = f"背景景深干净(分离{raw_sep:.2f})"

    return DepthClutterResult(
        evaluated=True,
        separation_score=round(raw_sep, 3),
        clutter_ratio=round(clutter_ratio, 3),
        pole_detected=pole_detected,
        alert=alert,
        head_rel_depth=round(head_d, 3),
        bg_rel_depth=round(bg_d, 3),
        message=msg,
    )


def evaluate_depth_clutter(
    depth_map: Any,
    head_center_px: Optional[Tuple[int, int]],
    head_top_y_px: Optional[int],
    head_radius_px: int,
    image_width: int,
    image_height: int,
    config: Optional[CompositionConfig] = None,
) -> DepthClutterResult:
    """利用 DepthAnything 相对景深评估头部周边景深分离度，抓“头顶长电线杆/紧贴杂物”。

    重要：仅作相对景深分层，绝不输出任何绝对米数！
    """
    cfg = config or CompositionConfig()
    if depth_map is None or head_center_px is None or head_top_y_px is None or head_radius_px <= 0:
        return DepthClutterResult(
            evaluated=False,
            separation_score=1.0,
            clutter_ratio=0.0,
            pole_detected=False,
            alert=False,
            head_rel_depth=0.0,
            bg_rel_depth=0.0,
            message="景深未接入",
        )

    np_arr = _extract_depth_array_2d(depth_map)
    if np_arr is not None:
        return _evaluate_depth_clutter_numpy(
            np_arr,
            head_center_px,
            head_top_y_px,
            head_radius_px,
            image_width,
            image_height,
            cfg,
        )

    normed = _normalize_depth_2d(depth_map)
    if normed is None:
        return DepthClutterResult(
            evaluated=False,
            separation_score=1.0,
            clutter_ratio=0.0,
            pole_detected=False,
            alert=False,
            head_rel_depth=0.0,
            bg_rel_depth=0.0,
            message="景深未接入",
        )

    mat, rows, cols = normed
    # 计算全局有效深度范围以动态归一化 [0, 1]（免疫 DepthAnything 动态量纲漂移）
    stride_r = max(1, rows // 40)
    stride_c = max(1, cols // 40)
    global_vals: List[float] = []
    for r in range(0, rows, stride_r):
        row = mat[r]
        for c in range(0, cols, stride_c):
            v = row[c]
            if math.isfinite(v):
                global_vals.append(v)
    if len(global_vals) < 6:
        return DepthClutterResult(
            evaluated=False, separation_score=1.0, clutter_ratio=0.0,
            pole_detected=False, alert=False, head_rel_depth=0.0, bg_rel_depth=0.0,
            message="景深值无效",
        )
    d_min, d_max = min(global_vals), max(global_vals)
    span = d_max - d_min
    if span < 1e-5:
        return DepthClutterResult(
            evaluated=True, separation_score=0.0, clutter_ratio=0.0,
            pole_detected=False, alert=False, head_rel_depth=0.5, bg_rel_depth=0.5,
            message="景深平坦无分层",
        )

    def _norm(val: float) -> float:
        n = (val - d_min) / span
        return n if cfg.closer_is_larger else (1.0 - n)

    def _px_to_rc(px: float, py: float) -> Tuple[int, int]:
        c = max(0, min(cols - 1, int(round(px / max(1, image_width) * (cols - 1)))))
        r = max(0, min(rows - 1, int(round(py / max(1, image_height) * (rows - 1)))))
        return r, c

    hx, hy = head_center_px
    r_head = max(6, head_radius_px)
    hr1, hc1 = _px_to_rc(hx - r_head * 0.45, hy - r_head * 0.45)
    hr2, hc2 = _px_to_rc(hx + r_head * 0.45, hy + r_head * 0.35)
    head_samples: List[float] = []
    for r in range(hr1, max(hr1, hr2) + 1):
        for c in range(hc1, max(hc1, hc2) + 1):
            v = mat[r][c]
            if math.isfinite(v):
                head_samples.append(_norm(v))
    if not head_samples:
        return DepthClutterResult(
            evaluated=False, separation_score=1.0, clutter_ratio=0.0,
            pole_detected=False, alert=False, head_rel_depth=0.0, bg_rel_depth=0.0,
            message="头部景深无效",
        )
    head_d = float(statistics.median(head_samples))

    # 在头顶正上方留出安全间隙采样（避开发顶自身前景像素造成误报），专抓“头顶长电线杆/紧贴杂物”
    top_y_start = max(0, head_top_y_px - int(r_head * 2.2))
    top_y_end = max(top_y_start, head_top_y_px - max(3, int(r_head * 0.42)))
    if head_top_y_px <= 2:
        return DepthClutterResult(
            evaluated=False, separation_score=1.0, clutter_ratio=0.0,
            pole_detected=False, alert=False, head_rel_depth=head_d, bg_rel_depth=0.0,
            message="头顶贴近上边沿",
        )
    ar1, ac1 = _px_to_rc(hx - r_head * 1.15, top_y_start)
    ar2, ac2 = _px_to_rc(hx + r_head * 1.15, top_y_end)
    # 若低分辨率深度图映射后采样底行仍落在头部核心行上，则再向上退一行
    if ar2 >= hr1 and ar2 > 0:
        ar2 = max(0, hr1 - 1)
    if ar1 > ar2:
        return DepthClutterResult(
            evaluated=False, separation_score=1.0, clutter_ratio=0.0,
            pole_detected=False, alert=False, head_rel_depth=head_d, bg_rel_depth=0.0,
            message="头顶余量不足采样",
        )

    above_vals: List[float] = []
    close_count = 0
    col_hits = 0
    pole_detected = False

    # 逐列统计竖向连续与头深度相近的占比，抓细长立柱/电线杆
    for c in range(ac1, max(ac1, ac2) + 1):
        col_total = 0
        col_close = 0
        for r in range(ar1, max(ar1, ar2) + 1):
            v = mat[r][c]
            if not math.isfinite(v):
                continue
            nv = _norm(v)
            above_vals.append(nv)
            col_total += 1
            # 杂物深度与头接近，甚至比头更近（nv >= head_d - delta）
            if nv >= (head_d - cfg.clutter_close_delta):
                close_count += 1
                col_close += 1
        if col_total >= 2 and (col_close / col_total) >= max(0.05, min(1.0, float(cfg.clutter_pole_column_ratio))):
            col_hits += 1

    if col_hits >= 1:
        # 位于头顶中轴附近的竖向近景条带即为典型“头顶长电线杆”干扰
        pole_detected = True

    if not above_vals:
        return DepthClutterResult(
            evaluated=False, separation_score=1.0, clutter_ratio=0.0,
            pole_detected=False, alert=False, head_rel_depth=head_d, bg_rel_depth=0.0,
            message="头顶超出画面",
        )

    bg_d = float(statistics.median(above_vals))
    clutter_ratio = close_count / max(1, len(above_vals))
    # 分离度：背景越远于头部（head_d - bg_d 越大）得分越高
    raw_sep = max(0.0, min(1.0, (head_d - bg_d) * 1.8))
    alert = pole_detected or (clutter_ratio >= cfg.clutter_area_ratio_alert)
    if pole_detected:
        msg = "警惕:头顶疑似长出电线杆/立柱"
    elif alert:
        msg = f"背景紧贴头部({clutter_ratio * 100:.0f}%)"
    else:
        msg = f"背景景深干净(分离{raw_sep:.2f})"

    return DepthClutterResult(
        evaluated=True,
        separation_score=round(raw_sep, 3),
        clutter_ratio=round(clutter_ratio, 3),
        pole_detected=pole_detected,
        alert=alert,
        head_rel_depth=round(head_d, 3),
        bg_rel_depth=round(bg_d, 3),
        message=msg,
    )


def _check_cut_joints(pose: PoseKeypoints, img_w: int, img_h: int, cfg: CompositionConfig) -> Tuple[str, ...]:
    """检测画框边缘是否恰好切在膝盖/脚踝（红警）或肘/腕关节禁区。"""
    cut: List[str] = []
    bottom_band = img_h * (1.0 - cfg.cut_joint_bottom_margin)
    top_band = img_h * cfg.cut_joint_bottom_margin
    side_band = img_w * cfg.cut_joint_side_margin

    for idx in CRITICAL_BOTTOM_JOINTS:
        pt = pose.get(idx)
        if pt is None:
            continue
        _x, y = pt
        if bottom_band <= y <= img_h * 1.02 or (0.0 <= y <= top_band):
            cut.append(JOINT_NAMES_ZH[idx])

    for idx in (KP_LEFT_ELBOW, KP_RIGHT_ELBOW, KP_LEFT_WRIST, KP_RIGHT_WRIST):
        pt = pose.get(idx)
        if pt is None:
            continue
        x, y = pt
        if (0.0 <= x <= side_band) or (img_w - side_band <= x <= img_w * 1.02):
            cut.append(JOINT_NAMES_ZH[idx])
        elif bottom_band <= y <= img_h * 1.02:
            cut.append(JOINT_NAMES_ZH[idx])

    return tuple(cut)


def _check_rule_of_thirds(
    head_center: Optional[Tuple[int, int]],
    pose: PoseKeypoints,
    img_w: int,
    img_h: int,
    cfg: CompositionConfig,
) -> Tuple[Optional[float], Tuple[float, float], str, str, Optional[Tuple[int, int]]]:
    """计算主体视觉焦点相对最近三分法交点的归一化偏移与微调提示。"""
    subject = head_center
    if subject is None:
        ls, rs = pose.get(KP_LEFT_SHOULDER), pose.get(KP_RIGHT_SHOULDER)
        if ls is not None and rs is not None:
            subject = (int(round(0.5 * (ls[0] + rs[0]))), int(round(0.5 * (ls[1] + rs[1]))))
    if subject is None:
        return None, RULE_OF_THIRDS_POINTS[0], "unknown", "等待主体入镜", None

    nx = subject[0] / max(1, img_w)
    ny = subject[1] / max(1, img_h)
    best_pt = min(RULE_OF_THIRDS_POINTS, key=lambda p: math.hypot(nx - p[0], ny - p[1]))
    dist = math.hypot(nx - best_pt[0], ny - best_pt[1])
    if dist <= cfg.thirds_good_radius:
        return dist, best_pt, "ok", "三分点落位精准", subject

    dx = best_pt[0] - nx
    dy = best_pt[1] - ny
    hints: List[str] = []
    if abs(dx) > 0.06:
        hints.append("主体右移" if dx > 0 else "主体左移")
    if abs(dy) > 0.06:
        hints.append("镜头微仰" if dy > 0 else "镜头微俯")
    return dist, best_pt, "offset", ("/".join(hints) or "轻调构图"), subject


class AutoShutterGate:
    """全绿灯构图连续稳定触发器（防抖 + 冷却 + 可选 B25 眼神光/HID 快门）。"""

    def __init__(self, config: Optional[CompositionConfig] = None) -> None:
        self.config = config or CompositionConfig()
        self._green_since: Optional[float] = None
        self._last_fire_ts: float = -1e9
        self.fire_count = 0

    def reset(self) -> None:
        self._green_since = None

    def progress(self, now: float) -> float:
        if self._green_since is None:
            return 0.0
        return max(0.0, min(1.0, (now - self._green_since) / max(0.05, self.config.green_hold_sec)))

    def update(self, all_green: bool, now: float) -> bool:
        if not math.isfinite(now):
            return False
        if not all_green:
            self._green_since = None
            return False
        if (now - self._last_fire_ts) < self.config.green_cooldown_sec:
            return False
        if self._green_since is None:
            self._green_since = now
            return False
        if (now - self._green_since) >= self.config.green_hold_sec:
            self._last_fire_ts = now
            self._green_since = None
            self.fire_count += 1
            return True
        return False


class CompositionGuard:
    """PineLens 实时构图守门器（整合骨架 + 留白 + 三分法 + 景深杂物 + 水平仪）。"""

    def __init__(self, config: Optional[CompositionConfig] = None) -> None:
        self.config = config or CompositionConfig()
        self.shutter_gate = AutoShutterGate(self.config)
        self.last_metrics: Optional[CompositionMetrics] = None

    def evaluate(
        self,
        pose: Optional[PoseKeypoints],
        *,
        image_width: int = 640,
        image_height: int = 480,
        depth_map: Any = None,
        horizon_ok: bool = True,
        pitch_ok: bool = True,
    ) -> CompositionMetrics:
        cfg = self.config
        if pose is None or (pose.valid_count() == 0 and pose.bbox is None):
            clutter = DepthClutterResult(
                evaluated=False, separation_score=1.0, clutter_ratio=0.0,
                pole_detected=False, alert=False, head_rel_depth=0.0, bg_rel_depth=0.0,
                message="无人像",
            )
            res = CompositionMetrics(
                has_person=False,
                headroom_ratio=None,
                headroom_status="unknown",
                cut_joints=(),
                thirds_offset=None,
                thirds_target=RULE_OF_THIRDS_POINTS[0],
                thirds_status="unknown",
                thirds_hint="请引导被拍者入画",
                clutter=clutter,
                horizon_ok=horizon_ok,
                pitch_ok=pitch_ok,
                all_green=False,
                advice="等待人像进入取景框",
            )
            self.last_metrics = res
            return res

        head_center, head_top, head_radius = _estimate_head_geometry(pose, image_width, image_height)
        headroom: Optional[float] = None
        headroom_status = "unknown"
        if head_top is not None:
            headroom = head_top / max(1, image_height)
            if headroom < cfg.headroom_min:
                headroom_status = "too_tight"
            elif headroom > cfg.headroom_max:
                headroom_status = "too_loose"
            else:
                headroom_status = "ok"

        cut_joints = _check_cut_joints(pose, image_width, image_height, cfg)
        thirds_offset, thirds_target, thirds_status, thirds_hint, subject_px = _check_rule_of_thirds(
            head_center, pose, image_width, image_height, cfg
        )
        clutter = evaluate_depth_clutter(
            depth_map, head_center, head_top, head_radius, image_width, image_height, cfg
        )

        # 全绿灯硬条件：水平达标 + 无切关节 + 头顶留白甜区 + 无头顶杂物/电线杆
        all_green = (
            horizon_ok
            and pitch_ok
            and (len(cut_joints) == 0)
            and (headroom_status == "ok")
            and (not clutter.alert)
        )

        issues: List[str] = []
        if not horizon_ok:
            issues.append("先调平地平线")
        if cut_joints:
            issues.append(f"切关节红警:{'/'.join(cut_joints[:2])}")
        if headroom_status == "too_tight":
            issues.append("头顶过窄,镜头微仰/退半步")
        elif headroom_status == "too_loose":
            issues.append("头顶留白过多,镜头压低")
        if clutter.alert:
            issues.append(clutter.message)
        if not pitch_ok:
            issues.append("俯仰偏离显腿长甜区")
        if thirds_status == "offset" and not issues:
            issues.append(thirds_hint)

        advice = "构图全绿！可按快门" if all_green else (" | ".join(issues[:2]) or thirds_hint)
        res = CompositionMetrics(
            has_person=True,
            headroom_ratio=headroom,
            headroom_status=headroom_status,
            cut_joints=cut_joints,
            thirds_offset=thirds_offset,
            thirds_target=thirds_target,
            thirds_status=thirds_status,
            thirds_hint=thirds_hint,
            clutter=clutter,
            horizon_ok=horizon_ok,
            pitch_ok=pitch_ok,
            all_green=all_green,
            advice=advice,
            head_center_px=head_center,
            head_top_y_px=head_top,
            subject_center_px=subject_px,
        )
        self.last_metrics = res
        return res


def build_demo_pose_and_depth(phase: float = 0.0, width: int = 640, height: int = 480) -> Tuple[PoseKeypoints, List[List[float]]]:
    """零道具开机演练用动态姿态与 2D 相对景深矩阵。"""
    sway = math.sin(phase) * 18.0
    cx = width * 0.34 + sway
    # 头顶留白在 11% 左右甜区（~53px），周期性轻微起伏展示状态切换
    head_y = height * (0.21 + 0.04 * math.sin(phase * 0.5))
    flat = [
        cx, head_y,                # 0 nose
        cx - 10, head_y - 8,       # 1 l_eye
        cx + 10, head_y - 8,       # 2 r_eye
        cx - 18, head_y - 4,       # 3 l_ear
        cx + 18, head_y - 4,       # 4 r_ear
        cx - 46, head_y + 54,      # 5 l_shoulder
        cx + 46, head_y + 54,      # 6 r_shoulder
        cx - 60, head_y + 118,     # 7 l_elbow
        cx + 60, head_y + 118,     # 8 r_elbow
        cx - 56, head_y + 178,     # 9 l_wrist
        cx + 56, head_y + 178,     # 10 r_wrist
        cx - 32, head_y + 176,     # 11 l_hip
        cx + 32, head_y + 176,     # 12 r_hip
        cx - 34, head_y + 270,     # 13 l_knee
        cx + 34, head_y + 270,     # 14 r_knee
        -1, -1,                    # 15 l_ankle（七分构图在膝下画外）
        -1, -1,                    # 16 r_ankle
    ]
    pose = parse_yolo11_pose_points(flat, bbox=(int(cx - 68), int(head_y - 48), 136, 360), score=0.92)

    # 32x24 相对深度场：背景 0.2，人物头身前景 0.85
    rows, cols = 24, 32
    depth: List[List[float]] = []
    hx_c = cx / width * (cols - 1)
    hy_r = head_y / height * (rows - 1)
    for r in range(rows):
        row = []
        for c in range(cols):
            dist_head = math.hypot((c - hx_c) * 1.1, (r - hy_r))
            in_body = abs(c - hx_c) <= 3.0 and r >= hy_r
            val = 0.86 if (dist_head <= 2.6 or in_body) else 0.18
            row.append(val)
        depth.append(row)
    return pose, depth
