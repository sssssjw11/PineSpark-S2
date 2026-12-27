"""PineSpark-S2 大胆新物种 Spike 可行性验证包（仅用标准库 + numpy + cv2，零 PIL）。

包含 4 套独立可证伪原型：
- `spike_pulse`: PinePulse 非接触光学脉搏 (EVM + POS/CHROM/Green rPPG) 与亚像素微振测频
- `spike_tangi`: PineTangi 任意物体旋钮连续角追踪 + 掌心触控板
- `spike_stage`: PineStage 640×480 高速 AR 直播合成器 + DWC3 7 IN / 7 OUT 端点账本审计
- `spike_drop`:  PineDrop 零网络彩色 LT 喷泉码光摆渡 + 敏感凭据脱敏审计门控
"""

from __future__ import annotations

from pathlib import Path
from typing import Iterable, Sequence, Tuple

import cv2
import numpy as np

Rgb = Tuple[int, int, int]
Bgr = Tuple[int, int, int]

# 与 PineSpark-S2 深石墨硬件 UI 保持统一的工程图表配色板（RGB）
PALETTE_RGB = {
    "bg": (10, 13, 18),
    "panel": (18, 24, 33),
    "panel_alt": (25, 33, 46),
    "grid": (38, 49, 66),
    "border": (56, 72, 96),
    "text": (238, 244, 252),
    "muted": (140, 158, 184),
    "cyan": (56, 189, 248),
    "teal": (34, 211, 238),
    "mint": (52, 211, 153),
    "green": (34, 197, 94),
    "amber": (245, 158, 11),
    "coral": (239, 68, 68),
    "violet": (167, 139, 250),
    "pink": (244, 114, 182),
}


def rgb_to_bgr(rgb: Rgb) -> Bgr:
    """将 RGB 元组转换为 OpenCV 使用的 BGR 元组。"""
    return (int(rgb[2]), int(rgb[1]), int(rgb[0]))


def save_png_unicode(img_bgr: np.ndarray, out_path: str | Path) -> Path:
    """使用 `cv2.imencode + Path.write_bytes` 保存 PNG，避免 Windows 中文路径写失败。"""
    target = Path(out_path)
    target.parent.mkdir(parents=True, exist_ok=True)
    ok, buf = cv2.imencode(".png", img_bgr)
    if not ok:
        raise RuntimeError(f"PNG 编码失败: {target}")
    target.write_bytes(buf.tobytes())
    return target


def draw_rounded_panel(
    canvas: np.ndarray,
    x: int,
    y: int,
    w: int,
    h: int,
    *,
    radius: int = 12,
    fill_rgb: Rgb = PALETTE_RGB["panel"],
    border_rgb: Rgb = PALETTE_RGB["border"],
    border_thickness: int = 1,
    alpha: float = 1.0,
) -> None:
    """在 BGR 画布上绘制深石墨圆角卡片（支持半透明混合）。"""
    ch, cw = canvas.shape[:2]
    x1, y1 = max(0, int(x)), max(0, int(y))
    x2, y2 = min(cw - 1, int(x + w)), min(ch - 1, int(y + h))
    if x2 <= x1 + 2 or y2 <= y1 + 2:
        return
    r = max(2, min(int(radius), (x2 - x1) // 2, (y2 - y1) // 2))
    fill_bgr = rgb_to_bgr(fill_rgb)

    if alpha >= 0.999:
        cv2.rectangle(canvas, (x1 + r, y1), (x2 - r, y2), fill_bgr, -1, cv2.LINE_AA)
        cv2.rectangle(canvas, (x1, y1 + r), (x2, y2 - r), fill_bgr, -1, cv2.LINE_AA)
        for cx, cy in ((x1 + r, y1 + r), (x2 - r, y1 + r), (x1 + r, y2 - r), (x2 - r, y2 - r)):
            cv2.circle(canvas, (cx, cy), r, fill_bgr, -1, cv2.LINE_AA)
    else:
        roi = canvas[y1 : y2 + 1, x1 : x2 + 1]
        overlay = roi.copy()
        rw, rh = x2 - x1, y2 - y1
        cv2.rectangle(overlay, (r, 0), (rw - r, rh), fill_bgr, -1, cv2.LINE_AA)
        cv2.rectangle(overlay, (0, r), (rw, rh - r), fill_bgr, -1, cv2.LINE_AA)
        for cx, cy in ((r, r), (rw - r, r), (r, rh - r), (rw - r, rh - r)):
            cv2.circle(overlay, (cx, cy), r, fill_bgr, -1, cv2.LINE_AA)
        a = max(0.0, min(1.0, float(alpha)))
        cv2.addWeighted(overlay, a, roi, 1.0 - a, 0.0, dst=roi)

    if border_thickness > 0:
        b_bgr = rgb_to_bgr(border_rgb)
        th = int(border_thickness)
        cv2.line(canvas, (x1 + r, y1), (x2 - r, y1), b_bgr, th, cv2.LINE_AA)
        cv2.line(canvas, (x1 + r, y2), (x2 - r, y2), b_bgr, th, cv2.LINE_AA)
        cv2.line(canvas, (x1, y1 + r), (x1, y2 - r), b_bgr, th, cv2.LINE_AA)
        cv2.line(canvas, (x2, y1 + r), (x2, y2 - r), b_bgr, th, cv2.LINE_AA)
        cv2.ellipse(canvas, (x1 + r, y1 + r), (r, r), 0, 180, 270, b_bgr, th, cv2.LINE_AA)
        cv2.ellipse(canvas, (x2 - r, y1 + r), (r, r), 0, 270, 360, b_bgr, th, cv2.LINE_AA)
        cv2.ellipse(canvas, (x2 - r, y2 - r), (r, r), 0, 0, 90, b_bgr, th, cv2.LINE_AA)
        cv2.ellipse(canvas, (x1 + r, y2 - r), (r, r), 0, 90, 180, b_bgr, th, cv2.LINE_AA)


def draw_badge(
    canvas: np.ndarray,
    x: int,
    y: int,
    text: str,
    *,
    accent_rgb: Rgb = PALETTE_RGB["cyan"],
    bg_rgb: Rgb = PALETTE_RGB["panel_alt"],
    font_scale: float = 0.50,
) -> int:
    """绘制暗色带状态圆点的工程徽章，返回徽章右边界 X 坐标。"""
    font = cv2.FONT_HERSHEY_SIMPLEX
    (tw, th), baseline = cv2.getTextSize(text, font, font_scale, 1)
    pad_x = 12
    dot_space = 14
    w = tw + pad_x * 2 + dot_space
    h = th + baseline + 12
    draw_rounded_panel(canvas, x, y, w, h, radius=h // 2, fill_rgb=bg_rgb, border_rgb=accent_rgb, border_thickness=1)
    cv2.circle(canvas, (x + 12, y + h // 2), 4, rgb_to_bgr(accent_rgb), -1, cv2.LINE_AA)
    cv2.putText(
        canvas,
        text,
        (x + 22, y + (h + th) // 2 - 1),
        font,
        font_scale,
        rgb_to_bgr(PALETTE_RGB["text"]),
        1,
        cv2.LINE_AA,
    )
    return x + w


def draw_chart_axes(
    canvas: np.ndarray,
    rect: Tuple[int, int, int, int],
    *,
    title: str,
    x_label: str = "",
    y_label: str = "",
    x_ticks: Sequence[str] = (),
    y_ticks: Sequence[str] = (),
    accent_rgb: Rgb = PALETTE_RGB["cyan"],
) -> Tuple[int, int, int, int]:
    """在卡片内绘制带网格与坐标刻度的子图区域，返回绘图内框 `(px, py, pw, ph)`。"""
    x, y, w, h = rect
    draw_rounded_panel(canvas, x, y, w, h, radius=10, fill_rgb=PALETTE_RGB["panel"], border_rgb=PALETTE_RGB["border"])
    # 左上小竖标 + 标题（可选右侧单位标签，彻底杜绝压字）
    cv2.rectangle(canvas, (x + 12, y + 11), (x + 16, y + 27), rgb_to_bgr(accent_rgb), -1)
    cv2.putText(
        canvas,
        title,
        (x + 24, y + 25),
        cv2.FONT_HERSHEY_SIMPLEX,
        0.49,
        rgb_to_bgr(PALETTE_RGB["text"]),
        1,
        cv2.LINE_AA,
    )
    if y_label:
        unit_txt = f"Y: {y_label}"
        (uw, _), _ = cv2.getTextSize(unit_txt, cv2.FONT_HERSHEY_SIMPLEX, 0.37, 1)
        cv2.putText(
            canvas,
            unit_txt,
            (x + w - uw - 14, y + 24),
            cv2.FONT_HERSHEY_SIMPLEX,
            0.37,
            rgb_to_bgr(PALETTE_RGB["muted"]),
            1,
            cv2.LINE_AA,
        )

    px = x + 56
    py = y + 42
    pw = max(40, w - 74)
    ph = max(40, h - 80)

    # 背景网格
    grid_bgr = rgb_to_bgr(PALETTE_RGB["grid"])
    n_h = max(2, len(y_ticks) - 1) if y_ticks else 4
    n_v = max(2, len(x_ticks) - 1) if x_ticks else 5
    for i in range(n_h + 1):
        gy = int(round(py + ph * (1.0 - i / n_h)))
        cv2.line(canvas, (px, gy), (px + pw, gy), grid_bgr, 1, cv2.LINE_AA)
        if y_ticks and i < len(y_ticks):
            lbl = y_ticks[i]
            (tw, th), _ = cv2.getTextSize(lbl, cv2.FONT_HERSHEY_SIMPLEX, 0.38, 1)
            cv2.putText(
                canvas,
                lbl,
                (max(x + 4, px - tw - 6), gy + th // 2),
                cv2.FONT_HERSHEY_SIMPLEX,
                0.38,
                rgb_to_bgr(PALETTE_RGB["muted"]),
                1,
                cv2.LINE_AA,
            )

    for j in range(n_v + 1):
        gx = int(round(px + pw * (j / n_v)))
        cv2.line(canvas, (gx, py), (gx, py + ph), grid_bgr, 1, cv2.LINE_AA)
        if x_ticks and j < len(x_ticks):
            lbl = x_ticks[j]
            (tw, _), _ = cv2.getTextSize(lbl, cv2.FONT_HERSHEY_SIMPLEX, 0.38, 1)
            tx = max(px - 8, min(px + pw - tw + 8, gx - tw // 2))
            cv2.putText(
                canvas,
                lbl,
                (tx, py + ph + 15),
                cv2.FONT_HERSHEY_SIMPLEX,
                0.38,
                rgb_to_bgr(PALETTE_RGB["muted"]),
                1,
                cv2.LINE_AA,
            )

    # 坐标外框
    cv2.rectangle(canvas, (px, py), (px + pw, py + ph), rgb_to_bgr(PALETTE_RGB["border"]), 1)

    if x_label:
        (tw, _), _ = cv2.getTextSize(x_label, cv2.FONT_HERSHEY_SIMPLEX, 0.40, 1)
        cv2.putText(
            canvas,
            x_label,
            (px + (pw - tw) // 2, y + h - 8),
            cv2.FONT_HERSHEY_SIMPLEX,
            0.40,
            rgb_to_bgr(PALETTE_RGB["muted"]),
            1,
            cv2.LINE_AA,
        )
    return (px, py, pw, ph)


def plot_polyline(
    canvas: np.ndarray,
    plot_rect: Tuple[int, int, int, int],
    xs: Sequence[float] | np.ndarray,
    ys: Sequence[float] | np.ndarray,
    *,
    x_lim: Tuple[float, float],
    y_lim: Tuple[float, float],
    color_rgb: Rgb,
    thickness: int = 2,
    fill_alpha: float = 0.0,
) -> None:
    """在指定子图内框绘制抗锯齿折线（可选底部半透明填充）。"""
    px, py, pw, ph = plot_rect
    x_arr = np.asarray(xs, dtype=np.float64)
    y_arr = np.asarray(ys, dtype=np.float64)
    if x_arr.size < 2 or y_arr.size != x_arr.size:
        return
    xmin, xmax = float(x_lim[0]), float(x_lim[1])
    ymin, ymax = float(y_lim[0]), float(y_lim[1])
    dx = max(1e-9, xmax - xmin)
    dy = max(1e-9, ymax - ymin)

    u = np.clip((x_arr - xmin) / dx, 0.0, 1.0)
    v = np.clip((y_arr - ymin) / dy, 0.0, 1.0)
    pts_x = np.round(px + u * pw).astype(np.int32)
    pts_y = np.round(py + (1.0 - v) * ph).astype(np.int32)
    pts = np.stack([pts_x, pts_y], axis=1)

    bgr = rgb_to_bgr(color_rgb)
    if fill_alpha > 0.01:
        poly = np.vstack([[[pts_x[0], py + ph]], pts, [[pts_x[-1], py + ph]]])
        overlay = canvas.copy()
        cv2.fillPoly(overlay, [poly], bgr, cv2.LINE_AA)
        a = max(0.0, min(0.85, float(fill_alpha)))
        cv2.addWeighted(overlay, a, canvas, 1.0 - a, 0.0, dst=canvas)

    cv2.polylines(canvas, [pts], False, bgr, thickness, cv2.LINE_AA)


def draw_legend(
    canvas: np.ndarray,
    x: int,
    y: int,
    items: Iterable[Tuple[str, Rgb]],
    *,
    horizontal: bool = True,
) -> None:
    """绘制简洁紧凑的图例。"""
    cx, cy = int(x), int(y)
    font = cv2.FONT_HERSHEY_SIMPLEX
    for label, rgb in items:
        cv2.line(canvas, (cx, cy - 4), (cx + 14, cy - 4), rgb_to_bgr(rgb), 2, cv2.LINE_AA)
        cv2.putText(canvas, label, (cx + 18, cy), font, 0.39, rgb_to_bgr(PALETTE_RGB["text"]), 1, cv2.LINE_AA)
        (tw, _), _ = cv2.getTextSize(label, font, 0.39, 1)
        if horizontal:
            cx += tw + 30
        else:
            cy += 16
