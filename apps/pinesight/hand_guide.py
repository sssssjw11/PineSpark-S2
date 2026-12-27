"""PineSight Pro 端侧 3D「手-物对齐」精细抓握引导模块。

核心工程红线：
- 目标深度 `d_obj` 与手心深度 `d_hand` 必须严格采样自 **同一张 `YOLO26Depth` 深度张量**；
- 手部仅读取关键点的 2D 像素坐标 `(x, y)` 计算手心位置，**绝不读取或混用任何手部关键点深度轴**！
- 利用针孔相机 FOV 模型将像素偏差换算为厘米级 `(dx_cm, dy_cm, dz_cm)` 向量，输出箭头与中文语音引导。
"""

from __future__ import annotations

import math
from dataclasses import dataclass
from typing import Any, List, Optional, Sequence, Tuple

try:
    from pinecore.hardware import sample_depth_median
except ImportError:  # pragma: no cover
    raise RuntimeError("PineSight 依赖 pinecore 底座，请确认部署包内包含 pinecore/")


# 手掌核心 2D 关键点索引（腕部 0、食指根 5、中指根 9、小指根 17）
PALM_POINT_INDICES = (0, 5, 9, 17)


@dataclass(frozen=True)
class TargetBox:
    """锁定待抓握目标的 2D 像素包围框。"""

    label: str
    x: int
    y: int
    w: int
    h: int
    image_width: int = 640
    image_height: int = 480

    @property
    def center_x(self) -> int:
        return max(0, min(self.image_width - 1, int(round(self.x + self.w * 0.5))))

    @property
    def center_y(self) -> int:
        return max(0, min(self.image_height - 1, int(round(self.y + self.h * 0.5))))


@dataclass(frozen=True)
class HandGuideResult:
    """同一深度张量下的 3D 手-物相对引导结果。"""

    ok: bool
    aligned: bool
    dx_cm: float
    dy_cm: float
    dz_cm: float
    d_obj_m: float
    d_hand_m: float
    hand_px: Tuple[int, int]
    obj_px: Tuple[int, int]
    speech_text: str
    depth_tensor_id: int
    error: str = ""


def _extract_xy_2d(point: Any) -> Tuple[float, float]:
    """严格仅提取 2D 像素坐标 `(x, y)`，忽略任何其他维度。"""
    if isinstance(point, (tuple, list)):
        return (float(point[0]), float(point[1]))
    if isinstance(point, dict):
        return (float(point["x"]), float(point["y"]))
    return (float(point.x), float(point.y))


def extract_hand_2d_points(points: Sequence[Any]) -> List[Tuple[float, float]]:
    """从 MaixPy `nn.HandLandmarks` 一维 `obj.points` 或通用 2D 点序列仅提取 `(x, y)`。

    官方 MaixPy `obj.points` 为扁平数值序列：
    - 索引 `0..7`：手部外接框 4 个角点 `(x, y)`；
    - 索引 `8..70`：21 个关键点，按 `x0, y0, rel_depth0, x1, y1, rel_depth1, ...` 排列。
    本函数严格跳过第 3 分量（手部相对深度），绝不读取或返回任何深度轴数值。
    """
    if not points:
        return []
    first = points[0]
    if isinstance(first, (int, float)) and not isinstance(first, bool):
        # MaixPy 扁平列表：至少含 8 个角点 + 1 组三元组
        n = len(points)
        if n >= 8 + 3:
            pts: List[Tuple[float, float]] = []
            max_kp = min(21, (n - 8) // 3)
            for i in range(max_kp):
                base = 8 + i * 3
                pts.append((float(points[base]), float(points[base + 1])))
            return pts
        return []
    return [_extract_xy_2d(pt) for pt in points]


def compute_hand_palm_2d(
    landmarks: Sequence[Any],
    *,
    image_width: int = 640,
    image_height: int = 480,
    normalized: Optional[bool] = None,
) -> Optional[Tuple[int, int]]:
    """从 `HandLandmarks` 仅取 2D 像素质心计算手心位置 `(px, py)`。

    - 若传入 `normalized=False`（如 MaixPy 像素坐标），绝不把左上角 `(1, 1)` 误放大；
    - 若 `normalized=None`，自动兼容 `[0, 1]` 归一化坐标与像素坐标；
    - 绝不访问任何手部相对深度字段。
    """
    if not landmarks:
        return None
    pts_2d = extract_hand_2d_points(landmarks)
    if not pts_2d:
        return None
    chosen = [pts_2d[i] for i in PALM_POINT_INDICES if i < len(pts_2d)]
    if not chosen:
        chosen = list(pts_2d[:4])

    xs: List[float] = []
    ys: List[float] = []
    for px, py in chosen:
        if not (math.isfinite(px) and math.isfinite(py)):
            continue
        xs.append(px)
        ys.append(py)
    if not xs or not ys:
        return None

    if normalized is None:
        is_normalized = max(max(abs(v) for v in xs), max(abs(v) for v in ys)) <= 1.05
    else:
        is_normalized = bool(normalized)
    cx = sum(xs) / len(xs) * (image_width if is_normalized else 1.0)
    cy = sum(ys) / len(ys) * (image_height if is_normalized else 1.0)
    return (
        max(0, min(image_width - 1, int(round(cx)))),
        max(0, min(image_height - 1, int(round(cy)))),
    )


def format_guide_speech(
    dx_cm: float,
    dy_cm: float,
    dz_cm: float,
    *,
    tolerance_cm: float = 4.5,
    label: str = "目标",
) -> Tuple[str, bool]:
    """将 `(dx_cm, dy_cm, dz_cm)` 翻译为简洁中文抓握语音引导。

    坐标系约定（面向屏幕/相机前视）：
    - `dx_cm > 0`：目标在手右侧 -> 「向右」
    - `dy_cm > 0`：目标在手下方 -> 「向下」
    - `dz_cm > 0`：目标比手更远 -> 「往前伸」
    """
    tol = max(1.0, float(tolerance_cm))
    parts: List[str] = []
    if abs(dx_cm) > tol:
        parts.append(f"{'向右' if dx_cm > 0 else '向左'}{abs(round(dx_cm))}厘米")
    if abs(dy_cm) > tol:
        parts.append(f"{'向下' if dy_cm > 0 else '向上'}{abs(round(dy_cm))}厘米")
    if abs(dz_cm) > tol:
        parts.append(f"{'往前伸' if dz_cm > 0 else '往回缩'}{abs(round(dz_cm))}厘米")
    if not parts:
        return (f"已对齐{label}，可以抓握", True)
    return ("，".join(parts), False)


def compute_hand_object_alignment(
    depth_model: Any,
    depth_tensor: Any,
    target: TargetBox,
    hand_landmarks_2d: Sequence[Any],
    *,
    h_fov_deg: float = 68.0,
    v_fov_deg: float = 54.0,
    tolerance_cm: float = 4.5,
    sample_radius_px: int = 8,
    fit: Any = None,
    normalized: Optional[bool] = None,
) -> HandGuideResult:
    """使用同一 `YOLO26Depth` 张量计算手-物 3D 厘米级偏差与抓握引导。"""
    obj_px = (target.center_x, target.center_y)
    tensor_id = id(depth_tensor)

    palm = compute_hand_palm_2d(
        hand_landmarks_2d,
        image_width=target.image_width,
        image_height=target.image_height,
        normalized=normalized,
    )
    if palm is None:
        return HandGuideResult(
            ok=False,
            aligned=False,
            dx_cm=0.0,
            dy_cm=0.0,
            dz_cm=0.0,
            d_obj_m=float("nan"),
            d_hand_m=float("nan"),
            hand_px=(-1, -1),
            obj_px=obj_px,
            speech_text="请把手伸入画面",
            depth_tensor_id=tensor_id,
            error="no_hand_landmarks",
        )

    # 目标深度与手心深度均来自同一个 depth_tensor 与同一 depth_model
    d_obj = sample_depth_median(
        depth_model,
        depth_tensor,
        obj_px[0],
        obj_px[1],
        target.image_width,
        target.image_height,
        radius_px=sample_radius_px,
        grid=3,
        fit=fit,
    )
    d_hand = sample_depth_median(
        depth_model,
        depth_tensor,
        palm[0],
        palm[1],
        target.image_width,
        target.image_height,
        radius_px=sample_radius_px,
        grid=3,
        fit=fit,
    )
    if not (math.isfinite(d_obj) and d_obj > 0.0 and math.isfinite(d_hand) and d_hand > 0.0):
        return HandGuideResult(
            ok=False,
            aligned=False,
            dx_cm=0.0,
            dy_cm=0.0,
            dz_cm=0.0,
            d_obj_m=d_obj,
            d_hand_m=d_hand,
            hand_px=palm,
            obj_px=obj_px,
            speech_text="深度无效，请调整角度",
            depth_tensor_id=tensor_id,
            error="invalid_depth",
        )

    # 针孔模型把 2D 像素差投影为物理厘米偏差（参考距离取两者均值）
    d_ref_m = 0.5 * (d_obj + d_hand)
    span_x_m = 2.0 * d_ref_m * math.tan(math.radians(h_fov_deg) * 0.5)
    span_y_m = 2.0 * d_ref_m * math.tan(math.radians(v_fov_deg) * 0.5)
    dx_cm = ((obj_px[0] - palm[0]) / max(1, target.image_width)) * span_x_m * 100.0
    dy_cm = ((obj_px[1] - palm[1]) / max(1, target.image_height)) * span_y_m * 100.0
    dz_cm = (d_obj - d_hand) * 100.0

    speech, aligned = format_guide_speech(dx_cm, dy_cm, dz_cm, tolerance_cm=tolerance_cm, label=target.label)
    return HandGuideResult(
        ok=True,
        aligned=aligned,
        dx_cm=round(dx_cm, 2),
        dy_cm=round(dy_cm, 2),
        dz_cm=round(dz_cm, 2),
        d_obj_m=round(d_obj, 3),
        d_hand_m=round(d_hand, 3),
        hand_px=palm,
        obj_px=obj_px,
        speech_text=speech,
        depth_tensor_id=tensor_id,
    )
