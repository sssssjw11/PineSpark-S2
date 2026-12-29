"""640×480 触屏产品级硬件 UI 设计系统与原生中文字体布局工具。

设计原则：
1. 严格避免在板端使用 Pillow 动态绘制（防 Pillow 12.0.0 SIGSEGV），全部圆角、胶囊、
   取景角标、进度条、Toast 与顶栏均基于 MaixPy 原生 `draw_rect`/`draw_circle`/`draw_line`/`draw_string`
   + `SourceHanSansCN-Regular.otf`。
2. 在无 `maix` 的 PC 单测环境下，所有绘制原语均安全 no-op，状态/反馈控制器为纯 Python 可单测实现。
3. 深石墨低眩光底色 + 各应用专属主题强调色，克制使用实心红色避免退出键抢夺主操作焦点。
"""

from __future__ import annotations

import math
import time
from dataclasses import dataclass
from typing import Dict, List, Optional, Sequence, Tuple

from .config import FONT_PATH
from .hardware import HAS_MAIX

SCREEN_WIDTH = 640
SCREEN_HEIGHT = 480

RgbColor = Tuple[int, int, int]

# 深曜石精密仪器高对比度调色板（对齐 DESIGN.md，零纯黑/纯白生硬对撞）
THEME: Dict[str, RgbColor] = {
    "bg": (11, 12, 15),
    "surface": (19, 21, 26),
    "surface_alt": (27, 30, 37),
    "surface_hi": (37, 41, 50),
    "inset": (13, 16, 22),
    "border": (46, 51, 62),
    "border_soft": (33, 37, 46),
    "text": (236, 240, 245),
    "muted": (134, 143, 158),
    "accent": (64, 178, 232),     # 默认冰青主强调
    "ok": (46, 196, 124),         # 沉稳翡翠安全绿
    "warn": (235, 160, 28),       # 徕卡琥珀
    "danger": (224, 82, 82),      # 低噪砖红（专供急停/告警）
    "qr_paper": (232, 236, 242),  # 二维码柔象牙纸白（防眩光且秒解）
    "black": (11, 12, 15),
    "white": (244, 247, 251),
}

# 10 款应用专属身份色（收敛去荧光 10%~15%，保持清晰色相辨识）
APP_ACCENTS: Dict[str, RgbColor] = {
    "pinedeck": (64, 178, 232),    # 冰青蓝
    "pinesight": (38, 192, 216),   # 雷达青碧
    "pinelens": (235, 160, 28),    # 徕卡琥珀金
    "pinesketch": (56, 196, 144),  # 沉稳薄荷绿
    "pinelink": (148, 128, 236),   # 冷调电光紫
    "pinedive": (238, 142, 64),    # 仪器跳伞橙
    "pinehome": (20, 184, 158),    # 精密米家青
    "pinemood": (226, 112, 162),   # 柔雾玫瑰粉
    "pinelockon": (226, 174, 36),  # 激光哨兵黄
    "pinebubble": (198, 118, 232), # 阳极洋红紫
}

BUTTON_VARIANTS = ("primary", "secondary", "ghost", "danger_outline", "active", "exit")


def soft_surface(rgb: RgbColor, ratio: float = 0.14) -> RgbColor:
    """将强调色与一级深曜石面板柔和混合，生成低眩光语义微底色。"""
    return _blend_rgb(THEME["surface"], rgb, ratio)


def soft_border(rgb: RgbColor, ratio: float = 0.36) -> RgbColor:
    """将强调色与发丝暗边柔和混合，避免原色直接描全屏大框。"""
    return _blend_rgb(THEME["border_soft"], rgb, ratio)


@dataclass(frozen=True)
class Rect:
    """不可变矩形区域，用于 640×480 触屏按钮命中检测与排版。"""

    x: int
    y: int
    w: int
    h: int
    label: str = ""
    action: str = ""

    @property
    def x2(self) -> int:
        return self.x + self.w

    @property
    def y2(self) -> int:
        return self.y + self.h

    def contains(self, px: float, py: float) -> bool:
        return self.x <= px < self.x2 and self.y <= py < self.y2


def _clamp_rgb(rgb: RgbColor) -> RgbColor:
    return (
        max(0, min(255, int(rgb[0]))),
        max(0, min(255, int(rgb[1]))),
        max(0, min(255, int(rgb[2]))),
    )


def _blend_rgb(base: RgbColor, target: RgbColor, ratio: float) -> RgbColor:
    t = max(0.0, min(1.0, float(ratio)))
    b = _clamp_rgb(base)
    dst = _clamp_rgb(target)
    return (
        round(b[0] + (dst[0] - b[0]) * t),
        round(b[1] + (dst[1] - b[1]) * t),
        round(b[2] + (dst[2] - b[2]) * t),
    )


def _contrast_text(bg_rgb: RgbColor) -> RgbColor:
    r, g, b = _clamp_rgb(bg_rgb)
    # 感知亮度高时使用深墨黑，否则使用高对比度柔白
    luma = 0.299 * r + 0.587 * g + 0.114 * b
    return (9, 13, 19) if luma >= 140.0 else THEME["text"]


def display_char_width(ch: str) -> float:
    """估算单个字符相对 ASCII 字符的视觉宽度（CJK 宽约 1.85 倍）。"""
    code = ord(ch)
    if code >= 0x2E80:
        return 1.85
    if ch.isupper():
        return 1.15
    return 1.0


def wrap_text(text: str, max_cols: float = 20.0, max_lines: Optional[int] = None) -> List[str]:
    """按视觉列宽对中英混排文本安全换行，可选截断行数并补省略号。"""
    if not text:
        return []
    limit = max(4.0, float(max_cols))
    lines: List[str] = []
    for paragraph in text.replace("\r\n", "\n").replace("\r", "\n").split("\n"):
        if not paragraph:
            lines.append("")
            continue
        cur: List[str] = []
        width = 0.0
        for ch in paragraph:
            cw = display_char_width(ch)
            if cur and (width + cw) > limit:
                lines.append("".join(cur))
                cur = [ch]
                width = cw
            else:
                cur.append(ch)
                width += cw
        if cur:
            lines.append("".join(cur))
    if max_lines is not None and max_lines > 0 and len(lines) > max_lines:
        trimmed = lines[:max_lines]
        tail = trimmed[-1]
        trimmed[-1] = (tail[:-1] if len(tail) > 1 else "") + "…"
        return trimmed
    return lines


def layout_bottom_bar(
    items: List[Tuple[str, str]],
    *,
    width: int = SCREEN_WIDTH,
    height: int = SCREEN_HEIGHT,
    bar_height: int = 58,
    margin: int = 10,
    gap: int = 10,
) -> List[Rect]:
    """生成 640×480 底部触控按钮排布列表。"""
    if not items:
        return []
    n = len(items)
    usable_w = max(1, width - 2 * margin - (n - 1) * gap)
    btn_w = usable_w // n
    y = max(0, height - bar_height - margin)
    rects: List[Rect] = []
    for idx, (label, action) in enumerate(items):
        x = margin + idx * (btn_w + gap)
        w = (width - margin - x) if idx == n - 1 else btn_w
        rects.append(Rect(x=x, y=y, w=max(1, w), h=bar_height, label=label, action=action))
    return rects


def hit_test(buttons: List[Rect], px: float, py: float) -> Optional[Rect]:
    for btn in buttons:
        if btn.contains(px, py):
            return btn
    return None


class FpsMeter:
    """稳态滑动窗口 FPS 统计器（避免首帧 dt≈0 算出 1000fps 虚高）。"""

    def __init__(self, window_sec: float = 0.4, min_elapsed_sec: float = 0.12) -> None:
        self.window_sec = max(0.1, float(window_sec))
        self.min_elapsed_sec = max(0.05, float(min_elapsed_sec))
        self._win_start: Optional[float] = None
        self._frames = 0
        self.value = 0.0

    def reset(self) -> None:
        self._win_start = None
        self._frames = 0
        self.value = 0.0

    def tick(self, now: float) -> float:
        ts = float(now)
        if self._win_start is None:
            self._win_start = ts
            self._frames = 0
            return self.value
        elapsed = ts - self._win_start
        if elapsed < 0.0:
            self._win_start = ts
            self._frames = 0
            return self.value
        self._frames += 1
        if elapsed >= self.window_sec:
            self.value = self._frames / elapsed
            self._win_start = ts
            self._frames = 0
        elif self.value <= 0.0 and elapsed >= self.min_elapsed_sec:
            self.value = self._frames / elapsed
        return self.value


class TouchFeedback:
    """纯 Python 触控按压高亮反馈控制器（默认 0.18s 按压余辉）。"""

    def __init__(self, duration_sec: float = 0.18) -> None:
        self.duration_sec = max(0.02, float(duration_sec))
        self._action: Optional[str] = None
        self._until: float = -1e9

    def trigger(self, action: str, now: Optional[float] = None) -> None:
        ts = time.monotonic() if now is None else float(now)
        self._action = str(action or "")
        self._until = ts + self.duration_sec

    def is_pressed(self, action: str, now: Optional[float] = None) -> bool:
        if not self._action or self._action != action:
            return False
        ts = time.monotonic() if now is None else float(now)
        if ts >= self._until:
            self._action = None
            return False
        return True

    def active_action(self, now: Optional[float] = None) -> Optional[str]:
        if not self._action:
            return None
        ts = time.monotonic() if now is None else float(now)
        if ts >= self._until:
            self._action = None
            return None
        return self._action

    def clear(self) -> None:
        self._action = None
        self._until = -1e9


class ToastBanner:
    """纯 Python 顶部浮层提示横幅控制器（支持 info / ok / warn / danger）。"""

    def __init__(self, default_duration_sec: float = 1.8) -> None:
        self.default_duration_sec = max(0.2, float(default_duration_sec))
        self._message: str = ""
        self._level: str = "info"
        self._start: float = -1e9
        self._until: float = -1e9

    def show(
        self,
        message: str,
        level: str = "info",
        duration: Optional[float] = None,
        now: Optional[float] = None,
    ) -> None:
        clean = str(message or "").strip()
        if not clean:
            self.dismiss()
            return
        ts = time.monotonic() if now is None else float(now)
        dur = self.default_duration_sec if duration is None else max(0.15, float(duration))
        norm_level = level if level in ("info", "ok", "warn", "danger") else "info"
        self._message = clean
        self._level = norm_level
        self._start = ts
        self._until = ts + dur

    def current(self, now: Optional[float] = None) -> Optional[Tuple[str, str, float]]:
        """返回 `(message, level, remaining_ratio)`；已过期或空则返回 `None`。"""
        if not self._message:
            return None
        ts = time.monotonic() if now is None else float(now)
        if ts < self._start:
            return None
        if ts >= self._until:
            self._message = ""
            return None
        span = max(1e-3, self._until - self._start)
        ratio = max(0.0, min(1.0, (self._until - ts) / span))
        return (self._message, self._level, ratio)

    def dismiss(self) -> None:
        self._message = ""
        self._until = -1e9


def compute_contain_rect(src_w: int, src_h: int, container: Rect) -> Rect:
    """计算源图按 `FIT_CONTAIN` 等比缩放并居中落入容器后的真实像素子矩形。"""
    sw = max(1, int(src_w))
    sh = max(1, int(src_h))
    cw = max(1, int(container.w))
    ch = max(1, int(container.h))
    scale = min(cw / sw, ch / sh)
    draw_w = max(1, min(cw, int(round(sw * scale))))
    draw_h = max(1, min(ch, int(round(sh * scale))))
    ox = container.x + (cw - draw_w) // 2
    oy = container.y + (ch - draw_h) // 2
    return Rect(x=ox, y=oy, w=draw_w, h=draw_h)


def load_board_font(
    *,
    name: str = "sourcehansans",
    path: str = FONT_PATH,
    size: int = 20,
    set_default: bool = True,
) -> bool:
    """在松果真机上加载原生中文字体；PC 无 maix 环境返回 False。"""
    if not HAS_MAIX:
        return False
    from maix import err, image  # type: ignore

    rc = image.load_font(name, path, size=int(size))
    if rc != err.Err.ERR_NONE:
        return False
    if set_default:
        image.set_default_font(name)
    return True


def make_color(rgb: RgbColor):
    """将 RGB 元组转为 `maix.image.Color`（PC 无 maix 时直接返回元组）。"""
    r, g, b = _clamp_rgb(rgb)
    if not HAS_MAIX:
        return (r, g, b)
    from maix import image  # type: ignore

    return image.Color.from_rgb(r, g, b)


def estimate_text_size(text: str, font_size: int = 20) -> Tuple[int, int]:
    """估算单行中英混排文本像素宽高（无 `maix.image.string_size` 时的兜底）。"""
    if not text:
        return (0, font_size)
    ascii_unit = max(6.0, font_size * 0.54)
    width = sum(display_char_width(ch) * ascii_unit for ch in text)
    return (round(width), int(font_size))


def _measure_text(text: str, scale: float) -> Tuple[int, int]:
    if not text:
        return (0, max(8, round(20 * scale)))
    if HAS_MAIX:
        try:
            from maix import image  # type: ignore

            sz = image.string_size(text, scale=float(scale))
            return (int(sz[0]), int(sz[1]))
        except Exception:
            pass
    return estimate_text_size(text, font_size=max(8, round(20 * scale)))


def _draw_text(img, x: int, y: int, text: str, rgb: RgbColor, *, scale: float = 0.8) -> None:
    if img is None or not HAS_MAIX:
        return
    clean = str(text or "")
    if not clean:
        return
    img.draw_string(int(x), int(y), clean, color=make_color(rgb), scale=float(scale))


def _fill_rounded_shape(img, x: int, y: int, w: int, h: int, r: int, color_obj) -> None:
    """用 MaixPy 原生 `draw_rect` + `draw_circle` 高速绘制无缺口实心圆角矩形。"""
    if w <= 0 or h <= 0:
        return
    rr = max(0, min(int(r), w // 2, h // 2))
    # 细竖标/窄进度条直接用利落矩形，避免 MaixPy draw_circle 小半径像素外凸形成“哑铃”
    if rr <= 2 or w <= 6 or h <= 6:
        img.draw_rect(x, y, w, h, color=color_obj, thickness=-1)
        return
    # 中央十字两个实心矩形 + 4 个角实心圆
    if w - 2 * rr > 0:
        img.draw_rect(x + rr, y, w - 2 * rr, h, color=color_obj, thickness=-1)
    if h - 2 * rr > 0:
        img.draw_rect(x, y + rr, w, h - 2 * rr, color=color_obj, thickness=-1)
    cx_l = x + rr
    cx_r = x + w - 1 - rr
    cy_t = y + rr
    cy_b = y + h - 1 - rr
    img.draw_circle(cx_l, cy_t, rr, color=color_obj, thickness=-1)
    img.draw_circle(cx_r, cy_t, rr, color=color_obj, thickness=-1)
    img.draw_circle(cx_l, cy_b, rr, color=color_obj, thickness=-1)
    img.draw_circle(cx_r, cy_b, rr, color=color_obj, thickness=-1)


def _stroke_rounded_outline(img, x: int, y: int, w: int, h: int, r: int, color_obj, thickness: int) -> None:
    """透明底圆角矩形描边（兼容无 `draw_arc` 的渲染器，绝不向框内多画圆弧）。"""
    if w <= 1 or h <= 1:
        return
    bt = max(1, int(thickness))
    rr = max(0, min(int(r), w // 2, h // 2))
    x2 = x + w - 1
    y2 = y + h - 1
    if rr <= 1:
        img.draw_rect(x, y, w, h, color=color_obj, thickness=bt)
        return
    # 4 条主边直线
    img.draw_line(x + rr, y, x2 - rr, y, color=color_obj, thickness=bt)
    img.draw_line(x + rr, y2, x2 - rr, y2, color=color_obj, thickness=bt)
    img.draw_line(x, y + rr, x, y2 - rr, color=color_obj, thickness=bt)
    img.draw_line(x2, y + rr, x2, y2 - rr, color=color_obj, thickness=bt)
    # 4 段 90° 自适应光滑圆角折线（按半径 4~8 段拟合，消除大卡片折角）
    segs = max(4, min(8, rr // 2))
    for corner_x, corner_y, a0 in (
        (x + rr, y + rr, math.pi),           # 左上
        (x2 - rr, y + rr, -math.pi * 0.5),   # 右上
        (x2 - rr, y2 - rr, 0.0),             # 右下
        (x + rr, y2 - rr, math.pi * 0.5),    # 左下
    ):
        prev_x = round(corner_x + rr * math.cos(a0))
        prev_y = round(corner_y + rr * math.sin(a0))
        for i in range(1, segs + 1):
            ang = a0 + (math.pi * 0.5) * (i / segs)
            nx = round(corner_x + rr * math.cos(ang))
            ny = round(corner_y + rr * math.sin(ang))
            img.draw_line(prev_x, prev_y, nx, ny, color=color_obj, thickness=bt)
            prev_x, prev_y = nx, ny


def draw_rounded_rect(
    img,
    x: int,
    y: int,
    w: int,
    h: int,
    radius: int = 8,
    *,
    fill: Optional[RgbColor] = None,
    border: Optional[RgbColor] = None,
    border_thickness: int = 1,
) -> None:
    """绘制原生真圆角矩形（支持实心填充、描边或双层平滑边框；PC 安全 no-op）。"""
    if img is None or not HAS_MAIX:
        return
    ix, iy, iw, ih = int(x), int(y), int(w), int(h)
    if iw <= 0 or ih <= 0:
        return
    rr = max(0, min(int(radius), iw // 2, ih // 2))
    bt = max(1, int(border_thickness))
    if fill is not None and border is not None:
        _fill_rounded_shape(img, ix, iy, iw, ih, rr, make_color(border))
        inner_w = iw - 2 * bt
        inner_h = ih - 2 * bt
        if inner_w > 0 and inner_h > 0:
            _fill_rounded_shape(img, ix + bt, iy + bt, inner_w, inner_h, max(0, rr - bt), make_color(fill))
    elif fill is not None:
        _fill_rounded_shape(img, ix, iy, iw, ih, rr, make_color(fill))
    elif border is not None:
        _stroke_rounded_outline(img, ix, iy, iw, ih, rr, make_color(border), bt)


def draw_panel(
    img,
    x: int,
    y: int,
    w: int,
    h: int,
    *,
    radius: int = 10,
    accent_bar: Optional[RgbColor] = None,
    elevated: bool = False,
    border: Optional[RgbColor] = None,
) -> None:
    """绘制精密暗黑仪器面板：表面亮度差 + 发丝暗边 + 单光源顶部 1px 微光棱（PC 安全 no-op）。"""
    if img is None or not HAS_MAIX:
        return
    ix, iy, iw, ih = int(x), int(y), int(w), int(h)
    if iw <= 2 or ih <= 2:
        return
    bg = THEME["surface_alt"] if elevated else THEME["surface"]
    brd = THEME["border_soft"] if border is None else border
    rr = max(0, min(int(radius), iw // 2, ih // 2))
    draw_rounded_rect(img, ix, iy, iw, ih, rr, fill=bg, border=brd, border_thickness=1)
    # 单光源顶部微弱镜面高光棱
    if iw > rr * 2 + 10:
        spec_col = _blend_rgb(bg, THEME["white"], 0.08)
        img.draw_line(ix + rr, iy + 1, ix + iw - rr - 1, iy + 1, color=make_color(spec_col), thickness=1)
    # 可选左侧 3px 垂直身份/状态微条
    if accent_bar is not None and ih > 24:
        bar_h = min(ih - 18, max(16, ih // 2))
        bar_y = iy + (ih - bar_h) // 2
        img.draw_rect(ix + 1, bar_y, 3, bar_h, color=make_color(accent_bar), thickness=-1)


def draw_qr_plate(
    img,
    x: int,
    y: int,
    w: int,
    h: int,
    *,
    radius: int = 10,
    pad: int = 12,
    border: Optional[RgbColor] = None,
) -> Rect:
    """绘制低眩光二维码柔象牙纸白托盘（外暗框 + 内柔白纸面），返回可用静区内框。"""
    ix, iy, iw, ih = int(x), int(y), int(w), int(h)
    inner = Rect(ix + pad, iy + pad, max(1, iw - pad * 2), max(1, ih - pad * 2))
    if img is None or not HAS_MAIX:
        return inner
    brd = THEME["border"] if border is None else border
    draw_rounded_rect(img, ix, iy, iw, ih, radius, fill=THEME["surface_alt"], border=brd, border_thickness=1)
    draw_rounded_rect(img, inner.x, inner.y, inner.w, inner.h, max(4, radius - 4), fill=THEME["qr_paper"])
    return inner


def draw_pill(
    img,
    x: int,
    y: int,
    w: int,
    h: int,
    text: str,
    *,
    fill: Optional[RgbColor] = None,
    border: Optional[RgbColor] = None,
    fg: Optional[RgbColor] = None,
    dot_rgb: Optional[RgbColor] = None,
    scale: float = 0.76,
    border_thickness: int = 1,
    radius: Optional[int] = None,
) -> None:
    """绘制精密状态胶囊徽标（用 2×10px 垂直微条取代 r=3 锯齿毛刺圆点，默认去亮外框）。"""
    if img is None or not HAS_MAIX:
        return
    ix, iy, iw, ih = int(x), int(y), int(w), int(h)
    if iw <= 2 or ih <= 2:
        return
    bg = THEME["surface_alt"] if fill is None else fill
    fg_rgb = _contrast_text(bg) if fg is None else fg
    rr = max(4, min(6, ih // 3)) if radius is None else int(radius)
    eff_border = None if border is None else _blend_rgb(bg, border, 0.45)
    draw_rounded_rect(img, ix, iy, iw, ih, rr, fill=bg, border=eff_border, border_thickness=border_thickness)

    clean = str(text or "")
    tw, th = _measure_text(clean, scale)
    dot_space = 8 if dot_rgb is not None else 0
    content_w = tw + dot_space
    start_x = ix + max(6, (iw - content_w) // 2)
    if dot_rgb is not None:
        bar_h = max(8, min(12, ih - 10))
        bar_y = iy + (ih - bar_h) // 2
        img.draw_rect(start_x, bar_y, 2, bar_h, color=make_color(dot_rgb), thickness=-1)
        start_x += dot_space
    # CJK 字体下沉空间补偿 +1px 视觉居中
    text_y = iy + max(1, (ih - th) // 2) + 1
    _draw_text(img, start_x, text_y, clean, fg_rgb, scale=scale)


def draw_viewfinder_corners(
    img,
    x: int,
    y: int,
    w: int,
    h: int,
    *,
    color: Optional[RgbColor] = None,
    length: int = 16,
    thickness: int = 2,
    inset: int = 0,
) -> None:
    """绘制精密 L 型光学取景框四角标（PC 安全 no-op）。"""
    if img is None or not HAS_MAIX:
        return
    ix = int(x) + int(inset)
    iy = int(y) + int(inset)
    iw = int(w) - 2 * int(inset)
    ih = int(h) - 2 * int(inset)
    if iw <= 4 or ih <= 4:
        return
    ln = max(4, min(int(length), iw // 3, ih // 3))
    bt = max(1, int(thickness))
    col = make_color(THEME["accent"] if color is None else color)
    x2 = ix + iw - 1
    y2 = iy + ih - 1
    # 左上
    img.draw_line(ix, iy, ix + ln, iy, color=col, thickness=bt)
    img.draw_line(ix, iy, ix, iy + ln, color=col, thickness=bt)
    # 右上
    img.draw_line(x2 - ln, iy, x2, iy, color=col, thickness=bt)
    img.draw_line(x2, iy, x2, iy + ln, color=col, thickness=bt)
    # 左下
    img.draw_line(ix, y2, ix + ln, y2, color=col, thickness=bt)
    img.draw_line(ix, y2 - ln, ix, y2, color=col, thickness=bt)
    # 右下
    img.draw_line(x2 - ln, y2, x2, y2, color=col, thickness=bt)
    img.draw_line(x2, y2 - ln, x2, y2, color=col, thickness=bt)


def draw_progress_bar(
    img,
    x: int,
    y: int,
    w: int,
    h: int,
    progress: float,
    *,
    track_rgb: Optional[RgbColor] = None,
    fill_rgb: Optional[RgbColor] = None,
    border_rgb: Optional[RgbColor] = None,
    radius: Optional[int] = None,
) -> None:
    """绘制圆角进度条/充能条（progress 自动钳位至 [0, 1]；PC 安全 no-op）。"""
    if img is None or not HAS_MAIX:
        return
    ix, iy, iw, ih = int(x), int(y), int(w), int(h)
    if iw <= 2 or ih <= 2:
        return
    rr = (ih // 2) if radius is None else int(radius)
    track = THEME["surface_alt"] if track_rgb is None else track_rgb
    fill = THEME["accent"] if fill_rgb is None else fill_rgb
    draw_rounded_rect(img, ix, iy, iw, ih, rr, fill=track, border=border_rgb, border_thickness=1)
    ratio = max(0.0, min(1.0, float(progress) if math.isfinite(progress) else 0.0))
    if ratio <= 0.01:
        return
    pad = 1 if border_rgb is not None else 0
    inner_w = max(0, iw - 2 * pad)
    inner_h = max(0, ih - 2 * pad)
    # 极小值 (<8%) 不再强制鼓成胖糖豆，按真实比例最小 3px 细标呈现
    fw = max(3, round(inner_w * ratio))
    fw = min(inner_w, fw)
    if fw > 0 and inner_h > 0:
        fill_r = 0 if fw < inner_h else min(rr, inner_h // 2)
        draw_rounded_rect(img, ix + pad, iy + pad, fw, inner_h, fill_r, fill=fill)


def draw_top_bar(
    img,
    title: str,
    *,
    accent: Optional[RgbColor] = None,
    pills: Optional[Sequence[Dict[str, object]]] = None,
    fn_hint: str = "",
    fps: Optional[float] = None,
    telemetry: Optional[Tuple[str, RgbColor]] = None,
    height: int = 44,
    max_pills: int = 2,
) -> None:
    """绘制净空精密暗黑顶栏：3px 竖标 + 标题 + <=2 枚无框柔实底微标 + 无框等宽遥测读数。"""
    if img is None or not HAS_MAIX:
        return
    bar_h = max(32, int(height))
    acc = THEME["accent"] if accent is None else accent
    img.draw_rect(0, 0, SCREEN_WIDTH, bar_h, color=make_color(THEME["surface"]), thickness=-1)
    img.draw_line(0, bar_h - 1, SCREEN_WIDTH, bar_h - 1, color=make_color(THEME["border_soft"]), thickness=1)
    # 左侧品牌 3px 垂直刻线
    img.draw_rect(10, 11, 3, bar_h - 22, color=make_color(acc), thickness=-1)
    title_scale = 0.86
    tw, th = _measure_text(title, title_scale)
    _draw_text(img, 20, (bar_h - th) // 2 + 1, title, THEME["text"], scale=title_scale)

    # 右侧合并为无框静谧等宽遥测行：[Fn] · 33°C · 12.0fps
    right_cursor = SCREEN_WIDTH - 12
    segments: List[Tuple[str, RgbColor]] = []
    if fn_hint:
        segments.append((str(fn_hint), THEME["muted"]))
    if telemetry is not None:
        t_txt, t_rgb = str(telemetry[0] or ""), telemetry[1]
        if t_txt:
            # 常温（绿色或偏青）收敛为 muted 保持静谧，仅黄/红预警温度显色
            is_hot = t_rgb[0] >= 210
            segments.append((t_txt, t_rgb if is_hot else THEME["muted"]))
    if fps is not None:
        segments.append((f"{float(fps):4.1f}fps", THEME["muted"]))

    tel_scale = 0.66
    for idx in range(len(segments) - 1, -1, -1):
        seg_txt, seg_col = segments[idx]
        sw, sh = _measure_text(seg_txt, tel_scale)
        if right_cursor - sw < 32 + tw:
            break
        right_cursor -= sw
        _draw_text(img, right_cursor, (bar_h - sh) // 2 + 1, seg_txt, seg_col, scale=tel_scale)
        if idx > 0:
            sep = " · "
            dw, dh = _measure_text(sep, tel_scale)
            if right_cursor - dw > 32 + tw:
                right_cursor -= dw
                _draw_text(img, right_cursor, (bar_h - dh) // 2 + 1, sep, THEME["border"], scale=tel_scale)
    right_cursor -= 10

    # 中间动态状态微标（无刺眼全周框，柔实底，硬上限 max_pills 防顶栏拥堵）
    cursor_x = 30 + tw
    pill_h = min(22, bar_h - 18)
    pill_y = (bar_h - pill_h) // 2
    shown = 0
    for spec in pills or ():
        if shown >= max(1, int(max_pills)):
            break
        txt = str(spec.get("text") or "")
        if not txt:
            continue
        p_scale = float(spec.get("scale", 0.68))
        p_dot = spec.get("dot_rgb")
        est_w, _ = _measure_text(txt, p_scale)
        auto_w = est_w + (10 if p_dot is not None else 0) + 14
        pw = max(40, int(spec.get("w") or auto_w))
        if cursor_x + pw > right_cursor:
            remaining = right_cursor - cursor_x
            if remaining < 44:
                break
            pw = remaining
        raw_fill = spec.get("fill")
        eff_fill = raw_fill if raw_fill is not None else (soft_surface(p_dot, 0.14) if isinstance(p_dot, tuple) else THEME["surface_alt"])  # type: ignore[arg-type]
        raw_fg = spec.get("fg")
        eff_fg = raw_fg if raw_fg is not None else THEME["text"]  # type: ignore[arg-type]
        draw_pill(
            img,
            cursor_x,
            pill_y,
            pw,
            pill_h,
            txt,
            fill=eff_fill,  # type: ignore[arg-type]
            border=None,
            fg=eff_fg,  # type: ignore[arg-type]
            dot_rgb=p_dot,  # type: ignore[arg-type]
            scale=p_scale,
            radius=6,
        )
        cursor_x += pw + 6
        shown += 1


def draw_button(
    img,
    rect: Rect,
    *,
    active: bool = False,
    accent: Optional[RgbColor] = None,
    variant: Optional[str] = None,
    pressed: bool = False,
    scale: Optional[float] = None,
) -> None:
    """绘制精密硬件圆角触控按钮（6 态严格分工：exit 强锁沉静灰、danger_outline 强锁低噪砖红）。"""
    if img is None or not HAS_MAIX:
        return
    acc = THEME["accent"] if accent is None else accent
    eff_variant = variant if variant in BUTTON_VARIANTS else ("active" if active else "secondary")

    radius = min(8, max(6, rect.h // 6))
    border_t = 1
    top_spec: Optional[RgbColor] = None

    if eff_variant == "primary":
        bg_rgb = _blend_rgb(acc, THEME["white"], 0.12 if pressed else 0.0)
        border_rgb = _blend_rgb(acc, THEME["white"], 0.28 if pressed else 0.14)
        fg_rgb = _contrast_text(bg_rgb)
        border_t = 1
        top_spec = _blend_rgb(bg_rgb, THEME["white"], 0.16)
    elif eff_variant == "active":
        bg_rgb = _blend_rgb(THEME["surface_alt"], acc, 0.24 if pressed else 0.14)
        border_rgb = _blend_rgb(THEME["border"], acc, 0.62 if pressed else 0.44)
        fg_rgb = _blend_rgb(THEME["text"], acc, 0.28)
        border_t = 1
        top_spec = _blend_rgb(bg_rgb, THEME["white"], 0.09)
    elif eff_variant == "danger_outline":
        # 彻底无视外部 accent，强锁低噪砖红，仅限急停/撤防/高危操作！
        d_col = _blend_rgb(THEME["danger"], THEME["surface"], 0.12)
        bg_rgb = _blend_rgb(THEME["surface"], d_col, 0.26 if pressed else 0.11)
        border_rgb = _blend_rgb(THEME["border_soft"], d_col, 0.72 if pressed else 0.48)
        fg_rgb = _blend_rgb(d_col, THEME["white"], 0.34)
        border_t = 1
    elif eff_variant == "exit":
        # 全矩阵「退出」键强锁深石墨暗底 + 弱描边 + muted 字，终结七十二变与急停撞车！
        bg_rgb = THEME["surface_alt"] if pressed else THEME["surface"]
        border_rgb = THEME["border"] if pressed else THEME["border_soft"]
        fg_rgb = THEME["text"] if pressed else THEME["muted"]
        border_t = 1
    elif eff_variant == "ghost":
        bg_rgb = THEME["surface_hi"] if pressed else THEME["surface"]
        border_rgb = THEME["border"] if pressed else THEME["border_soft"]
        fg_rgb = THEME["text"] if pressed else THEME["muted"]
        border_t = 1
    else:  # "secondary"
        bg_rgb = THEME["surface_hi"] if pressed else THEME["surface_alt"]
        border_rgb = _blend_rgb(THEME["border"], acc, 0.42) if pressed else THEME["border"]
        fg_rgb = THEME["text"]
        border_t = 1
        top_spec = _blend_rgb(bg_rgb, THEME["white"], 0.07)

    # 按压态轻微内缩 1px 呈现机械键程感
    inset = 1 if (pressed and rect.w > 12 and rect.h > 12) else 0
    bx, by, bw, bh = rect.x + inset, rect.y + inset, rect.w - 2 * inset, rect.h - 2 * inset
    draw_rounded_rect(img, bx, by, bw, bh, radius, fill=bg_rgb, border=border_rgb, border_thickness=border_t)

    # 克制顶部 1px 微光棱（淘汰旧式 Glossy 白条）
    if top_spec is not None and bw > 20:
        img.draw_line(bx + radius, by + 1, bx + bw - radius - 1, by + 1, color=make_color(top_spec), thickness=1)

    # 文本自适应缩放保证绝不撑破按钮
    if scale is None:
        eff_scale = 0.84 if rect.h >= 50 else 0.76
        if len(rect.label) >= 5 and rect.w < 116:
            eff_scale = 0.68
        elif len(rect.label) >= 4 and rect.w < 100:
            eff_scale = 0.72
    else:
        eff_scale = float(scale)

    tw, th = _measure_text(rect.label, eff_scale)
    if tw > bw - 10 and eff_scale > 0.60:
        eff_scale = max(0.60, eff_scale * (bw - 10) / max(1, tw))
        tw, th = _measure_text(rect.label, eff_scale)
    text_x = bx + max(4, (bw - tw) // 2)
    text_y = by + max(3, (bh - th) // 2) + 1
    _draw_text(img, text_x, text_y, rect.label, fg_rgb, scale=eff_scale)


def draw_toast(
    img,
    toast: ToastBanner,
    *,
    now: Optional[float] = None,
    y: int = 54,
    max_w: int = 520,
    center_x: Optional[int] = None,
) -> bool:
    """在屏幕上方或指定水平中心绘制浮层 Toast 胶囊（返回是否绘制；PC 安全 no-op）。"""
    cur = toast.current(now)
    if cur is None:
        return False
    if img is None or not HAS_MAIX:
        return False
    msg, level, ratio = cur
    dot_map = {
        "info": THEME["accent"],
        "ok": THEME["ok"],
        "warn": THEME["warn"],
        "danger": THEME["danger"],
    }
    dot_rgb = dot_map.get(level, THEME["accent"])
    border_rgb = _blend_rgb(THEME["border"], dot_rgb, 0.72)
    scale = 0.74
    tw, _th = _measure_text(msg, scale)
    pw = min(max(132, tw + 44), max_w, SCREEN_WIDTH - 24)
    ph = 30
    cx = (SCREEN_WIDTH // 2) if center_x is None else int(center_x)
    px = max(8, min(SCREEN_WIDTH - pw - 8, cx - pw // 2))
    if tw > pw - 34:
        clipped = wrap_text(msg, max_cols=max(10.0, (pw - 32) / 8.0), max_lines=1)
        line = clipped[0] if clipped else msg
    else:
        line = msg
    draw_pill(
        img,
        px,
        int(y),
        pw,
        ph,
        line,
        fill=THEME["surface"],
        border=border_rgb,
        fg=THEME["text"],
        dot_rgb=dot_rgb,
        scale=scale,
        border_thickness=1,
    )
    # 底部细微消逝进度条
    bar_w = max(0, round((pw - 24) * ratio))
    if bar_w > 2:
        img.draw_line(px + 12, int(y) + ph - 2, px + 12 + bar_w, int(y) + ph - 2, color=make_color(dot_rgb), thickness=1)
    return True


@dataclass(frozen=True)
class TouchEvent:
    """触屏手势事件：`tap`（释放边沿防连点）/ `swipe_left` / `swipe_right` / `long_press`。"""

    kind: str
    x: float
    y: float
    dx: float = 0.0
    dy: float = 0.0


class TouchGestureTracker:
    """带释放边沿防连点、滑动翻页与长按识别的电容触屏手势跟踪器。"""

    def __init__(
        self,
        *,
        swipe_px: float = 64.0,
        long_press_sec: float = 0.65,
        debounce_sec: float = 0.14,
        clock: Callable[[], float] = time.monotonic,
    ) -> None:
        self.swipe_px = max(24.0, float(swipe_px))
        self.long_press_sec = max(0.25, float(long_press_sec))
        self.debounce_sec = max(0.0, float(debounce_sec))
        self._clock = clock
        self._down: bool = False
        self._sx: float = 0.0
        self._sy: float = 0.0
        self._lx: float = 0.0
        self._ly: float = 0.0
        self._down_ts: float = 0.0
        self._long_fired: bool = False
        self._last_tap_ts: float = -1e9

    def update(self, x: float, y: float, pressed: bool, now: Optional[float] = None) -> Optional[TouchEvent]:
        ts = self._clock() if now is None else float(now)
        px, py = float(x), float(y)
        if pressed:
            if not self._down:
                self._down = True
                self._sx = px
                self._sy = py
                self._lx = px
                self._ly = py
                self._down_ts = ts
                self._long_fired = False
                return None
            self._lx = px
            self._ly = py
            dx = px - self._sx
            dy = py - self._sy
            if not self._long_fired and (ts - self._down_ts) >= self.long_press_sec and math.hypot(dx, dy) < 24.0:
                self._long_fired = True
                return TouchEvent(kind="long_press", x=px, y=py, dx=dx, dy=dy)
            return None

        if not self._down:
            return None

        # 释放边沿结算
        self._down = False
        if self._long_fired:
            return None
        dx = self._lx - self._sx
        dy = self._ly - self._sy
        if abs(dx) >= self.swipe_px and abs(dx) >= 1.4 * abs(dy):
            kind = "swipe_right" if dx > 0 else "swipe_left"
            return TouchEvent(kind=kind, x=self._lx, y=self._ly, dx=dx, dy=dy)
        if (ts - self._last_tap_ts) < self.debounce_sec:
            return None
        self._last_tap_ts = ts
        return TouchEvent(kind="tap", x=self._sx, y=self._sy, dx=dx, dy=dy)


class ConfirmCountdown:
    """高危/敏感操作二次确认倒计时控制器（超时自动取消防悬停误点）。"""

    def __init__(self, duration_sec: float = 10.0, *, clock: Callable[[], float] = time.monotonic) -> None:
        self.duration_sec = max(1.0, float(duration_sec))
        self._clock = clock
        self.payload: Optional[Dict[str, str]] = None
        self._deadline: float = 0.0

    @property
    def active(self) -> bool:
        return self.payload is not None

    def arm(self, payload: Dict[str, str], now: Optional[float] = None) -> None:
        cur = self._clock() if now is None else float(now)
        self.payload = dict(payload)
        self._deadline = cur + self.duration_sec

    def clear(self) -> None:
        self.payload = None
        self._deadline = 0.0

    def remaining(self, now: Optional[float] = None) -> float:
        if self.payload is None:
            return 0.0
        cur = self._clock() if now is None else float(now)
        return max(0.0, self._deadline - cur)

    def progress(self, now: Optional[float] = None) -> float:
        return max(0.0, min(1.0, self.remaining(now) / self.duration_sec))

    def check_expired(self, now: Optional[float] = None) -> bool:
        if self.payload is None:
            return False
        cur = self._clock() if now is None else float(now)
        if cur >= self._deadline:
            self.clear()
            return True
        return False


def draw_confirm_banner(
    img,
    y: int,
    title: str,
    reason: str,
    remaining_sec: float,
    total_sec: float,
    *,
    risk: str = "confirm",
    feedback: Optional[TouchFeedback] = None,
) -> List[Rect]:
    """绘制带倒计时进度条的高危/敏感确认横幅并返回按钮命中区域列表。"""
    r_ok = Rect(SCREEN_WIDTH - 170, y + 6, 84, 30, "确认执行", "confirm_exec")
    r_no = Rect(SCREEN_WIDTH - 80, y + 6, 58, 30, "取消", "confirm_cancel")
    if img is None or not HAS_MAIX:
        return [r_ok, r_no]
    col = THEME["danger"] if risk == "blocked" else THEME["warn"]
    box = Rect(10, y, SCREEN_WIDTH - 20, 48)
    draw_rounded_rect(img, box.x, box.y, box.w, box.h, 10, fill=(28, 18, 16), border=col, border_thickness=2)
    rem_i = max(0, int(math.ceil(remaining_sec)))
    line = f"安全确认({rem_i}s)：{title} · {reason}"
    clipped = wrap_text(line, max_cols=31.0, max_lines=1)
    _draw_text(img, box.x + 12, box.y + 9, clipped[0] if clipped else line, col, scale=0.64)
    ratio = (remaining_sec / max(0.1, total_sec)) if total_sec > 0 else 0.0
    draw_progress_bar(img, box.x + 12, box.y + 34, box.w - 196, 6, ratio, track_rgb=(48, 30, 26), fill_rgb=col)
    draw_button(
        img,
        r_ok,
        accent=col,
        variant="primary",
        pressed=bool(feedback and feedback.is_pressed(r_ok.action)),
        scale=0.64,
    )
    draw_button(
        img,
        r_no,
        accent=THEME["muted"],
        variant="ghost",
        pressed=bool(feedback and feedback.is_pressed(r_no.action)),
        scale=0.64,
    )
    return [r_ok, r_no]
