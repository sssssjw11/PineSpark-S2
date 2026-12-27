"""PineSketch 白纸四角检测、单应性透视矫正与增量墨迹稳定防抖追踪器。

特性：
1. 自动锁纸：优先用 OpenCV 自适应阈值 / Canny 双路检测白纸凸四边形；
2. 手动兜底：支持 `set_manual_quad(pts)` 直接锁定四角；
3. 零道具开箱模式：`load_demo_canvas()` 直接读取内置 `assets/demo_canvas.png`；
4. 增量墨迹差分掩码：检测纸上新笔画出现后，持续稳定 `settle_ms=600ms` 才触发重编译，
   防止笔还在移动或手遮挡瞬间反复调用 VLM。
"""

from __future__ import annotations

import math
from dataclasses import dataclass
from pathlib import Path
from typing import Any, List, Optional, Sequence, Tuple

import numpy as np

try:
    import cv2  # type: ignore

    HAS_CV2 = True
except Exception:  # pragma: no cover
    cv2 = None  # type: ignore
    HAS_CV2 = False

DEFAULT_CANVAS_W = 640
DEFAULT_CANVAS_H = 480
DEFAULT_DEMO_PATH = Path(__file__).resolve().parent / "assets" / "demo_canvas.png"


def order_quad_points(pts: Sequence[Sequence[float]]) -> np.ndarray:
    """将 4 个角点规范排序为 `[左上(tl), 右上(tr), 右下(br), 左下(bl)]`。"""
    arr = np.asarray(pts, dtype=np.float64).reshape(4, 2)
    s = arr.sum(axis=1)
    d = np.diff(arr, axis=1).reshape(4)
    tl = arr[int(np.argmin(s))]
    br = arr[int(np.argmax(s))]
    tr = arr[int(np.argmin(d))]
    bl = arr[int(np.argmax(d))]
    return np.stack([tl, tr, br, bl], axis=0)


def compute_homography(src_pts: Sequence[Sequence[float]], dst_pts: Sequence[Sequence[float]]) -> np.ndarray:
    """求解 3×3 单应性矩阵 `H`，满足 `dst ~ H @ [src_x, src_y, 1]^T`。

    纯 NumPy 8 元 DLT 求解（与 `cv2.getPerspectiveTransform` 等价，且无 cv2 也可单测）。
    """
    src = np.asarray(src_pts, dtype=np.float64).reshape(4, 2)
    dst = np.asarray(dst_pts, dtype=np.float64).reshape(4, 2)
    a_rows = []
    b_vals = []
    for (x, y), (u, v) in zip(src, dst):
        a_rows.append([x, y, 1.0, 0.0, 0.0, 0.0, -u * x, -u * y])
        b_vals.append(u)
        a_rows.append([0.0, 0.0, 0.0, x, y, 1.0, -v * x, -v * y])
        b_vals.append(v)
    a_mat = np.asarray(a_rows, dtype=np.float64)
    b_vec = np.asarray(b_vals, dtype=np.float64)
    try:
        sol = np.linalg.solve(a_mat, b_vec)
    except np.linalg.LinAlgError as exc:
        raise ValueError("四边形角点退化/共线，无法求解单应性矩阵") from exc
    h = np.array(
        [
            [sol[0], sol[1], sol[2]],
            [sol[3], sol[4], sol[5]],
            [sol[6], sol[7], 1.0],
        ],
        dtype=np.float64,
    )
    if not np.all(np.isfinite(h)) or abs(float(np.linalg.det(h))) < 1e-10:
        raise ValueError("单应性矩阵退化不可逆")
    return h


def invert_homography(h: np.ndarray) -> np.ndarray:
    try:
        inv = np.linalg.inv(np.asarray(h, dtype=np.float64).reshape(3, 3))
    except np.linalg.LinAlgError as exc:
        raise ValueError("单应性矩阵不可逆") from exc
    scale = inv[2, 2]
    if abs(scale) > 1e-12:
        inv = inv / scale
    return inv


def map_point(h: np.ndarray, x: float, y: float) -> Optional[Tuple[float, float]]:
    """使用 3×3 单应性矩阵变换单个 2D 点（防退化齐次分母除零）。"""
    vec = np.asarray(h, dtype=np.float64).reshape(3, 3) @ np.array([float(x), float(y), 1.0], dtype=np.float64)
    denom = float(vec[2])
    if not math.isfinite(denom) or abs(denom) < 1e-8:
        return None
    u, v = float(vec[0] / denom), float(vec[1] / denom)
    if not (math.isfinite(u) and math.isfinite(v)):
        return None
    return (u, v)


def _to_gray(img: np.ndarray) -> np.ndarray:
    arr = np.asarray(img)
    if arr.ndim == 2:
        return arr.astype(np.uint8)
    if arr.ndim == 3 and arr.shape[2] >= 3:
        if HAS_CV2:
            return cv2.cvtColor(arr, cv2.COLOR_BGR2GRAY)
        return np.clip(0.114 * arr[:, :, 0] + 0.587 * arr[:, :, 1] + 0.299 * arr[:, :, 2], 0, 255).astype(np.uint8)
    raise ValueError(f"不支持的图像维度: {arr.shape}")


def _quad_area(quad: np.ndarray) -> float:
    x = quad[:, 0]
    y = quad[:, 1]
    return 0.5 * abs(float(np.dot(x, np.roll(y, -1)) - np.dot(y, np.roll(x, -1))))


def _is_reasonable_quad(quad: np.ndarray, img_w: int, img_h: int, min_area_ratio: float, max_area_ratio: float) -> bool:
    area = _quad_area(quad)
    img_area = max(1.0, float(img_w * img_h))
    ratio = area / img_area
    if ratio < min_area_ratio or ratio > max_area_ratio:
        return False
    w_top = float(np.linalg.norm(quad[1] - quad[0]))
    w_bot = float(np.linalg.norm(quad[2] - quad[3]))
    h_left = float(np.linalg.norm(quad[3] - quad[0]))
    h_right = float(np.linalg.norm(quad[2] - quad[1]))
    avg_w = 0.5 * (w_top + w_bot)
    avg_h = 0.5 * (h_left + h_right)
    if min(avg_w, avg_h) < 32.0:
        return False
    aspect = max(avg_w, avg_h) / max(1.0, min(avg_w, avg_h))
    return aspect <= 2.6


def detect_paper_quad(
    img: np.ndarray,
    *,
    min_area_ratio: float = 0.14,
    max_area_ratio: float = 0.96,
    detect_width: int = 320,
    detect_height: int = 240,
) -> Optional[np.ndarray]:
    """检测画面内面积最大且最接近白纸的凸四边形角点 `[tl, tr, br, bl]`。

    内部自动降采样至 `320×240` 加速板端轮廓提取，并将角点等比映射回原图坐标系。
    """
    if not HAS_CV2:
        return None
    gray_full = _to_gray(img)
    orig_h, orig_w = gray_full.shape[:2]
    dw = max(64, int(detect_width))
    dh = max(48, int(detect_height))
    if orig_w > dw or orig_h > dh:
        scale_x = orig_w / float(dw)
        scale_y = orig_h / float(dh)
        gray = cv2.resize(gray_full, (dw, dh), interpolation=cv2.INTER_AREA)
    else:
        scale_x = 1.0
        scale_y = 1.0
        gray = gray_full

    h, w = gray.shape[:2]
    blur = cv2.GaussianBlur(gray, (5, 5), 0)

    # 双路候选掩码：Otsu 亮白纸分割（抗桌面纹理）+ Canny 边缘闭合（抗局部过曝）
    candidates: List[np.ndarray] = []
    _t, otsu = cv2.threshold(blur, 0, 255, cv2.THRESH_BINARY + cv2.THRESH_OTSU)
    edges = cv2.Canny(blur, 45, 135)
    edges = cv2.dilate(edges, np.ones((3, 3), dtype=np.uint8), iterations=1)
    min_peri = max(60.0, 100.0 / max(1.0, max(scale_x, scale_y)))

    for mask in (otsu, edges):
        contours, _ = cv2.findContours(mask, cv2.RETR_EXTERNAL, cv2.CHAIN_APPROX_SIMPLE)
        contours = sorted(contours, key=cv2.contourArea, reverse=True)[:8]
        for cnt in contours:
            peri = cv2.arcLength(cnt, True)
            if peri < min_peri:
                continue
            approx = cv2.approxPolyDP(cnt, 0.03 * peri, True)
            if len(approx) == 4 and cv2.isContourConvex(approx):
                quad = order_quad_points(approx.reshape(4, 2))
                if _is_reasonable_quad(quad, w, h, min_area_ratio, max_area_ratio):
                    candidates.append(quad)

    if not candidates:
        return None
    # 优先选择区域内部平均亮度高且面积大的候选（确保锁的是白纸而非深色框）
    best_quad: Optional[np.ndarray] = None
    best_score = -1.0
    for q in candidates:
        poly_mask = np.zeros((h, w), dtype=np.uint8)
        cv2.fillConvexPoly(poly_mask, q.astype(np.int32), 255)
        mean_luma = float(cv2.mean(gray, mask=poly_mask)[0])
        score = _quad_area(q) * (0.4 + mean_luma / 255.0)
        if score > best_score:
            best_score = score
            best_quad = q
    if best_quad is None:
        return None
    # 等比映射回原图坐标（640×480）
    mapped = best_quad.copy()
    mapped[:, 0] = np.clip(mapped[:, 0] * scale_x, 0.0, float(orig_w - 1))
    mapped[:, 1] = np.clip(mapped[:, 1] * scale_y, 0.0, float(orig_h - 1))
    return order_quad_points(mapped)


def warp_paper(img: np.ndarray, h_mat: np.ndarray, canvas_w: int, canvas_h: int) -> np.ndarray:
    """利用单应性矩阵将白纸透视矫正为标准正视画布。"""
    if HAS_CV2:
        return cv2.warpPerspective(img, np.asarray(h_mat, dtype=np.float64), (int(canvas_w), int(canvas_h)))
    # 无 cv2 环境兜底最近邻缩放（仅用于纯单测）
    arr = np.asarray(img)
    ys = np.linspace(0, arr.shape[0] - 1, int(canvas_h)).astype(int)
    xs = np.linspace(0, arr.shape[1] - 1, int(canvas_w)).astype(int)
    return arr[np.ix_(ys, xs)]


def compute_ink_mask(warped_img: np.ndarray, *, dark_threshold: Optional[int] = None) -> np.ndarray:
    """将矫正画布提取为黑色墨迹二值掩码（255=墨迹，0=白纸背景）。"""
    gray = _to_gray(warped_img)
    if dark_threshold is not None:
        return np.where(gray < int(dark_threshold), 255, 0).astype(np.uint8)
    if HAS_CV2:
        blur = cv2.GaussianBlur(gray, (5, 5), 0)
        # 自适应局部阈值可同时抵御阴影渐变与纸张偏黄
        mask = cv2.adaptiveThreshold(
            blur,
            255,
            cv2.ADAPTIVE_THRESH_GAUSSIAN_C,
            cv2.THRESH_BINARY_INV,
            25,
            18,
        )
        # 剔除纸边 6px 裁切黑线
        h, w = mask.shape[:2]
        mask[:6, :] = 0
        mask[max(0, h - 6) :, :] = 0
        mask[:, :6] = 0
        mask[:, max(0, w - 6) :] = 0
        return mask
    # 纯 NumPy 兜底全局自适应门限
    thr = max(40.0, min(195.0, float(np.median(gray)) * 0.72))
    mask = np.where(gray < thr, 255, 0).astype(np.uint8)
    mask[:4, :] = 0
    mask[-4:, :] = 0
    mask[:, :4] = 0
    mask[:, -4:] = 0
    return mask


@dataclass(frozen=True)
class PaperTransform:
    """当前白纸锁纸几何快照（支持 frame <-> canvas 双向坐标映射）。"""

    quad: np.ndarray
    h_frame_to_canvas: np.ndarray
    h_canvas_to_frame: np.ndarray
    canvas_w: int
    canvas_h: int
    is_demo: bool = False
    is_manual: bool = False

    def frame_to_canvas(self, x: float, y: float) -> Optional[Tuple[float, float]]:
        return map_point(self.h_frame_to_canvas, x, y)

    def canvas_to_frame(self, u: float, v: float) -> Optional[Tuple[float, float]]:
        return map_point(self.h_canvas_to_frame, u, v)


@dataclass(frozen=True)
class InkChangeEvent:
    """增量墨迹变化与 600ms 稳定防抖状态。"""

    diff_ratio_vs_base: float
    motion_ratio_vs_prev: float
    pending_recompile: bool
    should_recompile: bool
    stable_elapsed_ms: float


class IncrementalInkTracker:
    """增量墨迹差分掩码与稳定防抖器（新笔画稳定 600ms 后触发重编译）。"""

    def __init__(
        self,
        *,
        min_change_ratio: float = 0.004,
        stability_ratio: float = 0.002,
        settle_ms: float = 600.0,
    ) -> None:
        self.min_change_ratio = max(0.0005, float(min_change_ratio))
        self.stability_ratio = max(0.0002, float(stability_ratio))
        self.settle_ms = max(50.0, float(settle_ms))
        self._baseline_mask: Optional[np.ndarray] = None
        self._stable_anchor_mask: Optional[np.ndarray] = None
        self._pending = False
        self._stable_since_ts: Optional[float] = None
        self.recompile_count = 0

    def reset(self, baseline_mask: Optional[np.ndarray] = None) -> None:
        self._baseline_mask = None if baseline_mask is None else baseline_mask.copy()
        self._stable_anchor_mask = None if baseline_mask is None else baseline_mask.copy()
        self._pending = False
        self._stable_since_ts = None

    def update(self, ink_mask: np.ndarray, timestamp: float) -> InkChangeEvent:
        cur = (np.asarray(ink_mask) > 127).astype(np.uint8)
        ts = float(timestamp)
        if self._baseline_mask is None or self._baseline_mask.shape != cur.shape:
            self._baseline_mask = cur.copy()
            self._stable_anchor_mask = cur.copy()
            self._pending = False
            self._stable_since_ts = None
            return InkChangeEvent(0.0, 0.0, False, False, 0.0)

        if self._stable_anchor_mask is None or self._stable_anchor_mask.shape != cur.shape:
            self._stable_anchor_mask = cur.copy()

        total = max(1, int(cur.size))
        diff_base = float(np.count_nonzero(cur != self._baseline_mask)) / total
        # 与稳定锚点对比（而非仅上一帧），彻底堵死低速持续画线时每帧微小变化绕过 600ms 防抖
        diff_anchor = float(np.count_nonzero(cur != self._stable_anchor_mask)) / total

        # 只有相对基线墨迹变化超过阈值才进入“待稳定重编译”状态
        if diff_base < self.min_change_ratio:
            self._stable_anchor_mask = cur.copy()
            self._pending = False
            self._stable_since_ts = None
            return InkChangeEvent(diff_base, diff_anchor, False, False, 0.0)

        self._pending = True
        if self._stable_since_ts is None or diff_anchor > self.stability_ratio:
            # 新笔画刚出现或相对锚点仍在生长 -> 更新锚点并重置稳定计时
            self._stable_anchor_mask = cur.copy()
            self._stable_since_ts = ts
            return InkChangeEvent(diff_base, diff_anchor, True, False, 0.0)

        elapsed_ms = max(0.0, (ts - self._stable_since_ts) * 1000.0)
        if elapsed_ms >= self.settle_ms:
            # 触发重编译并锁定新基线与锚点
            self._baseline_mask = cur.copy()
            self._stable_anchor_mask = cur.copy()
            self._pending = False
            self._stable_since_ts = None
            self.recompile_count += 1
            return InkChangeEvent(diff_base, diff_anchor, False, True, elapsed_ms)

        return InkChangeEvent(diff_base, diff_anchor, True, False, elapsed_ms)


def load_demo_canvas(path: Optional[str | Path] = None) -> Optional[np.ndarray]:
    """加载内置零道具标准测试画板 `assets/demo_canvas.png`（兼容中文路径）。"""
    target = Path(path) if path else DEFAULT_DEMO_PATH
    if not target.is_file():
        return None
    if HAS_CV2:
        # 用 read_bytes + imdecode 规避 Windows OpenCV cv2.imread 中文路径失败
        raw = target.read_bytes()
        buf = np.frombuffer(raw, dtype=np.uint8)
        img = cv2.imdecode(buf, cv2.IMREAD_COLOR)
        return img
    return None


class PaperTracker:
    """整合自动锁纸、手动框选兜底、零道具 Demo 画板与墨迹稳定追踪。"""

    def __init__(
        self,
        *,
        canvas_w: int = DEFAULT_CANVAS_W,
        canvas_h: int = DEFAULT_CANVAS_H,
        settle_ms: float = 600.0,
    ) -> None:
        self.canvas_w = int(canvas_w)
        self.canvas_h = int(canvas_h)
        self.ink_tracker = IncrementalInkTracker(settle_ms=settle_ms)
        self._manual_quad: Optional[np.ndarray] = None
        self.last_transform: Optional[PaperTransform] = None

    def set_manual_quad(self, pts: Sequence[Sequence[float]]) -> np.ndarray:
        quad = order_quad_points(pts)
        if not np.all(np.isfinite(quad)) or _quad_area(quad) < 100.0:
            raise ValueError("手动框选四边形面积过小或角点退化")
        dst = np.array(
            [
                [0.0, 0.0],
                [float(self.canvas_w - 1), 0.0],
                [float(self.canvas_w - 1), float(self.canvas_h - 1)],
                [0.0, float(self.canvas_h - 1)],
            ],
            dtype=np.float64,
        )
        # 提前校验非共线可逆性，防止后续主循环崩溃
        compute_homography(quad, dst)
        self._manual_quad = quad
        return quad

    def clear_manual_quad(self) -> None:
        self._manual_quad = None

    def _build_transform(self, quad: np.ndarray, *, is_demo: bool, is_manual: bool) -> PaperTransform:
        dst = np.array(
            [
                [0.0, 0.0],
                [float(self.canvas_w - 1), 0.0],
                [float(self.canvas_w - 1), float(self.canvas_h - 1)],
                [0.0, float(self.canvas_h - 1)],
            ],
            dtype=np.float64,
        )
        h = compute_homography(quad, dst)
        h_inv = invert_homography(h)
        tf = PaperTransform(
            quad=quad,
            h_frame_to_canvas=h,
            h_canvas_to_frame=h_inv,
            canvas_w=self.canvas_w,
            canvas_h=self.canvas_h,
            is_demo=is_demo,
            is_manual=is_manual,
        )
        self.last_transform = tf
        return tf

    def process_frame(
        self,
        frame_bgr: np.ndarray,
        timestamp: float,
        *,
        is_demo: bool = False,
        fallback_full_frame: bool = False,
    ) -> Tuple[Optional[PaperTransform], Optional[np.ndarray], Optional[np.ndarray], Optional[InkChangeEvent]]:
        """处理一帧图像，返回 `(transform, warped_bgr, ink_mask, ink_event)`。"""
        h, w = frame_bgr.shape[:2]
        is_manual = False
        if self._manual_quad is not None:
            quad = self._manual_quad
            is_manual = True
        else:
            quad = detect_paper_quad(frame_bgr)
            if quad is None:
                if not fallback_full_frame:
                    return None, None, None, None
                quad = np.array([[0, 0], [w - 1, 0], [w - 1, h - 1], [0, h - 1]], dtype=np.float64)

        try:
            tf = self._build_transform(quad, is_demo=is_demo, is_manual=is_manual)
        except ValueError:
            return None, None, None, None
        warped = warp_paper(frame_bgr, tf.h_frame_to_canvas, self.canvas_w, self.canvas_h)
        ink_mask = compute_ink_mask(warped)
        ink_event = self.ink_tracker.update(ink_mask, timestamp)
        return tf, warped, ink_mask, ink_event
