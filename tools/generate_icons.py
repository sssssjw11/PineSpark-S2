"""PineSpark-S2 五大应用统一桌面图标离线生成工具（仅 PC 运行，绝不被板端导入）。

使用纯 `cv2 + numpy`（零 Pillow 依赖，符合全仓 AST 静态红线）在 `512×512` 4x 超采样画布
绘制统一深石墨超椭圆渐变底板 + 顶部高光环 + 专属配色几何主图形，高质量下采样至 `128×128`
RGBA PNG 写入 `apps/{pinedeck,pinesight,pinelens,pinesketch,pinelink}/icon.png`。
"""

from __future__ import annotations

import math
from pathlib import Path
from typing import Tuple

import cv2
import numpy as np

PROJECT_ROOT = Path(__file__).resolve().parent.parent
SIZE = 512
OUT_SIZE = 128

Rgb = Tuple[int, int, int]


def _rgb_to_bgr(rgb: Rgb) -> Tuple[int, int, int]:
    return (int(rgb[2]), int(rgb[1]), int(rgb[0]))


def _blend_layer(canvas_bgra: np.ndarray, overlay_bgr: np.ndarray, alpha_mask: np.ndarray) -> None:
    """在 BGRA 画布上按浮点 alpha 掩码（0..1）做平滑 Alpha 混合。"""
    a = np.clip(alpha_mask, 0.0, 1.0)[..., None]
    dst = canvas_bgra[:, :, :3].astype(np.float32)
    src = overlay_bgr.astype(np.float32)
    canvas_bgra[:, :, :3] = np.clip(dst * (1.0 - a) + src * a, 0.0, 255.0).astype(np.uint8)
    dst_a = canvas_bgra[:, :, 3:4].astype(np.float32) / 255.0
    out_a = a + dst_a * (1.0 - a)
    canvas_bgra[:, :, 3:4] = np.clip(out_a * 255.0, 0.0, 255.0).astype(np.uint8)


def _squircle_sdf(size: int, radius: float, power: float = 4.6) -> np.ndarray:
    coords = (np.arange(size, dtype=np.float32) + 0.5) - size * 0.5
    yy, xx = np.meshgrid(coords, coords, indexing="ij")
    nx = np.abs(xx) / radius
    ny = np.abs(yy) / radius
    return (nx**power + ny**power) ** (1.0 / power)


def _make_base_icon(accent_rgb: Rgb, secondary_rgb: Rgb) -> np.ndarray:
    """构建统一深石墨超椭圆渐变底板 + 专属光晕 + 顶部高光环（512×512 BGRA）。"""
    canvas = np.zeros((SIZE, SIZE, 4), dtype=np.uint8)

    # 超椭圆外缘抗锯齿蒙版
    sdf = _squircle_sdf(SIZE, radius=SIZE * 0.448, power=4.6)
    outer_alpha = np.clip((1.0 - sdf) * 140.0 + 0.5, 0.0, 1.0)

    # 斜向深石墨金属渐变
    yy, xx = np.mgrid[0:SIZE, 0:SIZE].astype(np.float32)
    t = np.clip((yy * 0.78 + xx * 0.22) / SIZE, 0.0, 1.0)
    top_col = np.array([40, 28, 20], dtype=np.float32)   # BGR (#141c28)
    bot_col = np.array([20, 14, 9], dtype=np.float32)    # BGR (#090e14)
    grad = top_col[None, None, :] * (1.0 - t[..., None]) + bot_col[None, None, :] * t[..., None]

    # 左上角专属主色柔和光晕 + 右下角微弱辅色光晕
    d1 = np.hypot((xx - SIZE * 0.30) / (SIZE * 0.62), (yy - SIZE * 0.22) / (SIZE * 0.52))
    g1 = np.exp(-(d1**2) * 2.1) * 0.24
    acc_bgr = np.array(_rgb_to_bgr(accent_rgb), dtype=np.float32)
    grad = grad * (1.0 - g1[..., None]) + acc_bgr[None, None, :] * g1[..., None]

    d2 = np.hypot((xx - SIZE * 0.76) / (SIZE * 0.58), (yy - SIZE * 0.80) / (SIZE * 0.50))
    g2 = np.exp(-(d2**2) * 2.4) * 0.12
    sec_bgr = np.array(_rgb_to_bgr(secondary_rgb), dtype=np.float32)
    grad = grad * (1.0 - g2[..., None]) + sec_bgr[None, None, :] * g2[..., None]

    # 外边框（阳极氧化暗灰边）
    rim_mask = np.clip(1.0 - np.abs(sdf - 0.978) / 0.022, 0.0, 1.0)
    rim_col = np.array([105, 82, 64], dtype=np.float32)
    grad = grad * (1.0 - rim_mask[..., None] * 0.85) + rim_col[None, None, :] * (rim_mask[..., None] * 0.85)

    # 内部专属细光环
    ring_mask = np.clip(1.0 - np.abs(sdf - 0.905) / 0.011, 0.0, 1.0)
    # 顶部高光更亮，底部更内敛
    top_weight = np.clip(1.25 - (yy / SIZE) * 1.15, 0.25, 1.0)
    ring_alpha = ring_mask * top_weight * 0.72
    grad = grad * (1.0 - ring_alpha[..., None]) + acc_bgr[None, None, :] * ring_alpha[..., None]

    # 顶部微弱玻璃高光弧带
    gloss = np.clip(1.0 - (yy - SIZE * 0.06) / (SIZE * 0.16), 0.0, 1.0) * np.clip(1.0 - np.abs(sdf - 0.84) / 0.12, 0.0, 1.0)
    white = np.array([255, 255, 255], dtype=np.float32)
    grad = grad * (1.0 - gloss[..., None] * 0.14) + white[None, None, :] * (gloss[..., None] * 0.14)

    canvas[:, :, :3] = np.clip(grad, 0.0, 255.0).astype(np.uint8)
    canvas[:, :, 3] = np.clip(outer_alpha * 255.0, 0.0, 255.0).astype(np.uint8)
    return canvas


def _draw_rounded_box(
    img: np.ndarray,
    x1: int,
    y1: int,
    x2: int,
    y2: int,
    r: int,
    color_rgb: Rgb,
    thickness: int = -1,
) -> None:
    col = _rgb_to_bgr(color_rgb) + (255,)
    r = max(1, min(r, (x2 - x1) // 2, (y2 - y1) // 2))
    if thickness < 0:
        cv2.rectangle(img, (x1 + r, y1), (x2 - r, y2), col, -1, cv2.LINE_AA)
        cv2.rectangle(img, (x1, y1 + r), (x2, y2 - r), col, -1, cv2.LINE_AA)
        for cx, cy in ((x1 + r, y1 + r), (x2 - r, y1 + r), (x1 + r, y2 - r), (x2 - r, y2 - r)):
            cv2.circle(img, (cx, cy), r, col, -1, cv2.LINE_AA)
    else:
        cv2.line(img, (x1 + r, y1), (x2 - r, y1), col, thickness, cv2.LINE_AA)
        cv2.line(img, (x1 + r, y2), (x2 - r, y2), col, thickness, cv2.LINE_AA)
        cv2.line(img, (x1, y1 + r), (x1, y2 - r), col, thickness, cv2.LINE_AA)
        cv2.line(img, (x2, y1 + r), (x2, y2 - r), col, thickness, cv2.LINE_AA)
        cv2.ellipse(img, (x1 + r, y1 + r), (r, r), 0, 180, 270, col, thickness, cv2.LINE_AA)
        cv2.ellipse(img, (x2 - r, y1 + r), (r, r), 0, 270, 360, col, thickness, cv2.LINE_AA)
        cv2.ellipse(img, (x2 - r, y2 - r), (r, r), 0, 0, 90, col, thickness, cv2.LINE_AA)
        cv2.ellipse(img, (x1 + r, y2 - r), (r, r), 0, 90, 180, col, thickness, cv2.LINE_AA)


def _save_icon(canvas_bgra: np.ndarray, out_path: Path) -> None:
    out_path.parent.mkdir(parents=True, exist_ok=True)
    small = cv2.resize(canvas_bgra, (OUT_SIZE, OUT_SIZE), interpolation=cv2.INTER_AREA)
    ok, buf = cv2.imencode(".png", small)
    if not ok:
        raise RuntimeError(f"PNG 编码失败: {out_path}")
    # 用 Path.write_bytes 兼容 Windows 中文路径
    out_path.write_bytes(buf.tobytes())


def generate_pinedeck_icon(out_path: Path) -> None:
    """PineDeck Pro：冰青审单窗 + 键盘矩阵 + 独立右上翡翠绿认证勾（不压边框）。"""
    c = _make_base_icon((56, 189, 248), (34, 197, 94))
    fg = np.zeros_like(c)

    # 上方审单窗口（留出右上角独立徽章空间）
    _draw_rounded_box(fg, 96, 118, 396, 294, 28, (20, 30, 44), -1)
    _draw_rounded_box(fg, 96, 118, 396, 294, 28, (56, 189, 248), 11)
    # 窗口顶栏左侧小圆点
    cv2.circle(fg, (132, 152), 7, _rgb_to_bgr((239, 68, 68)) + (255,), -1, cv2.LINE_AA)
    cv2.circle(fg, (156, 152), 7, _rgb_to_bgr((245, 158, 11)) + (255,), -1, cv2.LINE_AA)
    cv2.circle(fg, (180, 152), 7, _rgb_to_bgr((34, 197, 94)) + (255,), -1, cv2.LINE_AA)
    # 3 行结构化字段条
    _draw_rounded_box(fg, 128, 184, 308, 202, 8, (56, 189, 248), -1)
    _draw_rounded_box(fg, 128, 218, 356, 236, 8, (203, 219, 238), -1)
    _draw_rounded_box(fg, 128, 252, 272, 270, 8, (136, 154, 178), -1)

    # 下方迷你机械键盘底座
    _draw_rounded_box(fg, 92, 322, 420, 408, 22, (26, 36, 52), -1)
    _draw_rounded_box(fg, 92, 322, 420, 408, 22, (74, 96, 124), 7)
    for row in range(2):
        for col in range(5):
            kx1 = 114 + col * 58
            ky1 = 338 + row * 30
            kx2 = kx1 + 46
            ky2 = ky1 + 20
            key_rgb = (56, 189, 248) if (row == 1 and col == 4) else (220, 232, 246)
            _draw_rounded_box(fg, kx1, ky1, kx2, ky2, 6, key_rgb, -1)

    # 独立右上认证勾徽章（先画深石墨外隔离环，不破坏主窗连续边）
    bx, by = 398, 118
    cv2.circle(fg, (bx, by), 56, _rgb_to_bgr((11, 16, 24)) + (255,), -1, cv2.LINE_AA)
    cv2.circle(fg, (bx, by), 44, _rgb_to_bgr((34, 197, 94)) + (255,), -1, cv2.LINE_AA)
    pts = np.array([[bx - 18, by + 2], [bx - 4, by + 16], [bx + 21, by - 14]], dtype=np.int32)
    cv2.polylines(fg, [pts], False, _rgb_to_bgr((10, 14, 20)) + (255,), 13, cv2.LINE_AA)

    _blend_layer(c, fg[:, :, :3], fg[:, :, 3].astype(np.float32) / 255.0)
    _save_icon(c, out_path)


def generate_pinesight_icon(out_path: Path) -> None:
    """PineSight Pro：雷达青碧透视 3D 安全走廊 + 双层雷达波 + 精密 TTC 准星。"""
    c = _make_base_icon((34, 211, 238), (245, 158, 11))
    fg = np.zeros_like(c)

    # 顶部双层声纳波弧
    cx, cy_wave = 256, 212
    cv2.ellipse(fg, (cx, cy_wave), (144, 128), 0, 222, 318, _rgb_to_bgr((34, 211, 238)) + (255,), 16, cv2.LINE_AA)
    cv2.ellipse(fg, (cx, cy_wave), (104, 92), 0, 220, 320, _rgb_to_bgr((52, 211, 153)) + (255,), 14, cv2.LINE_AA)
    cv2.circle(fg, (cx, 84), 16, _rgb_to_bgr((56, 189, 248)) + (255,), -1, cv2.LINE_AA)

    # 透视 3D 走廊梯形边与横线
    cyan = _rgb_to_bgr((34, 211, 238)) + (255,)
    mint = _rgb_to_bgr((52, 211, 153)) + (255,)
    cv2.line(fg, (108, 410), (192, 206), cyan, 15, cv2.LINE_AA)
    cv2.line(fg, (404, 410), (320, 206), cyan, 15, cv2.LINE_AA)
    cv2.line(fg, (108, 410), (404, 410), mint, 13, cv2.LINE_AA)
    cv2.line(fg, (150, 316), (362, 316), _rgb_to_bgr((245, 158, 11)) + (255,), 11, cv2.LINE_AA)

    # 中心 TTC 雷达准星
    ty = 266
    cv2.circle(fg, (cx, ty), 56, _rgb_to_bgr((12, 18, 26)) + (255,), -1, cv2.LINE_AA)
    cv2.circle(fg, (cx, ty), 46, _rgb_to_bgr((245, 158, 11)) + (255,), 12, cv2.LINE_AA)
    cv2.line(fg, (cx - 78, ty), (cx - 50, ty), _rgb_to_bgr((245, 158, 11)) + (255,), 12, cv2.LINE_AA)
    cv2.line(fg, (cx + 50, ty), (cx + 78, ty), _rgb_to_bgr((245, 158, 11)) + (255,), 12, cv2.LINE_AA)
    cv2.line(fg, (cx, ty - 78), (cx, ty - 50), _rgb_to_bgr((245, 158, 11)) + (255,), 12, cv2.LINE_AA)
    cv2.line(fg, (cx, ty + 50), (cx, ty + 78), _rgb_to_bgr((245, 158, 11)) + (255,), 12, cv2.LINE_AA)
    cv2.circle(fg, (cx, ty), 20, _rgb_to_bgr((239, 68, 68)) + (255,), -1, cv2.LINE_AA)

    _blend_layer(c, fg[:, :, :3], fg[:, :, 3].astype(np.float32) / 255.0)
    _save_icon(c, out_path)


def generate_pinelens_icon(out_path: Path) -> None:
    """PineLens Pro：徕卡琥珀金完整四角取景器 + 双环光圈镜头 + 电子水平仪（零遮断角点）。"""
    c = _make_base_icon((245, 158, 11), (34, 197, 94))
    fg = np.zeros_like(c)

    amber = _rgb_to_bgr((245, 158, 11)) + (255,)
    emerald = _rgb_to_bgr((34, 197, 94)) + (255,)
    slate = _rgb_to_bgr((96, 116, 144)) + (255,)

    # 100% 完整对称的四枚 L 型取景器弯角（无任何元素压断！）
    x1, y1, x2, y2, ln, th = 104, 118, 408, 394, 58, 17
    for (cx, cy, dx, dy) in ((x1, y1, 1, 1), (x2, y1, -1, 1), (x1, y2, 1, -1), (x2, y2, -1, -1)):
        cv2.line(fg, (cx, cy), (cx + dx * ln, cy), amber, th, cv2.LINE_AA)
        cv2.line(fg, (cx, cy), (cx, cy + dy * ln), amber, th, cv2.LINE_AA)

    # 细三分法辅助线（居中不碰弯角）
    for gx in (210, 302):
        cv2.line(fg, (gx, 166), (gx, 346), slate, 4, cv2.LINE_AA)
    for gy in (210, 302):
        cv2.line(fg, (152, gy), (360, gy), slate, 4, cv2.LINE_AA)

    # 横贯精密电子水平仪基线（翡翠绿）
    cy = 256
    cx = 256
    cv2.line(fg, (112, cy), (176, cy), emerald, 13, cv2.LINE_AA)
    cv2.line(fg, (336, cy), (400, cy), emerald, 13, cv2.LINE_AA)

    # 中心徕卡双环光学镜头
    cv2.circle(fg, (cx, cy), 86, _rgb_to_bgr((13, 18, 26)) + (255,), -1, cv2.LINE_AA)
    cv2.circle(fg, (cx, cy), 76, _rgb_to_bgr((240, 245, 252)) + (255,), 14, cv2.LINE_AA)
    cv2.circle(fg, (cx, cy), 50, amber, 12, cv2.LINE_AA)
    cv2.ellipse(fg, (cx, cy), (34, 34), 0, 200, 285, _rgb_to_bgr((125, 211, 252)) + (255,), 9, cv2.LINE_AA)
    cv2.circle(fg, (cx, cy), 18, emerald, -1, cv2.LINE_AA)

    # 顶部居中极克制红点录制灯（完全远离四角弯角）
    cv2.circle(fg, (cx, 120), 10, _rgb_to_bgr((239, 68, 68)) + (255,), -1, cv2.LINE_AA)

    _blend_layer(c, fg[:, :, :3], fg[:, :, 3].astype(np.float32) / 255.0)
    _save_icon(c, out_path)


def generate_pinesketch_icon(out_path: Path) -> None:
    """PineSketch：薄荷绿微倾米白 A4 画纸 + 手绘按钮 + 黑墨斜坡 + 机甲小人 + 星标。"""
    c = _make_base_icon((52, 211, 153), (56, 189, 248))
    fg = np.zeros_like(c)

    # 柔和阴影 + 微倾白纸四边形
    paper_pts = np.array([[106, 118], [412, 98], [422, 386], [96, 408]], dtype=np.int32)
    shadow_pts = paper_pts + np.array([8, 12], dtype=np.int32)
    cv2.fillConvexPoly(fg, shadow_pts, _rgb_to_bgr((4, 8, 14)) + (160,), cv2.LINE_AA)
    cv2.fillConvexPoly(fg, paper_pts, _rgb_to_bgr((246, 247, 244)) + (255,), cv2.LINE_AA)
    cv2.polylines(fg, [paper_pts], True, _rgb_to_bgr((52, 211, 153)) + (255,), 12, cv2.LINE_AA)

    # 上排两个手绘按钮框：播放三角 & 快进双三角
    _draw_rounded_box(fg, 134, 150, 246, 232, 12, (56, 189, 248), 9)
    play_tri = np.array([[172, 168], [172, 214], [214, 191]], dtype=np.int32)
    cv2.fillConvexPoly(fg, play_tri, _rgb_to_bgr((34, 197, 94)) + (255,), cv2.LINE_AA)

    _draw_rounded_box(fg, 266, 144, 382, 226, 12, (26, 34, 47), 9)
    ff1 = np.array([[292, 164], [292, 206], [326, 185]], dtype=np.int32)
    ff2 = np.array([[326, 164], [326, 206], [360, 185]], dtype=np.int32)
    cv2.fillConvexPoly(fg, ff1, _rgb_to_bgr((245, 158, 11)) + (255,), cv2.LINE_AA)
    cv2.fillConvexPoly(fg, ff2, _rgb_to_bgr((245, 158, 11)) + (255,), cv2.LINE_AA)

    # 底部手绘黑墨平台与斜坡
    cv2.line(fg, (124, 352), (242, 346), _rgb_to_bgr((24, 32, 44)) + (255,), 18, cv2.LINE_AA)
    cv2.line(fg, (266, 342), (382, 304), _rgb_to_bgr((24, 32, 44)) + (255,), 18, cv2.LINE_AA)
    # 平台顶沿荧光薄荷高亮
    cv2.line(fg, (124, 341), (242, 335), _rgb_to_bgr((52, 211, 153)) + (255,), 5, cv2.LINE_AA)
    cv2.line(fg, (266, 331), (382, 293), _rgb_to_bgr((52, 211, 153)) + (255,), 5, cv2.LINE_AA)

    # 跳跃轨迹弧线
    cv2.ellipse(fg, (226, 336), (48, 42), -15, 185, 325, _rgb_to_bgr((56, 189, 248)) + (255,), 8, cv2.LINE_AA)

    # 像素机甲小人剪影（护目镜+躯干+摆腿）
    px, py = 248, 286
    _draw_rounded_box(fg, px - 14, py - 8, px + 14, py + 24, 7, (52, 211, 153), -1)
    _draw_rounded_box(fg, px - 16, py - 32, px + 16, py - 8, 7, (226, 232, 240), -1)
    _draw_rounded_box(fg, px - 2, py - 24, px + 13, py - 15, 3, (14, 165, 233), -1)
    cv2.line(fg, (px - 6, py + 24), (px - 18, py + 44), _rgb_to_bgr((16, 185, 129)) + (255,), 10, cv2.LINE_AA)
    cv2.line(fg, (px + 6, py + 24), (px + 20, py + 40), _rgb_to_bgr((16, 185, 129)) + (255,), 10, cv2.LINE_AA)

    # 右上目标五角星（琥珀金）
    sx, sy = 354, 268
    star_pts = []
    for i in range(10):
        ang = -math.pi * 0.5 + i * math.pi / 5.0
        r = 28.0 if i % 2 == 0 else 12.0
        star_pts.append([round(sx + r * math.cos(ang)), round(sy + r * math.sin(ang))])
    star_arr = np.array(star_pts, dtype=np.int32)
    cv2.fillPoly(fg, [star_arr], _rgb_to_bgr((245, 158, 11)) + (255,), cv2.LINE_AA)
    cv2.polylines(fg, [star_arr], True, _rgb_to_bgr((26, 34, 47)) + (255,), 5, cv2.LINE_AA)

    _blend_layer(c, fg[:, :, :3], fg[:, :, 3].astype(np.float32) / 255.0)
    _save_icon(c, out_path)


def generate_pinelink_icon(out_path: Path) -> None:
    """PineLink：电光紫罗兰深石墨底板 + 左侧光学镜头 + 右侧智能手机 + 无线连接弧 + 语音波纹。"""
    c = _make_base_icon((167, 139, 250), (56, 189, 248))
    fg = np.zeros_like(c)

    violet = _rgb_to_bgr((167, 139, 250)) + (255,)
    violet_bright = _rgb_to_bgr((216, 180, 254)) + (255,)
    cyan = _rgb_to_bgr((56, 189, 248)) + (255,)
    mint = _rgb_to_bgr((52, 211, 153)) + (255,)
    slate_dark = _rgb_to_bgr((16, 22, 34)) + (255,)
    slate_mid = _rgb_to_bgr((34, 46, 68)) + (255,)

    # 上方 5 根灵动语音波纹条（对称胶囊，居中偏上，远离外环）
    wave_bars = (
        (196, 120, 150, cyan),
        (226, 102, 168, violet),
        (256, 90, 180, violet_bright),
        (286, 102, 168, violet),
        (316, 120, 150, cyan),
    )
    for wx, wy1, wy2, col in wave_bars:
        cv2.line(fg, (wx, wy1), (wx, wy2), col, 14, cv2.LINE_AA)

    # 左侧松果 CAM 光学镜头圆盘
    lx, ly = 152, 294
    cv2.circle(fg, (lx, ly), 72, slate_dark, -1, cv2.LINE_AA)
    cv2.circle(fg, (lx, ly), 66, violet, 12, cv2.LINE_AA)
    cv2.circle(fg, (lx, ly), 41, cyan, 9, cv2.LINE_AA)
    cv2.ellipse(fg, (lx, ly), (26, 26), 0, 205, 290, violet_bright, 7, cv2.LINE_AA)
    cv2.circle(fg, (lx, ly), 15, mint, -1, cv2.LINE_AA)

    # 中央双层无线连接弧（镜头 -> 手机，留出干净呼吸间隙不碰手机边框）
    cv2.ellipse(fg, (206, 294), (44, 60), 0, -48, 48, cyan, 12, cv2.LINE_AA)
    cv2.ellipse(fg, (206, 294), (72, 92), 0, -44, 44, violet_bright, 11, cv2.LINE_AA)

    # 右侧现代安卓全面屏手机（圆角机身 + 屏幕卡片 + 底部手势条）
    px1, py1, px2, py2 = 304, 198, 418, 394
    _draw_rounded_box(fg, px1, py1, px2, py2, 26, (18, 25, 38), -1)
    _draw_rounded_box(fg, px1, py1, px2, py2, 26, (167, 139, 250), 11)
    # 听筒微槽
    cv2.line(fg, (344, 218), (378, 218), slate_mid, 7, cv2.LINE_AA)
    # 屏幕内 3 条指令胶囊
    _draw_rounded_box(fg, 323, 240, 399, 264, 9, (167, 139, 250), -1)
    _draw_rounded_box(fg, 323, 278, 399, 300, 8, (56, 189, 248), -1)
    _draw_rounded_box(fg, 323, 314, 380, 334, 8, (52, 211, 153), -1)
    # 底部安卓导航手势横条
    cv2.line(fg, (340, 372), (382, 372), _rgb_to_bgr((226, 232, 240)) + (255,), 7, cv2.LINE_AA)

    _blend_layer(c, fg[:, :, :3], fg[:, :, 3].astype(np.float32) / 255.0)
    _save_icon(c, out_path)


def generate_pinedive_icon(out_path: Path) -> None:
    """PineDive：跳伞霓虹橙深石墨底板 + 降落伞伞盖与伞绳 + 全面屏手机 + 黄色 Freefall 引导箭头与点击涟漪。"""
    c = _make_base_icon((251, 146, 60), (56, 189, 248))
    fg = np.zeros_like(c)

    orange = _rgb_to_bgr((251, 146, 60)) + (255,)
    orange_bright = _rgb_to_bgr((254, 215, 170)) + (255,)
    yellow = _rgb_to_bgr((250, 204, 21)) + (255,)
    cyan = _rgb_to_bgr((56, 189, 248)) + (255,)
    slate_dark = _rgb_to_bgr((17, 24, 38)) + (255,)
    slate_mid = _rgb_to_bgr((42, 54, 76)) + (255,)

    # 伞绳（从伞盖下缘汇聚至手机顶部居中）
    hub = (256, 250)
    for rx in (138, 198, 256, 314, 374):
        cv2.line(fg, (rx, 178), hub, orange_bright, 7, cv2.LINE_AA)

    # 降落伞三段分色圆弧伞盖（居中饱满、不触碰外光环）
    cv2.ellipse(fg, (256, 180), (124, 88), 0, 180, 360, orange, -1, cv2.LINE_AA)
    cv2.ellipse(fg, (256, 180), (74, 88), 0, 180, 360, _rgb_to_bgr((254, 243, 199)) + (255,), -1, cv2.LINE_AA)
    cv2.ellipse(fg, (256, 180), (30, 88), 0, 180, 360, orange, -1, cv2.LINE_AA)
    # 伞盖下缘遮切弧营造立体穹顶
    cv2.ellipse(fg, (256, 180), (128, 18), 0, 0, 360, slate_dark, 10, cv2.LINE_AA)
    cv2.ellipse(fg, (256, 180), (124, 88), 0, 180, 360, orange_bright, 8, cv2.LINE_AA)

    # 下方居中全面屏手机
    px1, py1, px2, py2 = 176, 242, 336, 424
    _draw_rounded_box(fg, px1, py1, px2, py2, 28, (18, 24, 36), -1)
    _draw_rounded_box(fg, px1, py1, px2, py2, 28, (251, 146, 60), 11)
    cv2.line(fg, (236, 260), (276, 260), slate_mid, 7, cv2.LINE_AA)

    # 屏幕内淡色 App 卡片轮廓 + Freefall 标志性黄色 Click-Through 引导箭头 + 双层涟漪
    _draw_rounded_box(fg, 198, 280, 314, 312, 8, (30, 42, 62), -1)
    _draw_rounded_box(fg, 198, 326, 250, 376, 10, (30, 42, 62), -1)
    cv2.circle(fg, (284, 344), 28, cyan, 6, cv2.LINE_AA)
    cv2.circle(fg, (284, 344), 14, yellow, -1, cv2.LINE_AA)
    cv2.arrowedLine(fg, (214, 392), (270, 352), yellow, 11, cv2.LINE_AA, tipLength=0.34)

    _blend_layer(c, fg[:, :, :3], fg[:, :, 3].astype(np.float32) / 255.0)
    _save_icon(c, out_path)


def generate_pinehome_icon(out_path: Path) -> None:
    """PineHome：米家青绿深石墨底板 + 极简建筑屋顶与空间轮廓 + 顶部三弧无线波纹 + 中央发光家居光核。"""
    c = _make_base_icon((0, 196, 167), (56, 189, 248))
    fg = np.zeros_like(c)

    teal = _rgb_to_bgr((0, 196, 167)) + (255,)
    mint = _rgb_to_bgr((153, 246, 228)) + (255,)
    cyan = _rgb_to_bgr((56, 189, 248)) + (255,)
    slate_dark = _rgb_to_bgr((14, 24, 32)) + (255,)

    # 顶部三道居中 Wi-Fi / MIoT 无线弧（极简几何平衡）
    arc_cx, arc_cy = 256, 178
    for r, col, thick in ((94, cyan, 10), (62, teal, 11)):
        cv2.ellipse(fg, (arc_cx, arc_cy), (r, r), 0, 222, 318, col, thick, cv2.LINE_AA)

    # 房屋主体轮廓（圆润屋顶 + 实体深色填充 + 青绿描边）
    roof = np.array([[132, 260], [256, 160], [380, 260]], dtype=np.int32)
    house_pts = np.array([[166, 250], [256, 176], [346, 250], [346, 396], [166, 396]], dtype=np.int32)
    cv2.fillConvexPoly(fg, house_pts, slate_dark, cv2.LINE_AA)
    cv2.polylines(fg, [house_pts], True, teal, 16, cv2.LINE_AA)
    cv2.polylines(fg, [roof], False, mint, 22, cv2.LINE_AA)

    # 中央 MIoT 电源/光核（圆环 + 顶竖线 + 柔光中心）
    cv2.circle(fg, (256, 312), 48, teal, 11, cv2.LINE_AA)
    cv2.ellipse(fg, (256, 312), (48, 48), 0, 242, 298, slate_dark, 18, cv2.LINE_AA)
    cv2.line(fg, (256, 256), (256, 304), mint, 13, cv2.LINE_AA)
    cv2.circle(fg, (256, 318), 11, cyan, -1, cv2.LINE_AA)

    # 底座水平小指示条
    _draw_rounded_box(fg, 206, 412, 306, 426, 7, (0, 196, 167), -1)

    _blend_layer(c, fg[:, :, :3], fg[:, :, 3].astype(np.float32) / 255.0)
    _save_icon(c, out_path)


def generate_pinemood_icon(out_path: Path) -> None:
    """PineMood：情绪玫瑰粉深石墨底板 + 柔和双层氛围光环 + 极简微笑弧线与双星眼点。"""
    c = _make_base_icon((244, 114, 182), (129, 140, 248))
    fg = np.zeros_like(c)

    pink = _rgb_to_bgr((244, 114, 182)) + (255,)
    pink_hi = _rgb_to_bgr((251, 207, 232)) + (255,)
    indigo = _rgb_to_bgr((129, 140, 248)) + (255,)
    slate_dark = _rgb_to_bgr((22, 16, 28)) + (255,)

    # 外围氛围光环弧
    cv2.ellipse(fg, (256, 256), (168, 168), 0, 205, 335, indigo, 12, cv2.LINE_AA)
    cv2.ellipse(fg, (256, 256), (144, 144), 0, 30, 150, pink, 10, cv2.LINE_AA)

    # 主表情圆盘
    cv2.circle(fg, (256, 260), 116, slate_dark, -1, cv2.LINE_AA)
    cv2.circle(fg, (256, 260), 116, pink, 14, cv2.LINE_AA)

    # 灵动双眼 + 治愈微笑弧
    cv2.circle(fg, (214, 234), 16, pink_hi, -1, cv2.LINE_AA)
    cv2.circle(fg, (298, 234), 16, pink_hi, -1, cv2.LINE_AA)
    cv2.ellipse(fg, (256, 268), (58, 44), 0, 22, 158, pink_hi, 14, cv2.LINE_AA)

    # 顶部情绪光芒小星点
    cv2.circle(fg, (346, 154), 12, indigo, -1, cv2.LINE_AA)
    cv2.circle(fg, (164, 162), 9, pink_hi, -1, cv2.LINE_AA)

    _blend_layer(c, fg[:, :, :3], fg[:, :, 3].astype(np.float32) / 255.0)
    _save_icon(c, out_path)


def generate_pinelockon_icon(out_path: Path) -> None:
    """PineLockOn：激光哨兵黄深石墨底板 + 光学四角锁定框 + 十字瞄准线 + 中心菱形目标核。"""
    c = _make_base_icon((234, 179, 8), (239, 68, 68))
    fg = np.zeros_like(c)

    gold = _rgb_to_bgr((234, 179, 8)) + (255,)
    gold_hi = _rgb_to_bgr((254, 240, 138)) + (255,)
    red = _rgb_to_bgr((239, 68, 68)) + (255,)
    slate_dark = _rgb_to_bgr((20, 18, 12)) + (255,)

    # 四角精密光学锁定框
    x1, y1, x2, y2, ln = 122, 122, 390, 390, 74
    for px, py, dx, dy in (
        (x1, y1, ln, ln),
        (x2, y1, -ln, ln),
        (x1, y2, ln, -ln),
        (x2, y2, -ln, -ln),
    ):
        cv2.line(fg, (px, py), (px + dx, py), gold, 18, cv2.LINE_AA)
        cv2.line(fg, (px, py), (px, py + dy), gold, 18, cv2.LINE_AA)

    # 中央雷达环与四向瞄准短线
    cv2.circle(fg, (256, 256), 88, slate_dark, -1, cv2.LINE_AA)
    cv2.circle(fg, (256, 256), 88, gold_hi, 10, cv2.LINE_AA)
    for lx1, ly1, lx2, ly2 in ((256, 134, 256, 186), (256, 326, 256, 378), (134, 256, 186, 256), (326, 256, 378, 256)):
        cv2.line(fg, (lx1, ly1), (lx2, ly2), gold, 11, cv2.LINE_AA)

    # 中心警戒红核与高光
    diamond = np.array([[256, 212], [300, 256], [256, 300], [212, 256]], dtype=np.int32)
    cv2.fillConvexPoly(fg, diamond, red, cv2.LINE_AA)
    cv2.polylines(fg, [diamond], True, gold_hi, 7, cv2.LINE_AA)
    cv2.circle(fg, (256, 256), 14, gold_hi, -1, cv2.LINE_AA)

    _blend_layer(c, fg[:, :, :3], fg[:, :, 3].astype(np.float32) / 255.0)
    _save_icon(c, out_path)


def generate_pinebubble_icon(out_path: Path) -> None:
    """PineBubble：霓虹泡泡紫粉深石墨底板 + 立体发光玻璃泡泡圆环 + 镜面弯月高光 + 四角星芒。"""
    c = _make_base_icon((232, 121, 249), (56, 189, 248))
    fg = np.zeros_like(c)

    magenta = _rgb_to_bgr((232, 121, 249)) + (255,)
    pink_hi = _rgb_to_bgr((245, 208, 254)) + (255,)
    cyan = _rgb_to_bgr((56, 189, 248)) + (255,)
    slate_dark = _rgb_to_bgr((20, 14, 28)) + (255,)

    # 主圆形玻璃泡泡体 + 霓虹双色外环
    cv2.circle(fg, (256, 256), 146, slate_dark, -1, cv2.LINE_AA)
    cv2.ellipse(fg, (256, 256), (146, 146), 0, 180, 360, magenta, 16, cv2.LINE_AA)
    cv2.ellipse(fg, (256, 256), (146, 146), 0, 0, 180, cyan, 16, cv2.LINE_AA)
    cv2.circle(fg, (256, 256), 116, _rgb_to_bgr((44, 28, 62)) + (255,), 4, cv2.LINE_AA)

    # 左上玻璃高光弯月与小光斑
    cv2.ellipse(fg, (256, 256), (110, 110), 0, 208, 258, pink_hi, 14, cv2.LINE_AA)
    cv2.circle(fg, (194, 178), 11, pink_hi, -1, cv2.LINE_AA)

    # 中央萌趣电子表情 + 闪烁星芒（代表潮玩桌宠 + 24合一百变副屏）
    cv2.circle(fg, (214, 244), 16, pink_hi, -1, cv2.LINE_AA)
    cv2.circle(fg, (298, 244), 16, cyan, -1, cv2.LINE_AA)
    cv2.ellipse(fg, (256, 266), (44, 30), 0, 18, 162, pink_hi, 12, cv2.LINE_AA)

    # 右上悬浮小气泡
    cv2.circle(fg, (366, 148), 32, slate_dark, -1, cv2.LINE_AA)
    cv2.circle(fg, (366, 148), 32, magenta, 10, cv2.LINE_AA)
    cv2.circle(fg, (356, 138), 7, pink_hi, -1, cv2.LINE_AA)

    _blend_layer(c, fg[:, :, :3], fg[:, :, 3].astype(np.float32) / 255.0)
    _save_icon(c, out_path)


def generate_all(root: Path = PROJECT_ROOT) -> None:
    apps_dir = root / "apps"
    generate_pinedeck_icon(apps_dir / "pinedeck" / "icon.png")
    generate_pinesight_icon(apps_dir / "pinesight" / "icon.png")
    generate_pinelens_icon(apps_dir / "pinelens" / "icon.png")
    generate_pinesketch_icon(apps_dir / "pinesketch" / "icon.png")
    generate_pinelink_icon(apps_dir / "pinelink" / "icon.png")
    generate_pinedive_icon(apps_dir / "pinedive" / "icon.png")
    generate_pinehome_icon(apps_dir / "pinehome" / "icon.png")
    generate_pinemood_icon(apps_dir / "pinemood" / "icon.png")
    generate_pinelockon_icon(apps_dir / "pinelockon" / "icon.png")
    generate_pinebubble_icon(apps_dir / "pinebubble" / "icon.png")


if __name__ == "__main__":
    generate_all()
    print("Generated 10 PineSpark-S2 icons (128x128 RGBA PNG, 4x supersampled).")
