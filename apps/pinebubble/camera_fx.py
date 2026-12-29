"""PineBubble 实时相机特效引擎（纯 cv2 + numpy，零 Pillow，面向松果 CAM 640×480 高速渲染）。

包含松果 CAM 相对纯外屏 OPPO Bubble 的独有降维打击能力：
1. `fx_thermal`    — 铁红伪彩热成像 + 热点/冷点坐标定位
2. `fx_matrix`     — 黑客帝国绿磷矩阵字符块 + 下落雨帘高光
3. `fx_cyber_edge` — 赛博霓虹边缘描边叠加暗青底图
4. `fx_pixel_gb`   — 经典 GameBoy 4 阶复古绿像素画
5. `fx_fisheye`    — 预计算映射缓存的趣味大头鱼眼广角（致敬 Bubble 鱼眼合拍）
"""

from __future__ import annotations

import math
from typing import Dict, Tuple

import cv2
import numpy as np

# 鱼眼 remap 映射表缓存，避免每帧重复计算三角网格
_FISHEYE_CACHE: Dict[Tuple[int, int, float], Tuple[np.ndarray, np.ndarray]] = {}
# 黑客矩阵 8×8 字符字模缓存（仅初始化一次，全向量化查表渲染，极快）
_MATRIX_GLYPHS: np.ndarray | None = None


def _ensure_rgb(img_rgb: np.ndarray) -> np.ndarray:
    if img_rgb.ndim != 3 or img_rgb.shape[2] != 3:
        raise ValueError(f"期望 HxWx3 RGB 图像，实际形状: {img_rgb.shape}")
    if img_rgb.dtype != np.uint8:
        return np.clip(img_rgb, 0, 255).astype(np.uint8)
    return img_rgb


def fx_thermal(img_rgb: np.ndarray) -> Tuple[np.ndarray, Dict[str, Tuple[int, int] | float]]:
    """铁红伪彩热成像滤镜：降采样 160×120 查表提速并平滑放大，返回 `(rgb_out, telemetry_dict)`。"""
    src = _ensure_rgb(img_rgb)
    h, w = src.shape[:2]
    tw, th = min(w, 160), min(h, 120)
    tiny = cv2.resize(src, (tw, th), interpolation=cv2.INTER_AREA) if (w > tw or h > th) else src
    gray = cv2.cvtColor(tiny, cv2.COLOR_RGB2GRAY)
    blur = cv2.GaussianBlur(gray, (5, 5), 0)
    norm = cv2.normalize(blur, None, 0, 255, cv2.NORM_MINMAX)
    colored_bgr = cv2.applyColorMap(norm, cv2.COLORMAP_INFERNO)
    out_small = cv2.cvtColor(colored_bgr, cv2.COLOR_BGR2RGB)
    out_rgb = cv2.resize(out_small, (w, h), interpolation=cv2.INTER_LINEAR) if (tw != w or th != h) else out_small

    # 在小尺寸灰度热图直接定位峰谷，零多余 resize
    min_val, max_val, min_loc, max_loc = cv2.minMaxLoc(blur)
    hot_xy = (int(max_loc[0] * w / tw), int(max_loc[1] * h / th))
    cold_xy = (int(min_loc[0] * w / tw), int(min_loc[1] * h / th))
    center_val = float(blur[th // 2, tw // 2])
    return out_rgb, {
        "hot_xy": hot_xy,
        "cold_xy": cold_xy,
        "hot_idx": round(22.0 + (max_val / 255.0) * 18.0, 1),
        "cold_idx": round(16.0 + (min_val / 255.0) * 12.0, 1),
        "center_idx": round(20.0 + (center_val / 255.0) * 16.0, 1),
    }


def _build_matrix_glyphs() -> np.ndarray:
    """预渲染 8 级亮度的 8×8 黑客矩阵字符位图（纯 cv2，零每帧绘制开销）。"""
    global _MATRIX_GLYPHS
    if _MATRIX_GLYPHS is not None:
        return _MATRIX_GLYPHS
    chars = (" ", ".", ":", "-", "+", "*", "#", "@")
    glyphs = np.zeros((len(chars), 8, 8), dtype=np.uint8)
    for i, ch in enumerate(chars):
        if ch == " ":
            continue
        tile = np.zeros((16, 16), dtype=np.uint8)
        cv2.putText(tile, ch, (2, 13), cv2.FONT_HERSHEY_SIMPLEX, 0.48, 255, 1, cv2.LINE_AA)
        glyphs[i] = cv2.resize(tile, (8, 8), interpolation=cv2.INTER_AREA)
    _MATRIX_GLYPHS = glyphs
    return glyphs


def fx_matrix(img_rgb: np.ndarray, *, tick: float = 0.0) -> np.ndarray:
    """黑客帝国实时绿磷字符矩阵流（全 numpy 向量化查表，板端高帧率）。"""
    src = _ensure_rgb(img_rgb)
    h, w = src.shape[:2]
    gw, gh = max(8, w // 8), max(8, h // 8)
    gray = cv2.cvtColor(src, cv2.COLOR_RGB2GRAY)
    small = cv2.resize(gray, (gw, gh), interpolation=cv2.INTER_AREA)

    # 动态矩阵雨帘高光相位
    cols = np.arange(gw, dtype=np.float32)[None, :]
    rows = np.arange(gh, dtype=np.float32)[:, None]
    rain_head = ((cols * 13.7 + tick * (7.5 + (cols % 5) * 1.8)) % gh)
    dist = (rain_head - rows) % gh
    rain_boost = np.where(dist < 6.0, (6.0 - dist) * 20.0, 0.0)

    lum = np.clip(small.astype(np.float32) * 0.92 + rain_boost, 0.0, 255.0)
    bins = np.clip((lum / 32.0).astype(np.int32), 0, 7)

    glyphs = _build_matrix_glyphs()
    # (gh, gw, 8, 8) -> (gh*8, gw*8)
    bitmap = glyphs[bins].transpose(0, 2, 1, 3).reshape(gh * 8, gw * 8)

    # 绿磷上色，头部亮白绿
    head_mask = np.repeat(np.repeat((dist < 1.3).astype(np.uint8), 8, axis=0), 8, axis=1)
    out = np.zeros((gh * 8, gw * 8, 3), dtype=np.uint8)
    out[:, :, 1] = bitmap
    out[:, :, 0] = np.where(head_mask > 0, (bitmap * 0.72).astype(np.uint8), (bitmap * 0.08).astype(np.uint8))
    out[:, :, 2] = np.where(head_mask > 0, (bitmap * 0.75).astype(np.uint8), (bitmap * 0.22).astype(np.uint8))

    if out.shape[0] != h or out.shape[1] != w:
        out = cv2.resize(out, (w, h), interpolation=cv2.INTER_NEAREST)
    return out


def fx_cyber_edge(img_rgb: np.ndarray) -> np.ndarray:
    """赛博霓虹线稿滤镜：暗蓝底图 + 青粉双色发光边缘。"""
    src = _ensure_rgb(img_rgb)
    gray = cv2.cvtColor(src, cv2.COLOR_RGB2GRAY)
    edges = cv2.Canny(cv2.GaussianBlur(gray, (3, 3), 0), 55, 145)
    edges_d = cv2.dilate(edges, np.ones((2, 2), dtype=np.uint8), iterations=1)

    base = (src.astype(np.float32) * 0.24).astype(np.uint8)
    base[:, :, 2] = np.clip(base[:, :, 2].astype(np.int16) + 22, 0, 255).astype(np.uint8)

    # 上半偏电青，下半偏霓虹粉
    h = src.shape[0]
    grad = np.linspace(0.0, 1.0, h, dtype=np.float32)[:, None]
    mask = edges_d > 0
    r_col = (34.0 * (1.0 - grad) + 236.0 * grad).astype(np.uint8)
    g_col = (211.0 * (1.0 - grad) + 72.0 * grad).astype(np.uint8)
    b_col = (238.0 * (1.0 - grad) + 185.0 * grad).astype(np.uint8)
    base[:, :, 0] = np.where(mask, np.broadcast_to(r_col, mask.shape), base[:, :, 0])
    base[:, :, 1] = np.where(mask, np.broadcast_to(g_col, mask.shape), base[:, :, 1])
    base[:, :, 2] = np.where(mask, np.broadcast_to(b_col, mask.shape), base[:, :, 2])
    return base


def fx_pixel_gb(img_rgb: np.ndarray, *, block: int = 6) -> np.ndarray:
    """经典 GameBoy 4 阶复古绿像素画滤镜。"""
    src = _ensure_rgb(img_rgb)
    h, w = src.shape[:2]
    b = max(2, int(block))
    gray = cv2.cvtColor(src, cv2.COLOR_RGB2GRAY)
    small = cv2.resize(gray, (max(8, w // b), max(8, h // b)), interpolation=cv2.INTER_AREA)
    idx = np.clip((small.astype(np.int32) * 4) // 256, 0, 3)
    palette = np.array(
        [
            [15, 56, 15],
            [48, 98, 48],
            [139, 172, 15],
            [155, 188, 15],
        ],
        dtype=np.uint8,
    )
    pix = palette[idx]
    return cv2.resize(pix, (w, h), interpolation=cv2.INTER_NEAREST)


def fx_fisheye(img_rgb: np.ndarray, *, strength: float = 0.58) -> np.ndarray:
    """趣味大头鱼眼广角滤镜（预计算 remap 映射表，板端零重算）。"""
    src = _ensure_rgb(img_rgb)
    h, w = src.shape[:2]
    key = (w, h, round(float(strength), 2))
    cached = _FISHEYE_CACHE.get(key)
    if cached is None:
        yy, xx = np.mgrid[0:h, 0:w].astype(np.float32)
        cx, cy = (w - 1) * 0.5, (h - 1) * 0.5
        rx, ry = max(1.0, w * 0.5), max(1.0, h * 0.5)
        nx = (xx - cx) / rx
        ny = (yy - cy) / ry
        r = np.sqrt(nx * nx + ny * ny)
        # 桶形膨胀中心放大（大头鱼眼特效）
        k = float(strength)
        factor = np.where(r > 1e-6, np.power(np.clip(r, 0.0, 1.4), 1.0 + k) / np.maximum(r, 1e-6), 1.0)
        map_x = (cx + nx * factor * rx).astype(np.float32)
        map_y = (cy + ny * factor * ry).astype(np.float32)
        _FISHEYE_CACHE[key] = (map_x, map_y)
    else:
        map_x, map_y = cached
    return cv2.remap(src, map_x, map_y, interpolation=cv2.INTER_LINEAR, borderMode=cv2.BORDER_CONSTANT, borderValue=(10, 13, 18))


def make_synthetic_demo_frame(w: int = 320, h: int = 240, *, tick: float = 0.0) -> np.ndarray:
    """无摄像头环境（PC 单测或 dry-run）下生成高对比彩色动态测试画面。"""
    yy, xx = np.mgrid[0:h, 0:w].astype(np.float32)
    r = np.clip(127.0 + 110.0 * np.sin(xx * 0.03 + tick), 0, 255).astype(np.uint8)
    g = np.clip(127.0 + 110.0 * np.cos(yy * 0.035 - tick * 0.8), 0, 255).astype(np.uint8)
    b = np.clip(127.0 + 100.0 * np.sin((xx + yy) * 0.02 + tick * 0.5), 0, 255).astype(np.uint8)
    out = np.stack([r, g, b], axis=-1)
    cx = int(w * (0.5 + 0.22 * math.sin(tick * 1.4)))
    cy = int(h * (0.5 + 0.18 * math.cos(tick * 1.1)))
    cv2.circle(out, (cx, cy), 34, (255, 240, 200), -1)
    return out
