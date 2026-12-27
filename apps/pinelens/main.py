"""PineLens Pro 主程序（640×480 徕卡琥珀金热靴 6 轴物理构图仪 + 影视场记卡 + O5 双边导演）。

核心红线：
1. 严格定位在**按快门之前**的端侧毫秒级物理构图守门，绝不做“拍完毒舌短评”。
2. 绝不依赖麦克风听快门声（避开 O5 单声卡独占）；截帧触发支持 `Func` 键(431)、
   触屏、IMU 快门微震动峰值、全绿灯自动触发与 O5 Tool 调用。
3. UI 全量使用 MaixPy 原生 `sourcehansans` 字体，绝不在板端运行期调用 Pillow；
   全部文字绘制带空串防御防止 MaixPy `IndexError`。
4. 447 MiB OS RAM 保护：开关 `DepthAnything` 或退出时主动清理模型引用并 `gc.collect()`。
"""

from __future__ import annotations

import argparse
import gc
import os
import sys
import threading
import time
from pathlib import Path
from typing import Any, List, Optional, Tuple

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
from pinecore.hid_bridge import HidBridge, MOD_NONE  # noqa: E402
from pinecore.map_client import MapClient  # noqa: E402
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
    from .composition_guard import (
        CompositionConfig,
        CompositionGuard,
        CompositionMetrics,
        HID_USAGE_VOLUME_UP,
        PoseKeypoints,
        RULE_OF_THIRDS_POINTS,
        build_demo_pose_and_depth,
        parse_yolo11_pose_points,
    )
    from .director_tools import DEFAULT_HOST, DEFAULT_PORT, DirectorStateBridge, create_director_server
    from .horizon_imu import HorizonConfig, HorizonMonitor, HorizonState, TriggerSource, compute_horizon_line_endpoints
    from .moment_slate import DEFAULT_SLATE_PORT, MomentSlateManager, create_slate_http_server
else:  # pragma: no cover - MaixApp 独立脚本启动路径
    from composition_guard import (  # type: ignore
        CompositionConfig,
        CompositionGuard,
        CompositionMetrics,
        HID_USAGE_VOLUME_UP,
        PoseKeypoints,
        RULE_OF_THIRDS_POINTS,
        build_demo_pose_and_depth,
        parse_yolo11_pose_points,
    )
    from director_tools import DEFAULT_HOST, DEFAULT_PORT, DirectorStateBridge, create_director_server  # type: ignore
    from horizon_imu import HorizonConfig, HorizonMonitor, HorizonState, TriggerSource, compute_horizon_line_endpoints  # type: ignore
    from moment_slate import DEFAULT_SLATE_PORT, MomentSlateManager, create_slate_http_server  # type: ignore


LENS_ACCENT = APP_ACCENTS["pinelens"]
VIEW_RECT = Rect(x=0, y=44, w=640, h=304)
INFO_RECT = Rect(x=10, y=354, w=620, h=50)
DEFAULT_SLATE_DIR = "/root/pinelens_slate"


def build_ui_buttons() -> List[Rect]:
    return layout_bottom_bar(
        [
            ("快门截帧", "capture"),
            ("零位校准", "calibrate"),
            ("下一镜", "next_shot"),
            ("景深开关", "toggle_depth"),
            ("退出", "quit"),
        ],
        width=SCREEN_WIDTH,
        height=SCREEN_HEIGHT,
        bar_height=58,
        margin=10,
        gap=8,
    )


def _safe_text(canvas, x: int, y: int, text: str, rgb: Tuple[int, int, int], *, scale: float = 0.8) -> None:
    if canvas is None or not HAS_MAIX:
        return
    clean = str(text or "")
    if not clean:
        return
    canvas.draw_string(int(x), int(y), clean, color=make_color(rgb), scale=scale)


def _first_line(text: str, max_cols: float) -> str:
    lines = wrap_text(text, max_cols=max_cols, max_lines=1)
    return lines[0] if lines else ""


def _draw_precision_horizon(canvas, cx: int, cy: int, roll_deg: float, pitch_deg: float, horizon: Optional[HorizonState]) -> None:
    """绘制徕卡风格精密电子水平仪（左右刻度标尺 + ±2° 中心翡翠绿卡槽）。"""
    h_col = (
        THEME["ok"]
        if (horizon and horizon.roll_level == "ok")
        else (THEME["danger"] if (horizon and horizon.roll_level == "alert") else THEME["warn"])
    )
    muted_col = make_color((148, 163, 184))
    ok_col = make_color(THEME["ok"])

    # 左右固定刻度标尺（外侧横线 + 细刻度）
    for side in (-1, 1):
        x_in = cx + side * 80
        x_out = cx + side * 124
        canvas.draw_line(x_in, cy, x_out, cy, color=muted_col, thickness=2)
        for off in (-18, -9, 9, 18):
            tick_len = 8 if abs(off) == 18 else 5
            tx = cx + side * (96 + abs(off) * 0 + (12 if abs(off) == 18 else 0))
            canvas.draw_line(tx, cy + off - 1, tx, cy + off + 1, color=muted_col, thickness=1)
            canvas.draw_line(x_in + side * 2, cy + off, x_in + side * (2 + tick_len), cy + off, color=muted_col, thickness=1)

    # 中心 ±2° 翡翠绿水平卡槽括号
    slot_half_w = 74
    slot_half_h = 8
    for side in (-1, 1):
        sx = cx + side * slot_half_w
        canvas.draw_line(sx, cy - slot_half_h, sx, cy + slot_half_h, color=ok_col, thickness=2)
        canvas.draw_line(sx, cy - slot_half_h, sx - side * 5, cy - slot_half_h, color=ok_col, thickness=1)
        canvas.draw_line(sx, cy + slot_half_h, sx - side * 5, cy + slot_half_h, color=ok_col, thickness=1)

    # 动态倾斜水平线 + 双端点圆点 + 中心准星环
    p1, p2 = compute_horizon_line_endpoints(cx, cy, 78, roll_deg, pitch_deg, pitch_px_per_deg=1.8, max_pitch_px=34.0)
    col_obj = make_color(h_col)
    canvas.draw_line(p1[0], p1[1], p2[0], p2[1], color=col_obj, thickness=3)
    canvas.draw_circle(p1[0], p1[1], 3, color=col_obj, thickness=-1)
    canvas.draw_circle(p2[0], p2[1], 3, color=col_obj, thickness=-1)
    canvas.draw_circle(cx, cy, 7, color=col_obj, thickness=2)
    canvas.draw_circle(cx, cy, 2, color=col_obj, thickness=-1)


def _draw_pitch_gauge(canvas, x: int, y: int, w: int, h: int, pitch_deg: float, pitch_ok: bool) -> None:
    """绘制垂直 Pitch -8°~+3° 甜区游标条（映射范围 -15°..+15°）。"""
    draw_rounded_rect(canvas, x, y, w, h, w // 2, fill=THEME["bg"], border=THEME["border"], border_thickness=1)
    # 甜区：-8° ~ +3°（顶部为 +15°，底部为 -15°）
    def _py(deg: float) -> int:
        clamped = max(-15.0, min(15.0, float(deg)))
        ratio = (15.0 - clamped) / 30.0
        return y + 3 + round(ratio * (h - 6))

    y_top = _py(3.0)
    y_bot = _py(-8.0)
    draw_rounded_rect(canvas, x + 2, y_top, max(2, w - 4), max(4, y_bot - y_top), 3, fill=(22, 92, 54))
    # 0° 参考横刻度
    y0 = _py(0.0)
    canvas.draw_line(x + 1, y0, x + w - 2, y0, color=make_color(THEME["muted"]), thickness=1)
    # 当前游标滑块
    cur_y = _py(pitch_deg)
    dot_col = THEME["ok"] if pitch_ok else THEME["warn"]
    draw_rounded_rect(canvas, x - 3, cur_y - 3, w + 6, 6, 3, fill=dot_col, border=THEME["black"], border_thickness=1)


def _guard_lamp_statuses(
    horizon: Optional[HorizonState],
    metrics: Optional[CompositionMetrics],
) -> List[Tuple[str, Tuple[int, int, int]]]:
    """返回 4 颗构图守门胶囊指示灯 `(名称, 颜色RGB)`。"""
    # 1. 水平
    if horizon is None:
        c_lvl = THEME["muted"]
    elif horizon.roll_level == "ok":
        c_lvl = THEME["ok"]
    elif horizon.roll_level == "warn":
        c_lvl = THEME["warn"]
    else:
        c_lvl = THEME["danger"]

    # 2. 留白
    if metrics is None or not metrics.has_person:
        c_hr = THEME["muted"]
    elif metrics.headroom_status == "ok":
        c_hr = THEME["ok"]
    elif metrics.headroom_status == "too_tight":
        c_hr = THEME["danger"]
    else:
        c_hr = THEME["warn"]

    # 3. 关节
    if metrics is None or not metrics.has_person:
        c_jt = THEME["muted"]
    elif not metrics.cut_joints:
        c_jt = THEME["ok"]
    else:
        c_jt = THEME["danger"]

    # 4. 背景
    if metrics is None or not metrics.clutter.evaluated:
        c_bg = THEME["muted"]
    elif not metrics.clutter.alert:
        c_bg = THEME["ok"]
    else:
        c_bg = THEME["danger"]

    return [("水平", c_lvl), ("留白", c_hr), ("关节", c_jt), ("背景", c_bg)]


def render_lens_frame(
    canvas,
    cam_img,
    horizon: Optional[HorizonState],
    metrics: Optional[CompositionMetrics],
    buttons: List[Rect],
    *,
    scene_label: str,
    slate_count: int,
    slate_port: int,
    director_msg: str,
    depth_enabled: bool,
    is_demo: bool,
    green_progress: float,
    fps: float,
    flash_banner: str = "",
    feedback: Optional[TouchFeedback] = None,
    toast: Optional[ToastBanner] = None,
    now_ts: Optional[float] = None,
) -> None:
    """绘制 640×480 PineLens Pro 徕卡琥珀金热靴构图仪 HUD。"""
    if canvas is None or not HAS_MAIX:
        return
    from maix import image  # type: ignore

    ts = time.monotonic() if now_ts is None else float(now_ts)
    canvas.draw_rect(0, 0, SCREEN_WIDTH, SCREEN_HEIGHT, color=make_color(THEME["bg"]), thickness=-1)

    all_green = bool(metrics and metrics.all_green)
    badge_col = THEME["ok"] if all_green else (THEME["danger"] if (horizon and horizon.roll_level == "alert") else LENS_ACCENT)
    badge_txt = "全绿可拍" if all_green else ("地平线红警" if (horizon and horizon.roll_level == "alert") else "构图调校")

    tag_txt = "示范DEMO" if is_demo else ("景深开" if depth_enabled else "仅骨架")
    tag_col = LENS_ACCENT if is_demo else (THEME["accent"] if depth_enabled else THEME["muted"])

    # 顶栏：琥珀金竖标 + 红点场号胶囊 + 状态胶囊 + 模式胶囊 + FPS
    pills = [
        {
            "text": _first_line(scene_label, 10.5),
            "fill": THEME["surface_alt"],
            "border": THEME["border"],
            "fg": THEME["text"],
            "dot_rgb": THEME["danger"],  # 影视录制红点
            "scale": 0.70,
        },
        {
            "text": badge_txt,
            "fill": THEME["surface_alt"],
            "border": badge_col,
            "fg": badge_col,
            "dot_rgb": badge_col,
            "scale": 0.70,
        },
        {
            "text": tag_txt,
            "fill": THEME["surface_alt"],
            "border": tag_col,
            "fg": tag_col,
            "scale": 0.68,
        },
    ]
    draw_top_bar(
        canvas,
        "PineLens Pro",
        accent=LENS_ACCENT,
        pills=pills,
        fps=fps,
        height=44,
    )

    # 主取景窗：严格 FIT_CONTAIN 对齐 4:3 完整画面
    canvas.draw_rect(VIEW_RECT.x, VIEW_RECT.y, VIEW_RECT.w, VIEW_RECT.h, color=make_color(THEME["black"]), thickness=-1)
    src_w = cam_img.width() if (cam_img is not None and hasattr(cam_img, "width")) else 640
    src_h = cam_img.height() if (cam_img is not None and hasattr(cam_img, "height")) else 480
    img_rect = compute_contain_rect(src_w, src_h, VIEW_RECT)
    if cam_img is not None:
        resized = cam_img.resize(VIEW_RECT.w, VIEW_RECT.h, fit=image.Fit.FIT_CONTAIN)
        canvas.draw_image(VIEW_RECT.x, VIEW_RECT.y, resized)
    canvas.draw_rect(img_rect.x, img_rect.y, img_rect.w, img_rect.h, color=make_color(THEME["border_soft"]), thickness=1)

    # 精密取景四角标（全绿时变翡翠绿，平时徕卡琥珀金）
    vf_col = THEME["ok"] if all_green else (THEME["danger"] if (horizon and horizon.roll_level == "alert") else LENS_ACCENT)
    draw_viewfinder_corners(canvas, img_rect.x, img_rect.y, img_rect.w, img_rect.h, color=vf_col, length=18, thickness=2, inset=4)

    # 三分法九宫格与黄金交点
    grid_col = make_color((72, 90, 112))
    for frac in (1.0 / 3.0, 2.0 / 3.0):
        gx = img_rect.x + round(img_rect.w * frac)
        gy = img_rect.y + round(img_rect.h * frac)
        canvas.draw_line(gx, img_rect.y, gx, img_rect.y2, color=grid_col, thickness=1)
        canvas.draw_line(img_rect.x, gy, img_rect.x2, gy, color=grid_col, thickness=1)
    for nx, ny in RULE_OF_THIRDS_POINTS:
        px = img_rect.x + round(nx * img_rect.w)
        py = img_rect.y + round(ny * img_rect.h)
        canvas.draw_circle(px, py, 4, color=make_color(LENS_ACCENT), thickness=1)

    # 头顶留白甜区带（6%..18%）：精致括号刻度 + 深色微胶囊标注，确保浅色背景也清晰可读
    hy_min = img_rect.y + round(0.06 * img_rect.h)
    hy_max = img_rect.y + round(0.18 * img_rect.h)
    bracket_x = img_rect.x + 9
    ok_col = make_color(THEME["ok"])
    canvas.draw_line(bracket_x, hy_min, bracket_x, hy_max, color=ok_col, thickness=2)
    canvas.draw_line(bracket_x, hy_min, bracket_x + 7, hy_min, color=ok_col, thickness=2)
    canvas.draw_line(bracket_x, hy_max, bracket_x + 7, hy_max, color=ok_col, thickness=2)
    draw_pill(
        canvas,
        bracket_x + 10,
        (hy_min + hy_max) // 2 - 9,
        36,
        18,
        "留白",
        fill=THEME["surface"],
        border=THEME["ok"],
        fg=THEME["ok"],
        scale=0.54,
    )

    # 底边切关节禁区线
    cut_y = img_rect.y + round(0.935 * img_rect.h)
    cut_col = THEME["danger"] if (metrics and metrics.cut_joints) else (120, 62, 62)
    canvas.draw_line(img_rect.x, cut_y, img_rect.x2, cut_y, color=make_color(cut_col), thickness=2 if (metrics and metrics.cut_joints) else 1)

    # 精密电子水平仪
    roll_deg = horizon.roll_deg if horizon is not None else 0.0
    pitch_deg = horizon.pitch_deg if horizon is not None else 0.0
    _draw_precision_horizon(canvas, img_rect.x + img_rect.w // 2, img_rect.y + img_rect.h // 2, roll_deg, pitch_deg, horizon)

    # 主体头部标记
    if metrics is not None and metrics.has_person and metrics.head_center_px is not None:
        hx = img_rect.x + round(metrics.head_center_px[0] / max(1, src_w) * img_rect.w)
        hy = img_rect.y + round(metrics.head_center_px[1] / max(1, src_h) * img_rect.h)
        h_ring = THEME["danger"] if metrics.clutter.alert else (THEME["ok"] if metrics.headroom_status == "ok" else LENS_ACCENT)
        canvas.draw_circle(hx, hy, 17, color=make_color(h_ring), thickness=1)
        canvas.draw_circle(hx, hy, 13, color=make_color(h_ring), thickness=2)
        if metrics.head_top_y_px is not None:
            hty = max(img_rect.y + 1, min(img_rect.y2 - 1, img_rect.y + round(metrics.head_top_y_px / max(1, src_h) * img_rect.h)))
            canvas.draw_line(hx - 24, hty, hx + 24, hty, color=make_color(h_ring), thickness=2)

    # 左圆角侧卡：大号倾角 Roll + 迷你垂直 Pitch -8°~+3° 甜区游标条
    h_col = (
        THEME["ok"]
        if (horizon and horizon.roll_level == "ok")
        else (THEME["danger"] if (horizon and horizon.roll_level == "alert") else LENS_ACCENT)
    )
    left_x = 6
    left_w = max(96, img_rect.x - 12)
    draw_rounded_rect(canvas, left_x, VIEW_RECT.y + 10, left_w, 282, 10, fill=THEME["surface"], border=h_col, border_thickness=1)
    _safe_text(canvas, left_x + 10, VIEW_RECT.y + 20, "ROLL", THEME["muted"], scale=0.62)
    _safe_text(canvas, left_x + 8, VIEW_RECT.y + 38, f"{roll_deg:+5.1f}°", h_col, scale=0.90)
    canvas.draw_line(left_x + 10, VIEW_RECT.y + 72, left_x + left_w - 10, VIEW_RECT.y + 72, color=make_color(THEME["border_soft"]), thickness=1)

    p_col = THEME["ok"] if (horizon and horizon.pitch_ok) else LENS_ACCENT
    _safe_text(canvas, left_x + 10, VIEW_RECT.y + 82, "PITCH", THEME["muted"], scale=0.62)
    _safe_text(canvas, left_x + 10, VIEW_RECT.y + 100, f"{pitch_deg:+4.1f}°", p_col, scale=0.80)
    # 垂直甜区游标条
    _draw_pitch_gauge(canvas, left_x + 16, VIEW_RECT.y + 132, 14, 128, pitch_deg, bool(horizon and horizon.pitch_ok))
    _safe_text(canvas, left_x + 38, VIEW_RECT.y + 132, "+15°", THEME["muted"], scale=0.56)
    _safe_text(canvas, left_x + 38, VIEW_RECT.y + 172, "+3°", THEME["ok"], scale=0.56)
    _safe_text(canvas, left_x + 38, VIEW_RECT.y + 216, "-8°", THEME["ok"], scale=0.56)
    _safe_text(canvas, left_x + 38, VIEW_RECT.y + 248, "-15°", THEME["muted"], scale=0.56)
    _safe_text(canvas, left_x + 12, VIEW_RECT.y + 268, "甜区 -8~+3°", THEME["ok"], scale=0.56)

    # 右圆角侧卡：4 颗构图守门胶囊指示灯 + 头留白/三分偏 + 场记 N（DEMO 时标示范）
    right_x = img_rect.x2 + 6
    right_w = max(96, SCREEN_WIDTH - right_x - 6)
    right_border = LENS_ACCENT if is_demo else THEME["border"]
    draw_rounded_rect(canvas, right_x, VIEW_RECT.y + 10, right_w, 282, 10, fill=THEME["surface"], border=right_border, border_thickness=1)
    hdr_txt = "守门·示范" if is_demo else "构图守门"
    _safe_text(canvas, right_x + 10, VIEW_RECT.y + 20, hdr_txt, LENS_ACCENT if is_demo else THEME["muted"], scale=0.64)

    lamp_y = VIEW_RECT.y + 44
    for name, l_col in _guard_lamp_statuses(horizon, metrics):
        draw_pill(
            canvas,
            right_x + 8,
            lamp_y,
            right_w - 16,
            24,
            name,
            fill=THEME["surface_alt"],
            border=l_col,
            fg=THEME["text"],
            dot_rgb=l_col,
            scale=0.66,
        )
        lamp_y += 30

    canvas.draw_line(right_x + 10, lamp_y + 4, right_x + right_w - 10, lamp_y + 4, color=make_color(THEME["border_soft"]), thickness=1)
    hr_txt = "--" if (metrics is None or metrics.headroom_ratio is None) else f"{metrics.headroom_ratio * 100:.1f}%"
    th_txt = "--" if (metrics is None or metrics.thirds_offset is None) else f"{metrics.thirds_offset:.2f}"
    _safe_text(canvas, right_x + 10, lamp_y + 14, "头留白", THEME["muted"], scale=0.60)
    _safe_text(canvas, right_x + 10, lamp_y + 30, hr_txt, THEME["text"], scale=0.78)
    _safe_text(canvas, right_x + 10, lamp_y + 56, "三分偏", THEME["muted"], scale=0.60)
    _safe_text(canvas, right_x + 10, lamp_y + 72, th_txt, LENS_ACCENT, scale=0.78)
    draw_pill(
        canvas,
        right_x + 8,
        VIEW_RECT.y + 258,
        right_w - 16,
        24,
        f"场记 {slate_count}",
        fill=THEME["surface_alt"],
        border=THEME["ok"],
        fg=THEME["ok"],
        dot_rgb=THEME["ok"],
        scale=0.64,
    )

    # 全绿灯自动快门圆角倒计时条
    if green_progress > 0.01:
        draw_progress_bar(
            canvas,
            img_rect.x + 16,
            img_rect.y2 - 14,
            img_rect.w - 32,
            8,
            green_progress,
            track_rgb=THEME["surface"],
            fill_rgb=THEME["ok"],
            border_rgb=THEME["border"],
        )

    # 圆角信息条
    draw_rounded_rect(canvas, INFO_RECT.x, INFO_RECT.y, INFO_RECT.w, INFO_RECT.h, 9, fill=THEME["surface"], border=THEME["border_soft"], border_thickness=1)
    top_msg = director_msg if director_msg else (metrics.advice if metrics is not None else "等待取景…")
    top_col = THEME["ok"] if all_green else (THEME["danger"] if (metrics and (metrics.cut_joints or metrics.clutter.alert)) else THEME["text"])
    canvas.draw_circle(INFO_RECT.x + 16, INFO_RECT.y + 15, 4, color=make_color(top_col), thickness=-1)
    _safe_text(canvas, INFO_RECT.x + 28, INFO_RECT.y + 5, _first_line(top_msg, 50), top_col, scale=0.76)
    sub_msg = f"暗色场记工作台 :{slate_port}  ·  {metrics.clutter.message if metrics else '景深待命'}"
    _safe_text(canvas, INFO_RECT.x + 28, INFO_RECT.y + 27, _first_line(sub_msg, 58), THEME["muted"], scale=0.66)

    # 底部触控栏：快门截帧唯一主 CTA（琥珀金/全绿时翡翠绿），退出低调 danger_outline
    for btn in buttons:
        is_pressed = bool(feedback and feedback.is_pressed(btn.action, ts))
        if btn.action == "capture":
            draw_button(
                canvas,
                btn,
                variant="primary",
                accent=THEME["ok"] if all_green else LENS_ACCENT,
                pressed=is_pressed,
            )
        elif btn.action == "toggle_depth":
            d_btn = Rect(btn.x, btn.y, btn.w, btn.h, label="景深:开" if depth_enabled else "景深:关", action=btn.action)
            draw_button(
                canvas,
                d_btn,
                variant="active" if depth_enabled else "secondary",
                accent=LENS_ACCENT,
                pressed=is_pressed,
            )
        elif btn.action == "quit":
            draw_button(canvas, btn, variant="danger_outline", accent=THEME["danger"], pressed=is_pressed)
        else:
            draw_button(canvas, btn, variant="secondary", accent=LENS_ACCENT, pressed=is_pressed)

    # 抓拍快门闪提示移至取景窗下方，避免压住头部绿环与电子水平仪顶部
    toast_y = 298 if green_progress > 0.01 else 310
    if toast is not None and toast.current(ts) is not None:
        draw_toast(canvas, toast, now=ts, y=toast_y)
    elif flash_banner:
        tmp = ToastBanner(1.2)
        tmp.show(flash_banner, "ok", 1.2, now=ts)
        draw_toast(canvas, tmp, now=ts, y=toast_y)


class PineLensApp:
    """PineLens Pro 运行期控制器。"""

    def __init__(
        self,
        *,
        dry_run: bool = False,
        smoke_sec: float = 0.0,
        save_frame: str = "",
        enable_http: bool = True,
        enable_depth: bool = True,
        enable_hid_shutter: bool = False,
        slate_port: int = DEFAULT_SLATE_PORT,
        tool_port: int = DEFAULT_PORT,
        slate_dir: str = "",
    ) -> None:
        self.cfg = load_config()
        self.dry_run = bool(dry_run)
        self.smoke_sec = max(0.0, float(smoke_sec))
        self.save_frame = save_frame.strip()
        self.enable_http = bool(enable_http)
        self.depth_enabled = bool(enable_depth)
        self.slate_port = int(slate_port)
        self.tool_port = int(tool_port)

        eff_slate_dir = slate_dir.strip() or os.environ.get("PINELENS_SLATE_DIR", "").strip() or DEFAULT_SLATE_DIR
        self.slate_dir = Path(eff_slate_dir)

        self.horizon_cfg = HorizonConfig()
        self.comp_cfg = CompositionConfig(enable_hid_shutter=bool(enable_hid_shutter))
        self.imu: Optional[ImuTracker] = None
        self.horizon = HorizonMonitor(self.horizon_cfg)
        self.guard = CompositionGuard(self.comp_cfg)
        self.map_client = MapClient(self.cfg, timeout_sec=18.0) if (self.cfg.has_map_key and not self.dry_run) else None
        self.slate = MomentSlateManager(self.slate_dir, map_client=self.map_client)
        self.bridge = DirectorStateBridge(
            horizon_monitor=self.horizon,
            composition_guard=self.guard,
            slate_manager=self.slate,
            capture_fn=self._capture_from_tool,
        )
        self.buttons = build_ui_buttons()
        self.feedback = TouchFeedback(0.18)
        self.toast = ToastBanner(1.8)

        self._running = True
        self._cam = None
        self._disp = None
        self._ts = None
        self._pose_model = None
        self._depth_model = None
        self._key_watcher = SideKeyWatcher()
        self._light = FillLight()
        self._hid_bridge: Optional[HidBridge] = None
        self._light_lock = threading.Lock()
        self._last_jpeg: Optional[bytes] = None
        self._jpeg_lock = threading.Lock()
        self._flash_banner = ""
        self._flash_until = 0.0
        self._tool_server = None
        self._slate_server = None
        self._tool_token = os.environ.get("PINESPARK_O5_TOKEN", "").strip()
        self._frame_counter = 0

    def _trigger_eye_light_async(self, *, duty: float = 75.0, duration_sec: float = 0.14) -> None:
        if self.dry_run or not self._light_lock.acquire(blocking=False):
            return

        def _worker() -> None:
            try:
                self._light.pulse(duty=duty, duration_sec=duration_sec)
            except Exception:
                try:
                    self._light.off()
                except Exception:
                    pass
            finally:
                self._light_lock.release()

        threading.Thread(target=_worker, daemon=True, name="pinelens-b25").start()

    def _maybe_fire_hid_shutter(self, force: bool = False) -> bool:
        if not (force or self.comp_cfg.enable_hid_shutter):
            return False
        if self.dry_run:
            return False
        if self._hid_bridge is None:
            try:
                self._hid_bridge = HidBridge(dry_run=False)
            except Exception:
                return False
        try:
            self._hid_bridge.tap_combo(MOD_NONE, HID_USAGE_VOLUME_UP, sleep_fn=time.sleep)
            return True
        except Exception:
            return False

    def _capture_moment(
        self,
        source: TriggerSource | str,
        *,
        use_vlm: bool = True,
        trigger_hid: bool = False,
    ) -> dict[str, Any]:
        hs = self.horizon.last_state
        cm = self.guard.last_metrics
        metrics_dict = cm.to_dict() if cm is not None else {}
        if hs is not None:
            metrics_dict["roll_deg"] = round(hs.roll_deg, 2)
            metrics_dict["pitch_deg"] = round(hs.pitch_deg, 2)
        with self._jpeg_lock:
            jpg = self._last_jpeg
        src_val = source.value if isinstance(source, TriggerSource) else str(source)
        entry = self.slate.record_moment(
            trigger_source=src_val,
            roll_deg=hs.roll_deg if hs is not None else 0.0,
            pitch_deg=hs.pitch_deg if hs is not None else 0.0,
            metrics_dict=metrics_dict,
            jpeg_bytes=jpg,
            use_vlm=use_vlm,
            run_async=True,
        )
        self._trigger_eye_light_async(duty=85.0, duration_sec=0.14)
        hid_sent = self._maybe_fire_hid_shutter(force=trigger_hid) if (trigger_hid or self.comp_cfg.enable_hid_shutter) else False
        msg = f"已入场记 #{entry.clip_id} ({entry.timecode})"
        self._flash_banner = msg
        self._flash_until = time.monotonic() + 1.4
        self.toast.show(msg, "ok", 1.8)
        return {"ok": True, "entry": entry.to_dict(), "hid_triggered": hid_sent}

    def _capture_from_tool(self, source: str, use_vlm: bool, trigger_hid: bool) -> dict[str, Any]:
        return self._capture_moment(source, use_vlm=use_vlm, trigger_hid=trigger_hid)

    def _load_depth_model(self) -> None:
        if not HAS_MAIX or self.dry_run or not self.depth_enabled or self._depth_model is not None:
            return
        try:
            from maix import nn  # type: ignore

            p = MODEL_PATHS["depth_anything"]
            if Path(p).is_file():
                self._depth_model = nn.DepthAnything(model=p, dual_buff=True)
        except Exception:
            self._depth_model = None

    def _release_depth_model(self) -> None:
        if self._depth_model is not None:
            self._depth_model = None
            gc.collect()

    def _open_hardware(self) -> None:
        if not HAS_MAIX or self.dry_run:
            return
        from maix import camera, display, nn, touchscreen  # type: ignore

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
            self.imu = ImuTracker(kp=2.0, ki=0.01)
            self.imu.open()
            self.horizon.imu_tracker = self.imu
        except Exception:
            self.imu = None
        try:
            pose_path = MODEL_PATHS["yolo11n_pose"]
            if Path(pose_path).is_file():
                self._pose_model = nn.YOLO11(model=pose_path, dual_buff=True)
        except Exception:
            self._pose_model = None
        if self.depth_enabled:
            self._load_depth_model()
        if self.comp_cfg.enable_hid_shutter:
            self._hid_bridge = HidBridge(dry_run=False)

    def _close_hardware(self) -> None:
        for srv_attr in ("_tool_server", "_slate_server"):
            srv = getattr(self, srv_attr)
            if srv is not None:
                try:
                    srv.stop()
                finally:
                    setattr(self, srv_attr, None)
        try:
            self._light.off()
        except Exception:
            pass
        self._key_watcher.close()
        self._pose_model = None
        self._depth_model = None
        self.imu = None
        for attr in ("_cam", "_disp", "_ts"):
            obj = getattr(self, attr)
            if obj is not None and hasattr(obj, "close"):
                try:
                    obj.close()
                except Exception:
                    pass
            setattr(self, attr, None)
        gc.collect()

    def handle_action(self, action: str) -> None:
        self.feedback.trigger(action)
        if action == "capture":
            self._capture_moment(TriggerSource.TOUCH)
        elif action == "calibrate":
            self.horizon.calibrate_zero()
            self._flash_banner = "水平零位已校准"
            self._flash_until = time.monotonic() + 1.0
            self.toast.show("水平仪零位已校准", "ok")
        elif action == "next_shot":
            next_num = 1
            try:
                next_num = int(self.slate.shot[1:]) + 1
            except ValueError:
                pass
            self.slate.next_shot(shot=f"A{next_num:02d}")
            msg = f"切换至 {self.slate.scene}-{self.slate.shot}"
            self._flash_banner = msg
            self._flash_until = time.monotonic() + 1.0
            self.toast.show(msg, "info")
        elif action == "toggle_depth":
            self.depth_enabled = not self.depth_enabled
            if self.depth_enabled:
                self._load_depth_model()
                self.toast.show("已开启景深杂物分离", "info")
            else:
                self._release_depth_model()
                self.toast.show("已释放景深模型节省内存", "warn")
        elif action == "quit":
            self._running = False

    def _extract_depth_map(self, cam_img, fit_mode) -> Any:
        if not self.depth_enabled or self._depth_model is None or cam_img is None:
            return None
        try:
            from maix import tensor as maix_tensor  # type: ignore

            raw_d = self._depth_model.get_depth(cam_img, fit_mode)
            if raw_d is None:
                return None
            return maix_tensor.tensor_to_numpy_float32(raw_d)
        except Exception:
            try:
                from maix import nn  # type: ignore

                raw_d = self._depth_model.get_depth(cam_img, fit_mode)
                if raw_d is None:
                    return None
                return nn.tensor_to_numpy_float32(raw_d)
            except Exception:
                return None

    def _detect_pose(self, cam_img) -> Optional[PoseKeypoints]:
        if self._pose_model is None or cam_img is None:
            return None
        try:
            objs = self._pose_model.detect(cam_img, conf_th=0.45, iou_th=0.45, keypoint_th=0.4)
            if not objs:
                return None
            best = max(objs, key=lambda o: int(getattr(o, "w", 0)) * int(getattr(o, "h", 0)))
            bbox = (int(best.x), int(best.y), int(best.w), int(best.h))
            pts = getattr(best, "points", ())
            return parse_yolo11_pose_points(pts, bbox=bbox, score=float(getattr(best, "score", 0.0)))
        except Exception:
            return None

    def run_dry_simulation(self) -> int:
        t0 = time.monotonic()
        for step in range(4):
            phase = step * 0.45
            hs = self.horizon.update(
                roll_deg=0.4 if step < 3 else 2.6,
                pitch_deg=-2.5,
                acc=(0.0, 0.0, 1.0 if step != 2 else 1.42),
                gyro=(0.0, 0.0, 0.0),
                timestamp=t0 + step * 0.2,
            )
            pose, depth = build_demo_pose_and_depth(phase)
            self.guard.evaluate(pose, image_width=640, image_height=480, depth_map=depth, horizon_ok=hs.level_ok, pitch_ok=hs.pitch_ok)
            if hs.shutter_shock:
                self._capture_moment(TriggerSource.IMU_SHOCK, use_vlm=False)
        if not self.slate.entries:
            self._capture_moment(TriggerSource.TOUCH, use_vlm=False)
        if self.smoke_sec > 0:
            time.sleep(min(0.15, self.smoke_sec))
        return 0

    def run(self) -> int:
        busy_ctx = BusyLock(self.cfg.busy_lock_path) if (HAS_MAIX and not self.dry_run) else None
        if busy_ctx is not None:
            busy_ctx.acquire()
        try:
            if self.enable_http:
                self._tool_server = create_director_server(
                    self.bridge,
                    host=DEFAULT_HOST,
                    port=self.tool_port,
                    auth_token=self._tool_token,
                )
                self._tool_server.start()
                self._slate_server = create_slate_http_server(
                    self.slate,
                    host="0.0.0.0",
                    port=self.slate_port,
                )
                self._slate_server.start()

            if not HAS_MAIX or self.dry_run:
                return self.run_dry_simulation()

            self._open_hardware()
            from maix import app, image  # type: ignore

            canvas = image.Image(SCREEN_WIDTH, SCREEN_HEIGHT, image.Format.FMT_RGB888)
            fit_mode = image.Fit.FIT_CONTAIN
            start_ts = time.monotonic()
            fps_meter = FpsMeter(window_sec=0.4)
            last_touch_ts = 0.0
            fps = 0.0
            saved = False
            cached_depth = None

            while self._running and not app.need_exit():
                now = time.monotonic()
                fps = fps_meter.tick(now)
                self._frame_counter += 1

                if self.smoke_sec > 0 and (now - start_ts) >= self.smoke_sec:
                    break

                cam_img = self._cam.read() if self._cam is not None else None
                if cam_img is not None and (self._frame_counter % 3 == 0):
                    try:
                        jpg = cam_img.to_jpeg(quality=82)
                        with self._jpeg_lock:
                            self._last_jpeg = jpg.to_bytes()
                    except Exception:
                        pass

                hs: Optional[HorizonState] = None
                if self.imu is not None:
                    try:
                        hs = self.horizon.poll_tracker()
                    except Exception:
                        hs = None
                if hs is None:
                    hs = self.horizon.update(roll_deg=0.0, pitch_deg=-2.0, timestamp=now)

                pose = self._detect_pose(cam_img)
                is_demo = False
                if pose is not None:
                    if self.depth_enabled and (cached_depth is None or self._frame_counter % 3 == 0):
                        cached_depth = self._extract_depth_map(cam_img, fit_mode)
                    depth_map = cached_depth if self.depth_enabled else None
                else:
                    want_demo = (self._pose_model is None) or (self.smoke_sec > 0)
                    pose, depth_map = build_demo_pose_and_depth(now - start_ts) if want_demo else (None, None)
                    is_demo = pose is not None

                metrics = self.guard.evaluate(
                    pose,
                    image_width=640,
                    image_height=480,
                    depth_map=depth_map,
                    horizon_ok=hs.level_ok,
                    pitch_ok=hs.pitch_ok,
                )

                if hs.shutter_shock:
                    self._capture_moment(TriggerSource.IMU_SHOCK)
                elif self.guard.shutter_gate.update(metrics.all_green and not is_demo, now):
                    self._capture_moment(TriggerSource.AUTO_GREEN)

                ev = self._key_watcher.poll()
                if ev is not None and ev[0] == KEY_FN_CODE and self._key_watcher.is_fn_press(ev):
                    self._capture_moment(TriggerSource.FUNC_KEY)

                if self._ts is not None:
                    tx, ty, pressed = self._ts.read()
                    if pressed and (now - last_touch_ts) > 0.25:
                        last_touch_ts = now
                        btn = hit_test(self.buttons, tx, ty)
                        if btn is not None:
                            self.handle_action(btn.action)

                banner = self._flash_banner if now < self._flash_until else ""
                render_lens_frame(
                    canvas,
                    cam_img,
                    hs,
                    metrics,
                    self.buttons,
                    scene_label=f"{self.slate.scene}-{self.slate.shot}",
                    slate_count=len(self.slate.entries),
                    slate_port=self.slate_port,
                    director_msg=self.bridge.director_message,
                    depth_enabled=self.depth_enabled,
                    is_demo=is_demo,
                    green_progress=self.guard.shutter_gate.progress(now),
                    fps=fps,
                    flash_banner=banner,
                    feedback=self.feedback,
                    toast=self.toast,
                    now_ts=now,
                )
                if self._disp is not None:
                    self._disp.show(canvas)

                if self.save_frame and not saved and (now - start_ts) >= min(2.0, max(0.3, self.smoke_sec * 0.6)):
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
    parser = argparse.ArgumentParser(description="PineLens Pro — 热靴 6 轴物理构图仪与影视场记卡")
    parser.add_argument("--dry-run", action="store_true", help="纯安全演练模式（无需松果硬件）")
    parser.add_argument("--no-http", action="store_true", help="禁用 O5 与场记 HTTP 服务")
    parser.add_argument("--no-depth", action="store_true", help="禁用 DepthAnything 景深杂物分离")
    parser.add_argument("--enable-hid-shutter", action="store_true", help="开启 USB HID 音量键手机快门（默认关闭）")
    parser.add_argument("--slate-port", type=int, default=DEFAULT_SLATE_PORT, help="局域网场记下载页端口")
    parser.add_argument("--tool-port", type=int, default=DEFAULT_PORT, help="O5 本地 HTTP Tool 端口")
    parser.add_argument("--slate-dir", default="", help="场记 CSV/EDL 与截帧导出目录")
    parser.add_argument("--smoke-sec", type=float, default=0.0, help="无人值守烟雾运行秒数")
    parser.add_argument("--save-frame", default="", help="保存 HUD 截图路径")
    return parser.parse_args(argv)


def main(argv: Optional[List[str]] = None) -> int:
    args = parse_args(argv)
    app = PineLensApp(
        dry_run=args.dry_run,
        smoke_sec=args.smoke_sec,
        save_frame=args.save_frame,
        enable_http=not args.no_http,
        enable_depth=not args.no_depth,
        enable_hid_shutter=args.enable_hid_shutter,
        slate_port=args.slate_port,
        tool_port=args.tool_port,
        slate_dir=args.slate_dir,
    )
    return app.run()


if __name__ == "__main__":
    sys.exit(main())
