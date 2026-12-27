"""PineSketch 主程序（640×480 白纸即系统：手绘控制器 + 高帧率物理活关卡 + 视线唇动 ASD）。

性能与视觉精修要点：
1. 静态 DEMO 纸缓存 `warped_bgr` / `ink_mask` / `maix.image` 与预缩放底图（仅首次或重置时计算一次）；
2. 真实白纸检测内部降采样至 `320×240` 并按 `UI: 0.15s / SANDBOX: 0.20s` 节流刷新；
3. 预计算 `surface_segments` 线段合并列表，彻底消除每帧 `96×72` 双重遍历；
4. 447 MiB OS RAM 保护：按模式按需加载/卸载 NPU 模型并 `gc.collect()`；
5. 全量使用 MaixPy 原生 `sourcehansans` 字体 + `pinecore.ui` 设计系统，零板端 Pillow。
"""

from __future__ import annotations

import argparse
import gc
import math
import sys
import threading
import time
from collections import deque
from dataclasses import dataclass
from enum import Enum
from pathlib import Path
from typing import Any, Deque, List, Optional, Tuple

import numpy as np

try:
    import cv2  # type: ignore

    HAS_CV2 = True
except Exception:  # pragma: no cover
    cv2 = None  # type: ignore
    HAS_CV2 = False

_APP_DIR = Path(__file__).resolve().parent
_CANDIDATE_ROOT = _APP_DIR.parent.parent
if str(_CANDIDATE_ROOT) not in sys.path and (_CANDIDATE_ROOT / "pinecore").is_dir():
    sys.path.insert(0, str(_CANDIDATE_ROOT))
if str(_APP_DIR) not in sys.path:
    sys.path.insert(0, str(_APP_DIR))

from pinecore.config import MODEL_PATHS, load_config  # noqa: E402
from pinecore.hardware import (  # noqa: E402
    BusyLock,
    FillLight,
    HAS_MAIX,
    ImuTracker,
    KEY_FN_CODE,
    SideKeyWatcher,
)
from pinecore.hid_bridge import HidBridge  # noqa: E402
from pinecore.lx04_bridge import Lx04BridgeClient  # noqa: E402
from pinecore.map_client import MapClient  # noqa: E402
from pinecore.mijia_bridge import MijiaBridge  # noqa: E402
from pinecore.ui import (  # noqa: E402
    APP_ACCENTS,
    FpsMeter,
    Rect,
    SCREEN_HEIGHT,
    SCREEN_WIDTH,
    THEME,
    ToastBanner,
    TouchFeedback,
    compute_contain_rect,
    draw_button,
    draw_pill,
    draw_progress_bar,
    draw_rounded_rect,
    draw_toast,
    draw_top_bar,
    draw_viewfinder_corners,
    hit_test,
    layout_bottom_bar,
    load_board_font,
    make_color,
    wrap_text,
)

if __package__:
    from .gaze_asd import GazeAsdGate, GazeAsdState
    from .paper_tracker import PaperTracker, PaperTransform, load_demo_canvas
    from .physics_sandbox import PhysicsWorld, compute_surface_segments, extract_collision_grid
    from .ui_compiler import (
        ActionSpec,
        HoverTriggerController,
        PaperControl,
        UiCompiler,
        build_demo_controls,
        build_mijia_demo_controls,
        extract_index_fingertip_2d,
    )
else:  # pragma: no cover - MaixApp 独立脚本启动路径
    from gaze_asd import GazeAsdGate, GazeAsdState  # type: ignore
    from paper_tracker import PaperTracker, PaperTransform, load_demo_canvas  # type: ignore
    from physics_sandbox import PhysicsWorld, compute_surface_segments, extract_collision_grid  # type: ignore
    from ui_compiler import (  # type: ignore
        ActionSpec,
        HoverTriggerController,
        PaperControl,
        UiCompiler,
        build_demo_controls,
        build_mijia_demo_controls,
        extract_index_fingertip_2d,
    )


SKETCH_ACCENT = APP_ACCENTS["pinesketch"]
VIEW_RECT = Rect(x=0, y=44, w=640, h=304)
INFO_RECT = Rect(x=10, y=354, w=620, h=50)
OPTIONAL_FACE_DET_PATH = "/root/models/yolov8n_face.mud"

UI_DETECT_INTERVAL_SEC = 0.15
SANDBOX_DETECT_INTERVAL_SEC = 0.20


@dataclass
class DemoPaperCache:
    """静态 DEMO 白纸预计算缓存（避免每帧重复检测/透视变换/格式转换/缩放）。"""

    transform: PaperTransform
    warped_bgr: np.ndarray
    ink_mask: np.ndarray
    maix_img: Any = None
    resized_view_img: Any = None
    build_count: int = 1


class SketchMode(str, Enum):
    UI = "ui"
    SANDBOX = "sandbox"
    GAZE = "gaze"

    @property
    def label(self) -> str:
        return {
            SketchMode.UI: "手绘遥控",
            SketchMode.SANDBOX: "物理关卡",
            SketchMode.GAZE: "视线唇动",
        }[self]


def build_ui_buttons() -> List[Rect]:
    return layout_bottom_bar(
        [
            ("遥控", "mode_ui"),
            ("关卡", "mode_sandbox"),
            ("视线", "mode_gaze"),
            ("重编译", "recompile"),
            ("示范纸", "toggle_demo"),
            ("退出", "quit"),
        ],
        width=SCREEN_WIDTH,
        height=SCREEN_HEIGHT,
        bar_height=58,
        margin=10,
        gap=6,
    )


def _safe_text(canvas, x: int, y: int, text: str, rgb: Tuple[int, int, int], *, scale: float = 0.78) -> None:
    if canvas is None or not HAS_MAIX:
        return
    clean = str(text or "")
    if not clean:
        return
    canvas.draw_string(int(x), int(y), clean, color=make_color(rgb), scale=scale)


def _first_line(text: str, max_cols: float) -> str:
    lines = wrap_text(text, max_cols=max_cols, max_lines=1)
    return lines[0] if lines else ""


def format_compile_source_label(compile_source: str) -> str:
    """将编译器来源枚举映射为简短中文徽标，避免顶栏英文截断。"""
    src_map = {
        "offline_contours": "离线识别",
        "offline_contour": "离线识别",
        "offline": "离线识别",
        "vlm": "VLM编译",
        "demo": "内置示范",
    }
    return src_map.get(compile_source, compile_source or "就绪")


def initial_status_for_mode(mode: SketchMode) -> str:
    if mode == SketchMode.SANDBOX:
        return "物理关卡就绪 · 倾斜机身可改重力方向"
    if mode == SketchMode.GAZE:
        return "视线+唇动 ASD 零唤醒词护盾就绪"
    return "就绪 · 可对准白纸或点击「示范纸」体验"


def _bgr_to_maix_image(bgr: np.ndarray):
    if not HAS_MAIX or bgr is None:
        return None
    from maix import image  # type: ignore

    try:
        if hasattr(image, "cv2image"):
            return image.cv2image(bgr, bgr=True, copy=True)
        h, w = bgr.shape[:2]
        rgb = bgr[:, :, ::-1].copy()
        return image.from_bytes(w, h, image.Format.FMT_RGB888, rgb.tobytes())
    except Exception:
        return None


def _maix_image_to_bgr(cam_img) -> Optional[np.ndarray]:
    if cam_img is None or not HAS_CV2:
        return None
    from maix import image  # type: ignore

    try:
        if hasattr(image, "image2cv"):
            arr = image.image2cv(cam_img, ensure_bgr=True, copy=True)
            if arr is not None:
                return arr
    except Exception:
        pass
    try:
        jpg = cam_img.to_jpeg(quality=80).to_bytes()
        buf = np.frombuffer(jpg, dtype=np.uint8)
        return cv2.imdecode(buf, cv2.IMREAD_COLOR)
    except Exception:
        return None


def _draw_mecha_runner(
    canvas,
    px: int,
    py: int,
    prx: int,
    pry: int,
    *,
    facing: int,
    grounded: bool,
    vx: float,
    now_ts: float,
) -> None:
    """绘制带护目镜/躯干/天线灯/摆腿的像素机甲小人（纯原生矢量）。"""
    body_w = max(10, prx * 2 + 2)
    body_h = max(12, pry + 4)
    bx = px - body_w // 2
    by = py - pry + 2

    # 摆动双腿
    stride = round(math.sin(now_ts * 16.0) * 4.0) if (grounded and abs(vx) > 2.0) else (3 if not grounded else 0)
    leg_col = make_color((16, 185, 129))
    canvas.draw_line(px - 3, by + body_h - 1, px - 3 - stride, py + pry + 2, color=leg_col, thickness=3)
    canvas.draw_line(px + 3, by + body_h - 1, px + 3 + stride, py + pry + 2, color=leg_col, thickness=3)

    # 圆角装甲躯干
    draw_rounded_rect(canvas, bx, by, body_w, body_h, 3, fill=SKETCH_ACCENT, border=(15, 23, 42), border_thickness=1)
    # 胸口能量核
    canvas.draw_circle(px, by + body_h // 2 + 1, 2, color=make_color(THEME["warn"]), thickness=-1)

    # 机甲头部与发光护目镜
    head_w = body_w + 2
    head_h = 9
    hx = px - head_w // 2
    hy = by - head_h + 1
    draw_rounded_rect(canvas, hx, hy, head_w, head_h, 3, fill=(226, 232, 240), border=(15, 23, 42), border_thickness=1)
    visor_x = (px - 1) if facing >= 0 else (hx + 2)
    draw_rounded_rect(canvas, visor_x, hy + 2, max(4, head_w // 2), 4, 2, fill=(14, 165, 233))
    # 顶置信号天线小灯
    canvas.draw_line(px, hy, px, hy - 5, color=make_color(THEME["muted"]), thickness=1)
    canvas.draw_circle(px, hy - 6, 2, color=make_color(THEME["warn"] if not grounded else SKETCH_ACCENT), thickness=-1)


def _draw_goal_star(canvas, gx: int, gy: int, img_rect: Rect, now_ts: float) -> None:
    """绘制呼吸双环 GOAL 星标。"""
    pulse = math.sin(now_ts * 4.2)
    outer_r = 12 + round(pulse * 2.5)
    inner_r = 6
    canvas.draw_circle(gx, gy, outer_r, color=make_color(THEME["warn"]), thickness=2)
    canvas.draw_circle(gx, gy, outer_r + 5, color=make_color(SKETCH_ACCENT), thickness=1)
    canvas.draw_circle(gx, gy, inner_r, color=make_color(THEME["ok"]), thickness=-1)
    # 十字星芒
    ray = outer_r + 4
    canvas.draw_line(gx - ray, gy, gx - inner_r - 2, gy, color=make_color(THEME["warn"]), thickness=1)
    canvas.draw_line(gx + inner_r + 2, gy, gx + ray, gy, color=make_color(THEME["warn"]), thickness=1)
    canvas.draw_line(gx, gy - ray, gx, gy - inner_r - 2, color=make_color(THEME["warn"]), thickness=1)
    canvas.draw_line(gx, gy + inner_r + 2, gx, gy + ray, color=make_color(THEME["warn"]), thickness=1)
    draw_pill(
        canvas,
        max(img_rect.x + 2, min(img_rect.x2 - 48, gx - 23)),
        max(img_rect.y + 2, gy - 38),
        46,
        18,
        "GOAL",
        fill=THEME["surface"],
        border=THEME["warn"],
        fg=THEME["warn"],
        scale=0.58,
    )


def render_sketch_frame(
    canvas,
    bg_img,
    mode: SketchMode,
    controls: List[PaperControl],
    hover_ctrl: HoverTriggerController,
    world: Optional[PhysicsWorld],
    gaze_state: Optional[GazeAsdState],
    buttons: List[Rect],
    *,
    finger_canvas_xy: Optional[Tuple[float, float]],
    is_demo_paper: bool,
    status_text: str,
    ink_pending: bool,
    compile_source: str,
    fps: float,
    now_ts: float,
    roll_deg: float,
    bg_is_preresized: bool = False,
    surface_segments: Optional[List[Tuple[int, int, int]]] = None,
    player_trail: Optional[Sequence_or_Deque] = None,
    lip_history: Optional[Sequence_or_Deque] = None,
    feedback: Optional[TouchFeedback] = None,
    toast: Optional[ToastBanner] = None,
) -> None:
    """绘制 640×480 PineSketch 高性能产品级 HUD（零 Pillow、零双循环瓶颈）。"""
    if canvas is None or not HAS_MAIX:
        return
    from maix import image  # type: ignore

    canvas.draw_rect(0, 0, SCREEN_WIDTH, SCREEN_HEIGHT, color=make_color(THEME["bg"]), thickness=-1)

    # 顶栏：薄荷绿竖标 + 模式胶囊 + DEMO纸/来源 + FPS
    pills: List[dict[str, object]] = [
        {
            "text": mode.label,
            "fill": THEME["surface_alt"],
            "border": SKETCH_ACCENT,
            "fg": SKETCH_ACCENT,
            "scale": 0.70,
        }
    ]
    if is_demo_paper:
        pills.append(
            {
                "text": "DEMO纸",
                "fill": THEME["warn"],
                "border": THEME["warn"],
                "fg": (10, 13, 18),
                "scale": 0.66,
            }
        )
    if mode == SketchMode.GAZE and gaze_state is not None:
        v_col = SKETCH_ACCENT if gaze_state.voice_active else THEME["muted"]
        pills.append(
            {
                "text": "麦已激活" if gaze_state.voice_active else "静音守护",
                "fill": THEME["surface_alt"],
                "border": v_col,
                "fg": v_col,
                "dot_rgb": v_col,
                "scale": 0.68,
            }
        )
    elif ink_pending:
        pills.append(
            {
                "text": "新墨待稳",
                "fill": THEME["warn"],
                "border": THEME["warn"],
                "fg": (10, 13, 18),
                "scale": 0.68,
            }
        )
    else:
        src_lbl = "已建图" if (mode == SketchMode.SANDBOX and world is not None) else format_compile_source_label(compile_source)
        pills.append(
            {
                "text": _first_line(src_lbl, 9.5),
                "fill": THEME["surface_alt"],
                "border": SKETCH_ACCENT if (mode == SketchMode.SANDBOX and world is not None) else THEME["border"],
                "fg": SKETCH_ACCENT if (mode == SketchMode.SANDBOX and world is not None) else THEME["text"],
                "scale": 0.68,
            }
        )
    draw_top_bar(
        canvas,
        "PineSketch",
        accent=SKETCH_ACCENT,
        pills=pills,
        fps=fps,
        height=44,
    )

    # 主视窗：严格 FIT_CONTAIN 子矩形对齐
    canvas.draw_rect(VIEW_RECT.x, VIEW_RECT.y, VIEW_RECT.w, VIEW_RECT.h, color=make_color(THEME["black"]), thickness=-1)
    src_w = bg_img.width() if (bg_img is not None and hasattr(bg_img, "width")) else 640
    src_h = bg_img.height() if (bg_img is not None and hasattr(bg_img, "height")) else 480
    img_rect = compute_contain_rect(src_w, src_h, VIEW_RECT) if not bg_is_preresized else Rect(
        x=VIEW_RECT.x + (VIEW_RECT.w - src_w) // 2,
        y=VIEW_RECT.y + (VIEW_RECT.h - src_h) // 2,
        w=src_w,
        h=src_h,
    )
    if bg_img is not None:
        if bg_is_preresized:
            canvas.draw_image(img_rect.x, img_rect.y, bg_img)
        else:
            resized = bg_img.resize(VIEW_RECT.w, VIEW_RECT.h, fit=image.Fit.FIT_CONTAIN)
            canvas.draw_image(VIEW_RECT.x, VIEW_RECT.y, resized)
    if mode in (SketchMode.UI, SketchMode.SANDBOX):
        canvas.draw_rect(img_rect.x, img_rect.y, img_rect.w, img_rect.h, color=make_color(THEME["border_soft"]), thickness=1)
        draw_viewfinder_corners(canvas, img_rect.x, img_rect.y, img_rect.w, img_rect.h, color=SKETCH_ACCENT, length=14, thickness=1, inset=3)

    def _c2v(u: float, v: float) -> Tuple[int, int]:
        return (
            img_rect.x + round(u / 640.0 * img_rect.w),
            img_rect.y + round(v / 480.0 * img_rect.h),
        )

    if mode == SketchMode.UI:
        for ctrl in controls:
            x1, y1 = _c2v(ctrl.bbox[0], ctrl.bbox[1])
            x2, y2 = _c2v(ctrl.bbox[2], ctrl.bbox[3])
            bw = max(10, x2 - x1)
            bh = max(10, y2 - y1)
            is_hover = hover_ctrl.last_hovered_id == ctrl.control_id
            box_col = SKETCH_ACCENT if is_hover else THEME["accent"]
            draw_rounded_rect(canvas, x1, y1, bw, bh, 6, border=box_col, border_thickness=3 if is_hover else 2)
            # 顶部圆角标签胶囊
            pill_w = max(54, min(bw, 108))
            draw_pill(
                canvas,
                x1,
                max(img_rect.y + 2, y1 - 22),
                pill_w,
                20,
                _first_line(ctrl.label, 9.0),
                fill=box_col if is_hover else THEME["surface"],
                border=box_col,
                fg=(10, 13, 18) if is_hover else THEME["text"],
                dot_rgb=(10, 13, 18) if is_hover else box_col,
                scale=0.62,
            )
            # 悬停圆角充能进度条
            if is_hover and hover_ctrl.active_progress > 0.02:
                draw_progress_bar(
                    canvas,
                    x1 + 4,
                    y2 - 10,
                    max(8, bw - 8),
                    7,
                    hover_ctrl.active_progress,
                    track_rgb=THEME["surface"],
                    fill_rgb=SKETCH_ACCENT,
                    border_rgb=THEME["border"],
                )

        if finger_canvas_xy is not None:
            fx, fy = _c2v(finger_canvas_xy[0], finger_canvas_xy[1])
            canvas.draw_circle(fx, fy, 11, color=make_color(SKETCH_ACCENT), thickness=2)
            canvas.draw_circle(fx, fy, 3, color=make_color(THEME["warn"]), thickness=-1)

        # 多层同心扩散涟漪
        for rip in hover_ctrl.ripples:
            prog = rip.progress(now_ts)
            rx, ry = _c2v(rip.u, rip.v)
            canvas.draw_circle(rx, ry, max(6, round(10 + 38 * prog)), color=make_color(SKETCH_ACCENT), thickness=2)
            if prog > 0.2:
                canvas.draw_circle(rx, ry, max(4, round(6 + 22 * prog)), color=make_color(THEME["accent"]), thickness=1)

    elif mode == SketchMode.SANDBOX and world is not None:
        sx = img_rect.w / max(1, world.grid_w)
        sy = img_rect.h / max(1, world.grid_h)

        # 直接绘制预计算线段列表（零 96×72 双重遍历）；DEMO 复合纸仅高亮下方游玩关卡区
        segs = surface_segments if surface_segments is not None else compute_surface_segments(world.grid)
        surf_col = make_color(SKETCH_ACCENT)
        for r, c_start, c_end in segs:
            if is_demo_paper and not (35 <= r <= 65):
                continue
            lx1 = img_rect.x + round(c_start * sx)
            lx2 = img_rect.x + round(c_end * sx)
            ly = img_rect.y + round(r * sy)
            canvas.draw_line(lx1, ly, max(lx1 + 1, lx2), ly, color=surf_col, thickness=2)

        # 呼吸双环 GOAL 星标
        gx = img_rect.x + round(world.goal_xy[0] * sx)
        gy = img_rect.y + round(world.goal_xy[1] * sy)
        _draw_goal_star(canvas, gx, gy, img_rect, now_ts)

        # 跳跃/奔跑尾迹粒子
        if player_trail:
            trail_list = list(player_trail)
            n_t = len(trail_list)
            for idx, (tx_g, ty_g) in enumerate(trail_list):
                tx_v = img_rect.x + round(tx_g * sx)
                ty_v = img_rect.y + round(ty_g * sy)
                r_dot = max(1, 1 + round(2.5 * (idx + 1) / max(1, n_t)))
                col_t = SKETCH_ACCENT if idx >= n_t // 2 else THEME["accent"]
                canvas.draw_circle(tx_v, ty_v, r_dot, color=make_color(col_t), thickness=-1)

        # 像素机甲小人
        px = img_rect.x + round(world.player.x * sx)
        py = img_rect.y + round(world.player.y * sy)
        prx = max(5, round(world.config.player_radius_x * sx))
        pry = max(8, round(world.config.player_radius_y * sy))
        _draw_mecha_runner(
            canvas,
            px,
            py,
            prx,
            pry,
            facing=world.player.facing,
            grounded=world.player.grounded,
            vx=world.player.vx,
            now_ts=now_ts,
        )

        # 左侧圆角重力罗盘卡
        left_w = max(92, img_rect.x - 12)
        draw_rounded_rect(canvas, 6, VIEW_RECT.y + 10, left_w, 162, 10, fill=THEME["surface"], border=THEME["border"], border_thickness=1)
        _safe_text(canvas, 14, VIEW_RECT.y + 18, "重力罗盘", THEME["muted"], scale=0.60)
        gcx = 6 + left_w // 2
        gcy = VIEW_RECT.y + 62
        g_norm = max(1e-3, (world.gx * world.gx + world.gy * world.gy) ** 0.5)
        gdx = round(world.gx / g_norm * 22)
        gdy = round(world.gy / g_norm * 22)
        canvas.draw_circle(gcx, gcy, 27, color=make_color(THEME["border"]), thickness=1)
        canvas.draw_line(gcx - 27, gcy, gcx - 22, gcy, color=make_color(THEME["muted"]), thickness=1)
        canvas.draw_line(gcx + 22, gcy, gcx + 27, gcy, color=make_color(THEME["muted"]), thickness=1)
        canvas.draw_line(gcx, gcy - 27, gcx, gcy - 22, color=make_color(THEME["muted"]), thickness=1)
        canvas.draw_line(gcx, gcy + 22, gcx, gcy + 27, color=make_color(THEME["muted"]), thickness=1)
        canvas.draw_line(gcx, gcy, gcx + gdx, gcy + gdy, color=make_color(THEME["warn"]), thickness=3)
        canvas.draw_circle(gcx + gdx, gcy + gdy, 3, color=make_color(SKETCH_ACCENT), thickness=-1)
        _safe_text(canvas, 14, VIEW_RECT.y + 98, f"倾 {roll_deg:+.1f}°", THEME["accent"], scale=0.64)
        draw_pill(canvas, 12, VIEW_RECT.y + 118, left_w - 12, 20, f"通关 {world.player.goals_reached}", fill=THEME["surface_alt"], border=SKETCH_ACCENT, fg=SKETCH_ACCENT, scale=0.60)
        draw_pill(canvas, 12, VIEW_RECT.y + 144, left_w - 12, 20, f"重生 {world.player.respawns}", fill=THEME["surface_alt"], border=THEME["border"], fg=THEME["muted"], scale=0.60)

    elif mode == SketchMode.GAZE and gaze_state is not None:
        ring_col = SKETCH_ACCENT if gaze_state.voice_active else (THEME["warn"] if gaze_state.looking_at_cam else THEME["muted"])
        cx = VIEW_RECT.x + VIEW_RECT.w // 2
        cy = VIEW_RECT.y + 98
        # 双层刻度雷达圆环（留足与下方仪表卡的呼吸间距）
        canvas.draw_circle(cx, cy, 74, color=make_color(THEME["border"]), thickness=1)
        canvas.draw_circle(cx, cy, 62, color=make_color(ring_col), thickness=3)
        for i in range(16):
            ang = i * (math.pi / 8.0)
            r0 = 65 if i % 4 == 0 else 68
            r1 = 76 if i % 4 == 0 else 73
            canvas.draw_line(
                cx + round(r0 * math.cos(ang)),
                cy + round(r0 * math.sin(ang)),
                cx + round(r1 * math.cos(ang)),
                cy + round(r1 * math.sin(ang)),
                color=make_color(ring_col if i % 4 == 0 else THEME["border"]),
                thickness=2 if i % 4 == 0 else 1,
            )
        center_txt = "已开口注视" if gaze_state.voice_active else ("正视静音" if gaze_state.looking_at_cam else "未注视保护")
        draw_pill(canvas, cx - 62, cy - 14, 124, 28, center_txt, fill=THEME["surface"], border=ring_col, fg=ring_col, dot_rgb=ring_col, scale=0.72)

        # 下方圆角仪表卡 + 动态唇动能量柱状电平条（含深灰背景满槽与阈值红线）
        card_x, card_y, card_w, card_h = 18, VIEW_RECT.y + 200, VIEW_RECT.w - 36, 94
        draw_rounded_rect(canvas, card_x, card_y, card_w, card_h, 10, fill=THEME["surface"], border=ring_col, border_thickness=1)
        _safe_text(
            canvas,
            card_x + 14,
            card_y + 8,
            f"Yaw {gaze_state.yaw_deg:+.1f}°  ·  Pitch {gaze_state.pitch_deg:+.1f}°  ·  唇开合 {gaze_state.lip_opening:.2f}  ·  方差 {gaze_state.lip_variance:.4f}",
            THEME["text"],
            scale=0.66,
        )
        # 唇动能量柱状电平条（16 格，含满高背景槽）
        meter_x = card_x + 14
        meter_y = card_y + 34
        meter_w = 256
        meter_h = 28
        bars = 16
        bw_bar = max(6, (meter_w - (bars - 1) * 4) // bars)
        hist = list(lip_history) if lip_history else []
        for idx in range(bars):
            bx_bar = meter_x + idx * (bw_bar + 4)
            draw_rounded_rect(canvas, bx_bar, meter_y, bw_bar, meter_h, 2, fill=THEME["surface_alt"])
            val = hist[-bars + idx] if idx >= bars - len(hist) else gaze_state.lip_opening * 0.5
            norm = max(0.08, min(1.0, float(val) / 0.16))
            bh_bar = max(3, round(norm * meter_h))
            bar_col = SKETCH_ACCENT if norm >= 0.42 else (THEME["warn"] if norm >= 0.25 else THEME["border"])
            draw_rounded_rect(
                canvas,
                bx_bar,
                meter_y + meter_h - bh_bar,
                bw_bar,
                bh_bar,
                2,
                fill=bar_col,
            )
        # 阈值参考线穿越柱槽 + 小字刻度
        thr_y = meter_y + meter_h - round(0.42 * meter_h)
        canvas.draw_line(meter_x - 3, thr_y, meter_x + meter_w + 2, thr_y, color=make_color(THEME["danger"]), thickness=1)
        _safe_text(canvas, meter_x + meter_w + 8, thr_y - 7, "阈值", THEME["danger"], scale=0.56)
        _safe_text(canvas, meter_x + meter_w + 48, meter_y + 6, _first_line(gaze_state.reason, 22), ring_col, scale=0.68)
        _safe_text(canvas, card_x + 14, card_y + 70, "唇动能量电平（红线为开口活跃阈值）", THEME["muted"], scale=0.60)

    # 圆角信息条
    draw_rounded_rect(canvas, INFO_RECT.x, INFO_RECT.y, INFO_RECT.w, INFO_RECT.h, 9, fill=THEME["surface"], border=THEME["border_soft"], border_thickness=1)
    canvas.draw_circle(INFO_RECT.x + 16, INFO_RECT.y + 15, 4, color=make_color(SKETCH_ACCENT), thickness=-1)
    _safe_text(canvas, INFO_RECT.x + 28, INFO_RECT.y + 5, _first_line(status_text, 40), THEME["text"], scale=0.76)
    _safe_text(
        canvas,
        INFO_RECT.x + 28,
        INFO_RECT.y + 27,
        f"白纸即系统  ·  已触发 {len(hover_ctrl.trigger_log)} 次  ·  模式切换自动回收模型内存",
        THEME["muted"],
        scale=0.65,
    )

    # 底排模式按钮
    active_action = {SketchMode.UI: "mode_ui", SketchMode.SANDBOX: "mode_sandbox", SketchMode.GAZE: "mode_gaze"}[mode]
    for btn in buttons:
        is_pressed = bool(feedback and feedback.is_pressed(btn.action, now_ts))
        if btn.action == "quit":
            draw_button(canvas, btn, variant="danger_outline", accent=THEME["danger"], pressed=is_pressed)
        elif btn.action == "toggle_demo":
            draw_button(
                canvas,
                btn,
                variant="active" if is_demo_paper else "secondary",
                accent=THEME["warn"],
                pressed=is_pressed,
            )
        elif btn.action == active_action:
            draw_button(canvas, btn, variant="active", accent=SKETCH_ACCENT, pressed=is_pressed)
        else:
            draw_button(canvas, btn, variant="secondary", accent=SKETCH_ACCENT, pressed=is_pressed)

    if toast is not None:
        # UI 模式把 Toast 放在底部留白带，避免遮挡上方 4 个手绘控件框的蓝色标题胶囊
        toast_y = 310 if mode == SketchMode.UI else 54
        draw_toast(canvas, toast, now=now_ts, y=toast_y)


# 类型别名（保持 Python 3.9+ 运行时兼容）
Sequence_or_Deque = Any


class PineSketchApp:
    """PineSketch 运行期控制器（严格按模式加载/释放 NPU 模型 + 静态缓存提速）。"""

    def __init__(
        self,
        *,
        mode: SketchMode = SketchMode.UI,
        dry_run: bool = False,
        demo_paper: bool = False,
        demo_preset: str = "office",
        smoke_sec: float = 0.0,
        save_frame: str = "",
    ) -> None:
        self.cfg = load_config()
        self.mode = mode
        self.dry_run = bool(dry_run)
        self.demo_preset = "mijia" if str(demo_preset).lower() == "mijia" else "office"
        self.use_demo_paper = bool(demo_paper or self.demo_preset == "mijia")
        self.smoke_sec = max(0.0, float(smoke_sec))
        self.save_frame = save_frame.strip()

        self.tracker = PaperTracker(canvas_w=640, canvas_h=480, settle_ms=600.0)
        self.map_client = MapClient(self.cfg, timeout_sec=18.0) if (self.cfg.has_map_key and not self.dry_run) else None
        self.compiler = UiCompiler(self.map_client)
        self.hid = HidBridge(dry_run=self.dry_run)
        self.lx04 = Lx04BridgeClient.from_config(self.cfg, dry_run=self.dry_run)
        self.mijia = MijiaBridge.from_config(self.cfg, auto_load_session=not self.dry_run)
        self.hover = HoverTriggerController(hover_ms=350.0, cooldown_sec=0.85, executor=self._execute_action)
        self.gaze_gate = GazeAsdGate()
        self.buttons = build_ui_buttons()
        self.feedback = TouchFeedback(0.18)
        self.toast = ToastBanner(1.8)

        self.controls: List[PaperControl] = []
        self.compile_source = ""
        self.world: Optional[PhysicsWorld] = None
        self._surface_segments: List[Tuple[int, int, int]] = []
        self._player_trail: Deque[Tuple[float, float]] = deque(maxlen=10)
        self._lip_history: Deque[float] = deque(maxlen=16)
        self._last_goals = 0
        self._last_gaze: Optional[GazeAsdState] = None
        self._demo_bgr: Optional[np.ndarray] = load_demo_canvas()
        self._demo_cache: Optional[DemoPaperCache] = None
        self._live_tf: Optional[PaperTransform] = None
        self._live_warped: Optional[np.ndarray] = None
        self._live_ink: Optional[np.ndarray] = None
        self._live_bg_img: Any = None
        self._live_ink_pending = False
        self._last_detect_ts = -1e9
        self._last_sandbox_sync_ts = -1e9
        self._status = initial_status_for_mode(self.mode)
        self._running = True
        self._compile_lock = threading.Lock()
        self._light_lock = threading.Lock()
        self._action_lock = threading.Lock()

        self._cam = None
        self._disp = None
        self._ts = None
        self._imu: Optional[ImuTracker] = None
        self._key_watcher = SideKeyWatcher()
        self._light = FillLight()
        self._hand_model = None
        self._face_det_model = None
        self._pose_model = None
        self._face_lm_model = None

    def _get_or_build_demo_cache(self, now: float) -> Optional[DemoPaperCache]:
        """缓存静态示范白纸的透视矫正、墨迹掩码与预缩放 `maix.image`（仅计算一次）。"""
        if self._demo_cache is not None:
            return self._demo_cache
        if self._demo_bgr is None:
            return None
        tf, warped, ink_mask, _ev = self.tracker.process_frame(
            self._demo_bgr,
            now,
            is_demo=True,
            fallback_full_frame=True,
        )
        if tf is None or warped is None or ink_mask is None:
            return None
        maix_img = _bgr_to_maix_image(warped)
        resized_view = None
        if maix_img is not None and HAS_MAIX:
            try:
                from maix import image  # type: ignore

                target = compute_contain_rect(640, 480, VIEW_RECT)
                resized_view = maix_img.resize(target.w, target.h, fit=image.Fit.FIT_CONTAIN)
            except Exception:
                resized_view = None
        self._demo_cache = DemoPaperCache(
            transform=tf,
            warped_bgr=warped,
            ink_mask=ink_mask,
            maix_img=maix_img,
            resized_view_img=resized_view,
            build_count=1,
        )
        return self._demo_cache

    def _reset_demo_cache(self) -> None:
        self._demo_cache = None
        self.tracker.ink_tracker.reset()

    def _pulse_light_async(self) -> None:
        if self.dry_run or not self._light_lock.acquire(blocking=False):
            return

        def _worker() -> None:
            try:
                self._light.pulse(duty=75.0, duration_sec=0.1)
            except Exception:
                try:
                    self._light.off()
                except Exception:
                    pass
            finally:
                self._light_lock.release()

        threading.Thread(target=_worker, daemon=True, name="pinesketch-b25").start()

    def _execute_action(self, spec: ActionSpec) -> bool:
        self._pulse_light_async()
        self._status = f"执行: {spec.label} ({spec.action_id})"
        self.toast.show(f"已触发: {spec.label}", "ok")
        if self.dry_run:
            if spec.target == "hid":
                try:
                    self.hid.tap_combo(spec.modifiers, spec.keycode, sleep_fn=lambda _s: None)
                    return True
                except Exception:
                    return False
            if spec.target == "lx04":
                if spec.lx04_action == "tts":
                    return self.lx04.send_tts(spec.lx04_text or "白纸遥控器已触发", force=True)
                return self.lx04.send_action(spec.lx04_action, {"source": "pinesketch"}, force=True)
            if spec.target == "mijia":
                res = self.mijia.execute_safe_shortcut(spec.mijia_shortcut, source="pinesketch")
                self._status = res.message
                self.toast.show(res.message, "ok" if res.ok else "warn")
                return res.ok
            return False

        if not self._action_lock.acquire(blocking=False):
            return False

        def _worker() -> None:
            try:
                if spec.target == "hid":
                    self.hid.tap_combo(spec.modifiers, spec.keycode, sleep_fn=time.sleep)
                elif spec.target == "lx04":
                    if spec.lx04_action == "tts":
                        self.lx04.send_tts(spec.lx04_text or "白纸遥控器已触发", force=True)
                    else:
                        self.lx04.send_action(spec.lx04_action, {"source": "pinesketch"}, force=True)
                elif spec.target == "mijia":
                    res = self.mijia.execute_safe_shortcut(spec.mijia_shortcut, source="pinesketch")
                    self._status = res.message
                    self.toast.show(res.message, "ok" if res.ok else "warn")
            except Exception:
                pass
            finally:
                self._action_lock.release()

        threading.Thread(target=_worker, daemon=True, name="pinesketch-exec").start()
        return True

    def _release_models(self) -> None:
        self._hand_model = None
        self._face_det_model = None
        self._pose_model = None
        self._face_lm_model = None
        gc.collect()

    def _sync_models_for_mode(self) -> None:
        if not HAS_MAIX or self.dry_run:
            return
        from maix import nn  # type: ignore

        if self.mode == SketchMode.UI:
            self._face_det_model = None
            self._pose_model = None
            self._face_lm_model = None
            gc.collect()
            if self._hand_model is None:
                p = MODEL_PATHS["hand_landmarks"]
                if Path(p).is_file():
                    try:
                        self._hand_model = nn.HandLandmarks(model=p)
                    except Exception:
                        self._hand_model = None
        elif self.mode == SketchMode.SANDBOX:
            self._release_models()
        elif self.mode == SketchMode.GAZE:
            self._hand_model = None
            gc.collect()
            if self._face_lm_model is None:
                p = MODEL_PATHS["face_landmarks"]
                if Path(p).is_file():
                    try:
                        self._face_lm_model = nn.FaceLandmarks(model=p)
                    except Exception:
                        self._face_lm_model = None
            if self._face_det_model is None and Path(OPTIONAL_FACE_DET_PATH).is_file():
                try:
                    self._face_det_model = nn.YOLOv8(model=OPTIONAL_FACE_DET_PATH, dual_buff=False)
                except Exception:
                    self._face_det_model = None
            if self._face_det_model is None and self._pose_model is None:
                pose_p = MODEL_PATHS["yolo11n_pose"]
                if Path(pose_p).is_file():
                    try:
                        self._pose_model = nn.YOLO11(model=pose_p, dual_buff=True)
                    except Exception:
                        self._pose_model = None

    def _compile_async(self, warped_bgr: np.ndarray, *, use_vlm: bool = True) -> None:
        if not self._compile_lock.acquire(blocking=False):
            return
        warped_copy = warped_bgr.copy()

        def _worker() -> None:
            try:
                jpg_bytes: Optional[bytes] = None
                if use_vlm and HAS_CV2 and self.map_client is not None:
                    ok, buf = cv2.imencode(".jpg", warped_copy, [int(cv2.IMWRITE_JPEG_QUALITY), 85])
                    if ok:
                        jpg_bytes = buf.tobytes()
                res = self.compiler.compile(warped_copy, jpg_bytes, use_vlm=use_vlm)
                self.controls = res.controls
                self.compile_source = res.source
                self._status = res.raw_summary or f"编译完成({len(res.controls)}框)"
                self.toast.show(f"已识别 {len(res.controls)} 个控件框", "ok")
            except Exception as exc:
                self._status = f"编译降级: {type(exc).__name__}"
                if not self.controls:
                    self.controls = build_demo_controls()
                    self.compile_source = "demo"
            finally:
                self._compile_lock.release()

        threading.Thread(target=_worker, daemon=True, name="pinesketch-compile").start()

    def _rebuild_sandbox(self, ink_mask: np.ndarray) -> None:
        grid = extract_collision_grid(ink_mask, grid_w=96, grid_h=72, input_is_ink_mask=True)
        self._surface_segments = compute_surface_segments(grid)
        if self.world is None:
            self.world = PhysicsWorld(grid, spawn_xy=(16.0, 49.0), goal_xy=(80.0, 41.2))
        else:
            self.world.update_grid(grid)

    def _detect_gaze_state(self, cam_img, now: float) -> GazeAsdState:
        if self._face_lm_model is None or cam_img is None:
            st = self.gaze_gate.update_landmarks([], now)
            self._lip_history.append(st.lip_opening)
            return st
        try:
            img_std = None
            if self._face_det_model is not None:
                objs = self._face_det_model.detect(cam_img, conf_th=0.45, iou_th=0.45, sort=1)
                if objs:
                    o = objs[0]
                    pts = list(getattr(o, "points", ()) or ())
                    if len(pts) >= 4:
                        img_std = self._face_lm_model.crop_image(cam_img, o.x, o.y, o.w, o.h, [int(v) for v in pts[:4]])
                    else:
                        img_std = cam_img.crop(max(0, int(o.x)), max(0, int(o.y)), max(1, int(o.w)), max(1, int(o.h)))
            elif self._pose_model is not None:
                objs = self._pose_model.detect(cam_img, conf_th=0.45, iou_th=0.45, keypoint_th=0.35)
                if objs:
                    o = objs[0]
                    pts = getattr(o, "points", ())
                    if len(pts) >= 10 and pts[0] >= 0 and pts[1] >= 0:
                        hw = max(60, int(o.w * 0.55))
                        hh = max(60, int(hw * 1.15))
                        hx = max(0, int(pts[0] - hw * 0.5))
                        hy = max(0, int(pts[1] - hh * 0.55))
                        img_std = cam_img.crop(hx, hy, min(hw, cam_img.width() - hx), min(hh, cam_img.height() - hy))
            if img_std is None:
                w, h = cam_img.width(), cam_img.height()
                cw, ch = int(w * 0.45), int(h * 0.6)
                img_std = cam_img.crop((w - cw) // 2, (h - ch) // 2, cw, ch)
                if hasattr(self._face_lm_model, "input_width") and hasattr(self._face_lm_model, "input_height"):
                    try:
                        from maix import image  # type: ignore

                        iw = int(self._face_lm_model.input_width())
                        ih = int(self._face_lm_model.input_height())
                        if iw > 0 and ih > 0:
                            img_std = img_std.resize(iw, ih, fit=image.Fit.FIT_CONTAIN)
                    except Exception:
                        pass
            res = self._face_lm_model.detect(img_std, 0.45, True, False)
            if res is not None and getattr(res, "valid", False):
                st = self.gaze_gate.update_raw(res.points, now)
                self._lip_history.append(st.lip_opening)
                return st
        except Exception:
            pass
        st = self.gaze_gate.update_landmarks([], now)
        self._lip_history.append(st.lip_opening)
        return st

    def handle_action(self, action: str, warped_bgr: Optional[np.ndarray] = None) -> None:
        self.feedback.trigger(action)
        if action == "mode_ui":
            self.mode = SketchMode.UI
            self._sync_models_for_mode()
            self._status = "已切至手绘遥控模式"
            self.toast.show("已切至手绘遥控", "info")
        elif action == "mode_sandbox":
            self.mode = SketchMode.SANDBOX
            self._sync_models_for_mode()
            self._status = "已切至白纸物理关卡 · 倾斜机身可改重力"
            self.toast.show("已切至物理活关卡", "info")
        elif action == "mode_gaze":
            self.mode = SketchMode.GAZE
            self._sync_models_for_mode()
            self._status = "已切至视线+唇动 ASD 零唤醒词护盾"
            self.toast.show("已切至视线唇动 ASD", "info")
        elif action == "toggle_demo":
            if not self.use_demo_paper:
                self.use_demo_paper = True
                self.demo_preset = "office"
                self.controls = build_demo_controls()
                self.compile_source = "demo"
                self._status = "已开启办公示范纸（PLAY/NEXT/SHOT/PAGE）"
            elif self.demo_preset == "office":
                self.demo_preset = "mijia"
                self.controls = build_mijia_demo_controls()
                self.compile_source = "demo"
                self._status = "已切换米家示范纸（开灯/风扇/窗帘/观影）"
            else:
                self.use_demo_paper = False
                self.demo_preset = "office"
                self._status = "已切回摄像头自动锁纸"
            self._reset_demo_cache()
            self._last_detect_ts = -1e9
            self._last_sandbox_sync_ts = -1e9
            self.toast.show(self._status, "warn" if self.use_demo_paper else "info")
        elif action == "recompile":
            if warped_bgr is not None:
                self._compile_async(warped_bgr, use_vlm=not self.dry_run and not self.use_demo_paper)
                self.toast.show("正在重新编译画布…", "info")
        elif action == "quit":
            self._running = False

    def _open_hardware(self) -> None:
        if not HAS_MAIX or self.dry_run:
            return
        from maix import camera, display, touchscreen  # type: ignore

        load_board_font(name="sourcehansans", path=self.cfg.font_path, size=20, set_default=True)
        self._cam = camera.Camera(640, 480)
        self._disp = display.Display()
        self._ts = touchscreen.TouchScreen()
        self._key_watcher.open()
        try:
            self._light.open()
        except Exception:
            pass
        try:
            self._imu = ImuTracker(kp=2.0, ki=0.01)
            self._imu.open()
        except Exception:
            self._imu = None
        self._sync_models_for_mode()

    def _close_hardware(self) -> None:
        try:
            self._light.off()
        except Exception:
            pass
        self._key_watcher.close()
        self._release_models()
        self._imu = None
        for attr in ("_cam", "_disp", "_ts"):
            obj = getattr(self, attr)
            if obj is not None and hasattr(obj, "close"):
                try:
                    obj.close()
                except Exception:
                    pass
            setattr(self, attr, None)

    def run_dry_simulation(self) -> int:
        cache = self._get_or_build_demo_cache(time.monotonic())
        if cache is not None:
            res = self.compiler.compile(cache.warped_bgr, None, use_vlm=False)
            self.controls = res.controls
            self.compile_source = res.source
            self._rebuild_sandbox(cache.ink_mask)
            if self.world is not None:
                self.world.set_gravity_from_imu(8.0)
                self.world.step(0.05)
        if not self.controls:
            self.controls = build_demo_controls()
        c0 = self.controls[0]
        cx, cy = c0.center
        self.hover.update((cx, cy), self.controls, 1.0)
        self.hover.update((cx, cy), self.controls, 1.45)
        if self.smoke_sec > 0:
            time.sleep(min(0.15, self.smoke_sec))
        return 0

    def run(self) -> int:
        busy_ctx = BusyLock(self.cfg.busy_lock_path) if (HAS_MAIX and not self.dry_run) else None
        if busy_ctx is not None:
            busy_ctx.acquire()
        try:
            if not HAS_MAIX or self.dry_run:
                return self.run_dry_simulation()

            self._open_hardware()
            from maix import app, image  # type: ignore

            canvas = image.Image(SCREEN_WIDTH, SCREEN_HEIGHT, image.Format.FMT_RGB888)
            start_ts = time.monotonic()
            last_ts = start_ts
            fps_meter = FpsMeter(window_sec=0.4)
            last_touch_ts = 0.0
            fps = 0.0
            saved = False
            last_warped: Optional[np.ndarray] = None
            last_ink_pending = False
            bg_is_preresized = False
            is_demo_frame = False

            while self._running and not app.need_exit():
                now = time.monotonic()
                dt = max(1e-3, min(0.12, now - last_ts))
                last_ts = now
                fps = fps_meter.tick(now)

                if self.smoke_sec > 0 and (now - start_ts) >= self.smoke_sec:
                    break

                # SANDBOX 且使用静态 DEMO 纸时跳过无用 cam.read() 进一步提升帧率
                cam_img = None
                if not (self.mode == SketchMode.SANDBOX and self.use_demo_paper and self._demo_cache is not None):
                    cam_img = self._cam.read() if self._cam is not None else None

                roll_deg = 0.0
                if self._imu is not None:
                    try:
                        s = self._imu.read()
                        roll_deg = s.roll_deg
                    except Exception:
                        pass

                ev = self._key_watcher.poll()
                if ev is not None and ev[0] == KEY_FN_CODE and self._key_watcher.is_fn_press(ev):
                    nxt = {SketchMode.UI: "mode_sandbox", SketchMode.SANDBOX: "mode_gaze", SketchMode.GAZE: "mode_ui"}[self.mode]
                    self.handle_action(nxt, last_warped)

                if self._ts is not None:
                    tx, ty, pressed = self._ts.read()
                    if pressed and (now - last_touch_ts) > 0.25:
                        last_touch_ts = now
                        btn = hit_test(self.buttons, tx, ty)
                        if btn is not None:
                            self.handle_action(btn.action, last_warped)

                bg_img = cam_img
                bg_is_preresized = False
                finger_canvas_xy: Optional[Tuple[float, float]] = None

                if self.mode in (SketchMode.UI, SketchMode.SANDBOX):
                    tf: Optional[PaperTransform] = None
                    warped_bgr: Optional[np.ndarray] = None
                    ink_mask: Optional[np.ndarray] = None
                    ink_ev = None
                    is_demo_frame = False

                    if self.use_demo_paper:
                        cache = self._get_or_build_demo_cache(now)
                        if cache is not None:
                            is_demo_frame = True
                            tf = cache.transform
                            warped_bgr = cache.warped_bgr
                            ink_mask = cache.ink_mask
                            if cache.resized_view_img is not None:
                                bg_img = cache.resized_view_img
                                bg_is_preresized = True
                            elif cache.maix_img is not None:
                                bg_img = cache.maix_img
                            last_ink_pending = False
                    else:
                        interval = UI_DETECT_INTERVAL_SEC if self.mode == SketchMode.UI else SANDBOX_DETECT_INTERVAL_SEC
                        if (now - self._last_detect_ts) >= interval:
                            self._last_detect_ts = now
                            frame_bgr = _maix_image_to_bgr(cam_img)
                            if frame_bgr is not None:
                                tf, warped_bgr, ink_mask, ink_ev = self.tracker.process_frame(
                                    frame_bgr,
                                    now,
                                    is_demo=False,
                                    fallback_full_frame=False,
                                )
                                if tf is not None and warped_bgr is not None:
                                    self._live_tf = tf
                                    self._live_warped = warped_bgr
                                    self._live_ink = ink_mask
                                    self._live_ink_pending = bool(ink_ev and ink_ev.pending_recompile)
                                    conv = _bgr_to_maix_image(warped_bgr)
                                    if conv is not None:
                                        try:
                                            target = compute_contain_rect(640, 480, VIEW_RECT)
                                            self._live_bg_img = conv.resize(target.w, target.h, fit=image.Fit.FIT_CONTAIN)
                                        except Exception:
                                            self._live_bg_img = conv
                        else:
                            tf = self._live_tf
                            warped_bgr = self._live_warped
                            ink_mask = self._live_ink

                        if tf is None and self._demo_bgr is not None and self.smoke_sec > 0:
                            cache = self._get_or_build_demo_cache(now)
                            if cache is not None:
                                is_demo_frame = True
                                tf = cache.transform
                                warped_bgr = cache.warped_bgr
                                ink_mask = cache.ink_mask
                                if cache.resized_view_img is not None:
                                    bg_img = cache.resized_view_img
                                    bg_is_preresized = True
                                elif cache.maix_img is not None:
                                    bg_img = cache.maix_img
                        elif self._live_bg_img is not None:
                            bg_img = self._live_bg_img
                            bg_is_preresized = (self._live_bg_img.width() < 640)
                        last_ink_pending = self._live_ink_pending

                    if warped_bgr is not None:
                        last_warped = warped_bgr

                    if self.mode == SketchMode.UI:
                        if (not self.controls) or (ink_ev is not None and ink_ev.should_recompile):
                            if warped_bgr is not None:
                                self._compile_async(warped_bgr, use_vlm=not is_demo_frame)
                            elif not self.controls:
                                self.controls = build_mijia_demo_controls() if self.demo_preset == "mijia" else build_demo_controls()
                                self.compile_source = "demo"

                        if self._hand_model is not None and cam_img is not None and tf is not None and not is_demo_frame:
                            try:
                                hands = self._hand_model.detect(cam_img, conf_th=0.5, iou_th=0.45, landmarks_rel=False)
                                if hands:
                                    tip = extract_index_fingertip_2d(hands[0].points)
                                    if tip is not None:
                                        finger_canvas_xy = tf.frame_to_canvas(tip[0], tip[1])
                            except Exception:
                                finger_canvas_xy = None
                        self.hover.update(finger_canvas_xy, self.controls, now)

                    elif self.mode == SketchMode.SANDBOX:
                        # 静态 DEMO 纸只建图一次；真实纸张按 0.20s 节流重建并预计算 surface_segments
                        need_build = self.world is None or (
                            not is_demo_frame
                            and ink_mask is not None
                            and ((now - self._last_sandbox_sync_ts) >= SANDBOX_DETECT_INTERVAL_SEC or (ink_ev is not None and ink_ev.should_recompile))
                        )
                        if need_build and ink_mask is not None:
                            self._rebuild_sandbox(ink_mask)
                            self._last_sandbox_sync_ts = now
                        if self.world is not None:
                            self.world.set_gravity_from_imu(roll_deg)
                            self.world.step(dt)
                            self._player_trail.append((self.world.player.x, self.world.player.y))
                            if self.world.player.goals_reached > self._last_goals:
                                self._last_goals = self.world.player.goals_reached
                                self.toast.show(f"通关 +1（累计 {self._last_goals} 次）", "ok", 1.8)

                elif self.mode == SketchMode.GAZE:
                    self._last_gaze = self._detect_gaze_state(cam_img, now)

                render_sketch_frame(
                    canvas,
                    bg_img,
                    self.mode,
                    self.controls,
                    self.hover,
                    self.world,
                    self._last_gaze,
                    self.buttons,
                    finger_canvas_xy=finger_canvas_xy,
                    is_demo_paper=self.use_demo_paper or is_demo_frame,
                    status_text=self._status,
                    ink_pending=last_ink_pending,
                    compile_source=self.compile_source,
                    fps=fps,
                    now_ts=now,
                    roll_deg=roll_deg,
                    bg_is_preresized=bg_is_preresized,
                    surface_segments=self._surface_segments if self.world is not None else None,
                    player_trail=self._player_trail,
                    lip_history=self._lip_history,
                    feedback=self.feedback,
                    toast=self.toast,
                )
                if self._disp is not None:
                    self._disp.show(canvas)

                if self.save_frame and not saved and (now - start_ts) >= min(2.2, max(0.3, self.smoke_sec * 0.65)):
                    out = Path(self.save_frame)
                    out.parent.mkdir(parents=True, exist_ok=True)
                    canvas.save(str(out))
                    saved = True

            if self.save_frame and not saved:
                out = Path(self.save_frame)
                out.parent.mkdir(parents=True, exist_ok=True)
                canvas.save(str(out))
            return 0
        finally:
            self._close_hardware()
            if busy_ctx is not None:
                busy_ctx.release()


def parse_args(argv: Optional[List[str]] = None) -> argparse.Namespace:
    parser = argparse.ArgumentParser(description="PineSketch — 白纸即系统（手绘控制器 + 物理活关卡 + 视线唇动 ASD）")
    parser.add_argument("--mode", default="ui", choices=("ui", "sandbox", "gaze"))
    parser.add_argument("--dry-run", action="store_true", help="纯安全演练模式（无需松果硬件）")
    parser.add_argument("--demo-paper", action="store_true", help="强制使用内置 demo_canvas.png 零道具体验")
    parser.add_argument("--demo-mijia", action="store_true", help="使用米家 4 键示范纸（开灯/风扇/窗帘/观影）")
    parser.add_argument("--smoke-sec", type=float, default=0.0, help="无人值守烟雾运行秒数")
    parser.add_argument("--save-frame", default="", help="保存 HUD 截图路径")
    return parser.parse_args(argv)


def main(argv: Optional[List[str]] = None) -> int:
    args = parse_args(argv)
    preset = "mijia" if args.demo_mijia else "office"
    app = PineSketchApp(
        mode=SketchMode(args.mode),
        dry_run=args.dry_run,
        demo_paper=(args.demo_paper or args.demo_mijia),
        demo_preset=preset,
        smoke_sec=args.smoke_sec,
        save_frame=args.save_frame,
    )
    if args.demo_mijia:
        app.controls = build_mijia_demo_controls()
        app.compile_source = "demo"
    return app.run()


if __name__ == "__main__":
    sys.exit(main())
