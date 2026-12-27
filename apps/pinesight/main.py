"""PineSight Pro 主程序（640×480 实景雷达 HUD / 纯深度热力双视图 + 3D 手-物对齐 + Odradek 雷达）。

严格硬件红线：
1. 加载 `MeloTTS` 前必须经 `AiIspGuard` 关闭 `ai_isp=0`，退出 `finally` 自动恢复。
2. 单声卡分时调度（`card 0 Subdevices: 1/1`）：离线快脑态独占声卡跑声纳 / `MeloTTS`，
   切入云端语义问答时显式释放离线音频句柄。
3. 暗夜快速逼近时驱动 B25 补光灯高频 PWM 频闪反向警示来车，退出 `finally` 必熄灯。
4. 目标深度与手心深度严格来自同一 `YOLO26Depth` 张量，绝不混用 `HandLandmarks` 深度轴。
5. UI 全量使用 MaixPy 原生 `sourcehansans` 字体，绝不在板端调用 Pillow 渲染文字。
"""

from __future__ import annotations

import argparse
import math
import sys
import tempfile
import threading
import time
from enum import Enum
from pathlib import Path
from typing import Any, List, Optional, Tuple

_APP_DIR = Path(__file__).resolve().parent
_CANDIDATE_ROOT = _APP_DIR.parent.parent
if str(_CANDIDATE_ROOT) not in sys.path and (_CANDIDATE_ROOT / "pinecore").is_dir():
    sys.path.insert(0, str(_CANDIDATE_ROOT))
if str(_APP_DIR) not in sys.path:
    sys.path.insert(0, str(_APP_DIR))

from pinecore.audio_bus import AudioBus, AudioMode  # noqa: E402
from pinecore.config import MAP_MODELS, MODEL_PATHS, load_config  # noqa: E402
from pinecore.hardware import (  # noqa: E402
    AiIspGuard,
    BusyLock,
    FillLight,
    HAS_MAIX,
    ImuTracker,
    KEY_FN_CODE,
    SideKeyWatcher,
)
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
    from .depth_corridor import (
        CorridorFrame,
        CorridorZone,
        DepthCorridorAnalyzer,
        SyntheticDepthField,
        distance_to_turbo_rgb,
        render_depth_pseudocolor_grid,
    )
    from .hand_guide import HandGuideResult, TargetBox, compute_hand_object_alignment, extract_hand_2d_points
    from .odradek_radar import OdradekRadar, RadarState, generate_sonar_beep_wav
    from .ttc_engine import AuditLogger, RiskLevel, TtcDecision, TtcEngine
else:  # pragma: no cover - MaixApp 独立脚本启动路径
    from depth_corridor import (  # type: ignore
        CorridorFrame,
        CorridorZone,
        DepthCorridorAnalyzer,
        SyntheticDepthField,
        distance_to_turbo_rgb,
        render_depth_pseudocolor_grid,
    )
    from hand_guide import HandGuideResult, TargetBox, compute_hand_object_alignment, extract_hand_2d_points  # type: ignore
    from odradek_radar import OdradekRadar, RadarState, generate_sonar_beep_wav  # type: ignore
    from ttc_engine import AuditLogger, RiskLevel, TtcDecision, TtcEngine  # type: ignore


SIGHT_ACCENT = APP_ACCENTS["pinesight"]
VIEW_RECT = Rect(x=0, y=46, w=640, h=306)
INFO_RECT = Rect(x=10, y=358, w=620, h=46)


class SightMode(str, Enum):
    """PineSight Pro 四种运行时模式。"""

    CORRIDOR = "corridor"
    HAND_GUIDE = "hand_guide"
    ODRADECK = "odradek"
    CLOUD_QA = "cloud_qa"

    @property
    def label(self) -> str:
        return {
            SightMode.CORRIDOR: "防撞走廊",
            SightMode.HAND_GUIDE: "手物对齐",
            SightMode.ODRADECK: "雷达寻物",
            SightMode.CLOUD_QA: "云端问答",
        }[self]

    def next_offline(self) -> "SightMode":
        order = (SightMode.CORRIDOR, SightMode.HAND_GUIDE, SightMode.ODRADECK)
        if self not in order:
            return SightMode.CORRIDOR
        return order[(order.index(self) + 1) % len(order)]


class CorridorView(str, Enum):
    """防撞走廊显示视图：默认实景+雷达 HUD，可一键切纯深度热力图。"""

    HUD = "hud"
    DEPTH = "depth"

    @property
    def label(self) -> str:
        return "实景HUD" if self == CorridorView.HUD else "深度热力"

    def toggle(self) -> "CorridorView":
        return CorridorView.DEPTH if self == CorridorView.HUD else CorridorView.HUD


def build_ui_buttons() -> List[Rect]:
    return layout_bottom_bar(
        [
            ("切模式", "cycle_mode"),
            ("视图", "toggle_view"),
            ("误报反馈", "false_positive"),
            ("问云端", "cloud_qa"),
            ("退出", "quit"),
        ],
        width=SCREEN_WIDTH,
        height=SCREEN_HEIGHT,
        bar_height=58,
        margin=10,
        gap=8,
    )


def _first_line(text: str, max_cols: float) -> str:
    lines = wrap_text(text, max_cols=max_cols, max_lines=1)
    return lines[0] if lines else ""


def _safe_text(canvas, x: int, y: int, text: str, rgb: Tuple[int, int, int], *, scale: float = 0.74) -> None:
    if canvas is None or not HAS_MAIX:
        return
    clean = str(text or "")
    if not clean:
        return
    canvas.draw_string(int(x), int(y), clean, color=make_color(rgb), scale=float(scale))


def _risk_color(level: RiskLevel) -> Tuple[int, int, int]:
    if level == RiskLevel.STOP:
        return THEME["danger"]
    if level == RiskLevel.CAUTION:
        return THEME["warn"]
    return THEME["ok"]


def _map_y_to_view(y_src: float, src_h: int = 480) -> int:
    ratio = max(0.0, min(1.0, float(y_src) / max(1, src_h)))
    return VIEW_RECT.y + round(ratio * VIEW_RECT.h)


def _estimate_luma(cam_img) -> float:
    """低开销估算环境亮度（0..255），失败返回默认中性值 128。"""
    if cam_img is None or not HAS_MAIX:
        return 128.0
    try:
        small = cam_img.resize(16, 12)
        if hasattr(small, "get_statistics"):
            st = small.get_statistics()
            if hasattr(st, "l_mean"):
                return max(0.0, min(255.0, float(st.l_mean()) * 2.55))
        raw = small.to_bytes()
        if raw:
            step = max(1, len(raw) // 96)
            vals = raw[::step]
            return float(sum(vals)) / len(vals)
    except Exception:
        pass
    return 128.0


def _draw_arrow_head(canvas, x1: int, y1: int, x2: int, y2: int, color_rgb: Tuple[int, int, int], size: int = 12) -> None:
    dx = float(x2 - x1)
    dy = float(y2 - y1)
    dist = math.hypot(dx, dy)
    if dist < 8.0:
        return
    ux, uy = dx / dist, dy / dist
    px, py = -uy, ux
    ax = round(x2 - ux * size + px * size * 0.55)
    ay = round(y2 - uy * size + py * size * 0.55)
    bx = round(x2 - ux * size - px * size * 0.55)
    by = round(y2 - uy * size - py * size * 0.55)
    col = make_color(color_rgb)
    canvas.draw_line(x2, y2, ax, ay, color=col, thickness=3)
    canvas.draw_line(x2, y2, bx, by, color=col, thickness=3)


def _draw_threat_gauge(canvas, decision: Optional[TtcDecision]) -> None:
    """在视窗底部绘制紧凑航电 3 段距离/TTC 威胁槽（零遮挡中央主体）。"""
    gw = 360
    gh = 26
    gx = (SCREEN_WIDTH - gw) // 2
    gy = VIEW_RECT.y2 - gh - 8
    draw_rounded_rect(canvas, gx, gy, gw, gh, 13, fill=THEME["surface"], border=THEME["border"], border_thickness=1)

    risk = decision.overall_risk if decision is not None else RiskLevel.CLEAR
    # 3 段航电威胁灯槽（绿/琥珀/红）
    seg_x = gx + 12
    seg_y = gy + 8
    seg_w = 34
    seg_h = 10
    for idx, (lvl, active_col) in enumerate(
        ((RiskLevel.CLEAR, THEME["ok"]), (RiskLevel.CAUTION, THEME["warn"]), (RiskLevel.STOP, THEME["danger"]))
    ):
        lit = risk.rank >= lvl.rank
        col = active_col if lit else THEME["surface_hi"]
        draw_rounded_rect(canvas, seg_x + idx * (seg_w + 4), seg_y, seg_w, seg_h, 4, fill=col)

    zone_lbl = decision.primary_zone.label if (decision and decision.primary_zone) else "前方"
    ttc_txt = (
        f"TTC {decision.min_ttc_sec:.1f}s"
        if (decision is not None and math.isfinite(decision.min_ttc_sec))
        else "TTC --"
    )
    info = f"{zone_lbl} · {risk.label} · {ttc_txt}"
    _safe_text(canvas, seg_x + 120, gy + 5, info, _risk_color(risk) if risk != RiskLevel.CLEAR else THEME["text"], scale=0.66)


def _draw_depth_legend(canvas) -> None:
    """在纯深度热力图右上角绘制近红→远蓝紧凑色带图例。"""
    lx = SCREEN_WIDTH - 146
    ly = VIEW_RECT.y + 8
    draw_rounded_rect(canvas, lx, ly, 138, 22, 11, fill=THEME["surface"], border=THEME["border"], border_thickness=1)
    _safe_text(canvas, lx + 8, ly + 3, "近", THEME["danger"], scale=0.60)
    bar_x = lx + 28
    bar_w = 82
    steps = 14
    sw = max(2, bar_w // steps)
    for i in range(steps):
        d = 0.35 + (i / max(1, steps - 1)) * 4.65
        canvas.draw_rect(bar_x + i * sw, ly + 7, sw, 8, color=make_color(distance_to_turbo_rgb(d)), thickness=-1)
    _safe_text(canvas, lx + 114, ly + 3, "远", (96, 165, 250), scale=0.60)


def render_sight_frame(
    canvas,
    cam_img,
    depth_model,
    depth_tensor,
    mode: SightMode,
    corridor: Optional[CorridorFrame],
    decision: Optional[TtcDecision],
    hand_result: Optional[HandGuideResult],
    radar_state: Optional[RadarState],
    buttons: List[Rect],
    *,
    info_text: str,
    audit_count: int = 0,
    fp_count: int = 0,
    fps: float = 0.0,
    cloud_answer: str = "",
    fit: Any = None,
    view_mode: CorridorView = CorridorView.HUD,
    feedback: Optional[TouchFeedback] = None,
    toast: Optional[ToastBanner] = None,
    now_ts: Optional[float] = None,
) -> None:
    """绘制 640×480 高对比度 PineSight Pro 战术雷达 HUD（零 Pillow、绝不遮死实景画面）。"""
    if canvas is None or not HAS_MAIX:
        return
    from maix import image  # type: ignore

    ts = time.monotonic() if now_ts is None else float(now_ts)
    canvas.draw_rect(0, 0, SCREEN_WIDTH, SCREEN_HEIGHT, color=make_color(THEME["bg"]), thickness=-1)

    # 顶栏：雷达青碧竖标 + 模式胶囊 + 模式对应状态胶囊 + 视图/频闪 + FPS
    risk_lvl = decision.overall_risk if decision is not None else RiskLevel.CLEAR
    r_col = _risk_color(risk_lvl)
    strobe_on = bool(decision and decision.strobe.enabled)

    if mode == SightMode.CLOUD_QA:
        st_txt, st_col = ("问答就绪", THEME["ok"]) if "正在询问" not in cloud_answer else ("思考中", SIGHT_ACCENT)
    elif mode == SightMode.HAND_GUIDE:
        if hand_result and hand_result.ok and hand_result.aligned:
            st_txt, st_col = "已对齐", THEME["ok"]
        elif hand_result and hand_result.ok:
            st_txt, st_col = "引导中", THEME["warn"]
        else:
            st_txt, st_col = "待伸手", THEME["muted"]
    elif mode == SightMode.ODRADECK:
        if radar_state and radar_state.locked:
            st_txt, st_col = "已锁定", THEME["ok"] if radar_state.distance_m > 0.8 else THEME["danger"]
        else:
            st_txt, st_col = "雷达搜寻", SIGHT_ACCENT
    else:
        st_txt, st_col = risk_lvl.label, r_col

    pills = [
        {
            "text": mode.label,
            "fill": THEME["surface_alt"],
            "border": SIGHT_ACCENT,
            "fg": SIGHT_ACCENT,
            "scale": 0.70,
        },
        {
            "text": st_txt,
            "fill": THEME["surface_alt"],
            "border": st_col,
            "fg": st_col,
            "dot_rgb": st_col,
            "scale": 0.70,
        },
    ]
    if strobe_on and mode == SightMode.CORRIDOR:
        pills.append(
            {
                "text": "暗夜频闪",
                "fill": THEME["warn"],
                "border": THEME["warn"],
                "fg": (10, 13, 18),
                "scale": 0.68,
            }
        )
    elif mode == SightMode.CORRIDOR:
        pills.append(
            {
                "text": view_mode.label,
                "fill": THEME["surface_alt"],
                "border": SIGHT_ACCENT if view_mode == CorridorView.DEPTH else THEME["border"],
                "fg": SIGHT_ACCENT if view_mode == CorridorView.DEPTH else THEME["text"],
                "scale": 0.68,
            }
        )

    draw_top_bar(
        canvas,
        "PineSight Pro",
        accent=SIGHT_ACCENT,
        pills=pills,
        fps=fps,
        height=46,
    )

    # 主视窗底色
    canvas.draw_rect(VIEW_RECT.x, VIEW_RECT.y, VIEW_RECT.w, VIEW_RECT.h, color=make_color(THEME["black"]), thickness=-1)

    if mode == SightMode.CORRIDOR:
        if view_mode == CorridorView.DEPTH and depth_model is not None and depth_tensor is not None:
            render_depth_pseudocolor_grid(
                depth_model,
                depth_tensor,
                canvas,
                view_x=VIEW_RECT.x,
                view_y=VIEW_RECT.y,
                view_w=VIEW_RECT.w,
                view_h=VIEW_RECT.h,
                image_width=640,
                image_height=480,
                cols=16,
                rows=8,
                fit=fit,
            )
            _draw_depth_legend(canvas)
        else:
            # 默认 HUD 视图：清晰保留真实摄像头画面，绝不铺满不透明色块！
            if cam_img is not None:
                resized = cam_img.resize(VIEW_RECT.w, VIEW_RECT.h, fit=image.Fit.FIT_COVER)
                canvas.draw_image(VIEW_RECT.x, VIEW_RECT.y, resized)
            else:
                _safe_text(canvas, VIEW_RECT.w // 2 - 58, VIEW_RECT.y + VIEW_RECT.h // 2 - 10, "等待摄像头画面…", THEME["muted"], scale=0.8)
            if view_mode == CorridorView.DEPTH:
                # 若选了 depth 但当前无真实深度模型（合成演练），显示轻量提示
                draw_pill(
                    canvas,
                    SCREEN_WIDTH - 116,
                    VIEW_RECT.y + 8,
                    108,
                    22,
                    "无深度张量",
                    fill=THEME["surface"],
                    border=THEME["warn"],
                    fg=THEME["warn"],
                    scale=0.62,
                )

        if corridor is not None and corridor.is_synthetic:
            draw_pill(
                canvas,
                10,
                VIEW_RECT.y + 8,
                84,
                22,
                "演练深度",
                fill=THEME["warn"],
                border=THEME["warn"],
                fg=(10, 13, 18),
                scale=0.64,
            )

        # 5 区 L 型安全角标框 + 深炭黑圆角距离徽章（含状态光点与米数）
        if corridor is not None:
            for zone, box in corridor.layout.boxes.items():
                vx1 = box.x1 + 2
                vx2 = box.x2 - 2
                vy1 = _map_y_to_view(box.y1, corridor.layout.height) + 2
                vy2 = _map_y_to_view(box.y2, corridor.layout.height) - 2
                vw = max(12, vx2 - vx1)
                vh = max(12, vy2 - vy1)
                z_dec = decision.zones.get(zone) if decision is not None else None
                z_risk = z_dec.confirmed_risk if z_dec is not None else RiskLevel.CLEAR
                z_col = _risk_color(z_risk)
                # 用精致 L 型角标替代满屏粗方框，留足间距避免相邻扇区粘连
                draw_viewfinder_corners(
                    canvas,
                    vx1,
                    vy1,
                    vw,
                    vh,
                    color=z_col,
                    length=14 if z_risk == RiskLevel.CLEAR else 20,
                    thickness=2 if z_risk != RiskLevel.STOP else 3,
                    inset=5,
                )
                reading = corridor.readings.get(zone)
                d_txt = "--" if (reading is None or not math.isfinite(reading.min_distance_m)) else f"{reading.min_distance_m:.1f}m"
                tag = f"{zone.label}!落差" if (reading is not None and reading.drop_off_risk) else f"{zone.label} {d_txt}"
                badge_w = 104 if (reading is not None and reading.drop_off_risk) else 94
                # 按扇区空间方位居中定位徽章，一眼区分 头顶/左/中/右/台阶
                badge_x = max(8, min(SCREEN_WIDTH - badge_w - 8, vx1 + (vw - badge_w) // 2))
                if zone == CorridorZone.OVERHEAD:
                    badge_y = vy1 + 8
                elif zone == CorridorZone.GROUND:
                    badge_y = min(VIEW_RECT.y2 - 64, vy1 + 10)
                else:
                    badge_y = vy1 + 12
                draw_pill(
                    canvas,
                    badge_x,
                    badge_y,
                    badge_w,
                    22,
                    tag,
                    fill=THEME["bg"],
                    border=z_col,
                    fg=THEME["text"],
                    dot_rgb=z_col,
                    scale=0.66,
                )

        _draw_threat_gauge(canvas, decision)

    elif mode == SightMode.HAND_GUIDE:
        if cam_img is not None:
            resized = cam_img.resize(VIEW_RECT.w, VIEW_RECT.h, fit=image.Fit.FIT_COVER)
            canvas.draw_image(VIEW_RECT.x, VIEW_RECT.y, resized)
        if hand_result is not None:
            ox, oy = hand_result.obj_px[0], _map_y_to_view(hand_result.obj_px[1], 480)
            draw_viewfinder_corners(canvas, ox - 32, oy - 28, 64, 56, color=SIGHT_ACCENT, length=14, thickness=2)
            draw_pill(
                canvas,
                max(6, min(SCREEN_WIDTH - 64, ox - 28)),
                max(VIEW_RECT.y + 6, oy - 54),
                56,
                20,
                "目标",
                fill=THEME["surface"],
                border=SIGHT_ACCENT,
                fg=SIGHT_ACCENT,
                scale=0.62,
            )
            if hand_result.ok and hand_result.hand_px[0] >= 0:
                hx, hy = hand_result.hand_px[0], _map_y_to_view(hand_result.hand_px[1], 480)
                arrow_col = THEME["ok"] if hand_result.aligned else THEME["warn"]
                canvas.draw_circle(hx, hy, 14, color=make_color(arrow_col), thickness=1)
                canvas.draw_circle(hx, hy, 7, color=make_color(arrow_col), thickness=2)
                canvas.draw_line(hx, hy, ox, oy, color=make_color(arrow_col), thickness=3)
                _draw_arrow_head(canvas, hx, hy, ox, oy, arrow_col, size=12)
                guide_txt = f"{hand_result.speech_text}  (dX{hand_result.dx_cm:+.0f} dY{hand_result.dy_cm:+.0f} dZ{hand_result.dz_cm:+.0f}cm)"
                draw_pill(
                    canvas,
                    90,
                    VIEW_RECT.y + 10,
                    460,
                    28,
                    _first_line(guide_txt, 38.0),
                    fill=THEME["surface"],
                    border=arrow_col,
                    fg=THEME["text"],
                    dot_rgb=arrow_col,
                    scale=0.68,
                )
            else:
                draw_pill(
                    canvas,
                    190,
                    VIEW_RECT.y + 10,
                    260,
                    28,
                    "请将手掌伸入取景窗",
                    fill=THEME["surface"],
                    border=THEME["border"],
                    fg=THEME["muted"],
                    dot_rgb=THEME["muted"],
                    scale=0.70,
                )

    elif mode == SightMode.ODRADECK:
        if cam_img is not None:
            resized = cam_img.resize(VIEW_RECT.w, VIEW_RECT.h, fit=image.Fit.FIT_COVER)
            canvas.draw_image(VIEW_RECT.x, VIEW_RECT.y, resized)
        if radar_state is not None:
            rx, ry = radar_state.reticle_xy[0], _map_y_to_view(radar_state.reticle_xy[1], 480)
            ring_col = THEME["danger"] if (radar_state.locked and radar_state.distance_m <= 0.8) else SIGHT_ACCENT
            pulse_r = 52 + round(4 * math.sin(ts * 6.0))
            canvas.draw_circle(rx, ry, pulse_r, color=make_color(ring_col), thickness=1)
            canvas.draw_circle(rx, ry, 28, color=make_color(ring_col), thickness=2)
            # 12 方向双环刻度线
            for i in range(12):
                ang = i * (math.pi / 6.0)
                r_in = 42 if i % 3 == 0 else 46
                r_out = 58 if i % 3 == 0 else 53
                x1 = rx + round(r_in * math.cos(ang))
                y1 = ry + round(r_in * math.sin(ang))
                x2 = rx + round(r_out * math.cos(ang))
                y2 = ry + round(r_out * math.sin(ang))
                canvas.draw_line(x1, y1, x2, y2, color=make_color(ring_col), thickness=2 if i % 3 == 0 else 1)
            # 内十字
            canvas.draw_line(rx - 18, ry, rx - 6, ry, color=make_color(ring_col), thickness=2)
            canvas.draw_line(rx + 6, ry, rx + 18, ry, color=make_color(ring_col), thickness=2)
            canvas.draw_line(rx, ry - 18, rx, ry - 6, color=make_color(ring_col), thickness=2)
            canvas.draw_line(rx, ry + 6, rx, ry + 18, color=make_color(ring_col), thickness=2)
            draw_viewfinder_corners(canvas, rx - 64, ry - 64, 128, 128, color=ring_col, length=12, thickness=1)

            draw_pill(
                canvas,
                12,
                VIEW_RECT.y + 10,
                296,
                28,
                _first_line(radar_state.mode_label, 21.0),
                fill=THEME["surface"],
                border=ring_col,
                fg=THEME["text"],
                dot_rgb=ring_col,
                scale=0.68,
            )
            if math.isfinite(radar_state.distance_m):
                d_ratio = 1.0 - max(0.0, min(1.0, (radar_state.distance_m - 0.35) / 3.65))
                draw_rounded_rect(canvas, 12, VIEW_RECT.y2 - 36, 210, 26, 8, fill=THEME["surface"], border=THEME["border"])
                _safe_text(canvas, 20, VIEW_RECT.y2 - 31, f"{radar_state.distance_m:.2f}m", ring_col, scale=0.68)
                draw_progress_bar(canvas, 78, VIEW_RECT.y2 - 27, 132, 8, d_ratio, fill_rgb=ring_col, track_rgb=THEME["surface_hi"])

    else:  # CLOUD_QA 气泡卡片
        draw_rounded_rect(
            canvas,
            22,
            VIEW_RECT.y + 16,
            SCREEN_WIDTH - 44,
            VIEW_RECT.h - 32,
            14,
            fill=THEME["surface"],
            border=SIGHT_ACCENT,
            border_thickness=1,
        )
        draw_pill(
            canvas,
            38,
            VIEW_RECT.y + 30,
            246,
            26,
            "声卡已安全让出 · 云端语义问答",
            fill=THEME["surface_alt"],
            border=THEME["ok"],
            fg=THEME["ok"],
            dot_rgb=THEME["ok"],
            scale=0.68,
        )
        # 气泡正文区
        draw_rounded_rect(
            canvas,
            38,
            VIEW_RECT.y + 68,
            SCREEN_WIDTH - 76,
            VIEW_RECT.h - 102,
            10,
            fill=THEME["bg"],
            border=THEME["border_soft"],
        )
        body = cloud_answer or "点击「问云端」拍照提问；按「切模式」立即回到断网防撞快脑。"
        y_cur = VIEW_RECT.y + 84
        for line in wrap_text(body, max_cols=56.0, max_lines=6):
            _safe_text(canvas, 54, y_cur, line, THEME["text"], scale=0.78)
            y_cur += 28

    # 圆角信息条 y=358..404
    draw_rounded_rect(
        canvas,
        INFO_RECT.x,
        INFO_RECT.y,
        INFO_RECT.w,
        INFO_RECT.h,
        9,
        fill=THEME["surface"],
        border=THEME["border_soft"],
        border_thickness=1,
    )
    canvas.draw_circle(INFO_RECT.x + 16, INFO_RECT.y + 14, 4, color=make_color(st_col), thickness=-1)
    _safe_text(canvas, INFO_RECT.x + 28, INFO_RECT.y + 5, _first_line(info_text, max_cols=34.0), THEME["text"], scale=0.76)
    _safe_text(canvas, INFO_RECT.x + 28, INFO_RECT.y + 25, f"审计 {audit_count} 条  ·  误报样本 {fp_count} 条", THEME["muted"], scale=0.66)
    if mode == SightMode.CLOUD_QA:
        sensor_tag, sensor_col = "声卡已让出", THEME["ok"]
    elif corridor is not None and corridor.is_synthetic:
        sensor_tag, sensor_col = "演练深度", THEME["warn"]
    elif strobe_on:
        sensor_tag, sensor_col = "B25爆闪", THEME["warn"]
    else:
        sensor_tag, sensor_col = "深度在线", SIGHT_ACCENT
    draw_pill(
        canvas,
        INFO_RECT.x2 - 110,
        INFO_RECT.y + 11,
        98,
        24,
        sensor_tag,
        fill=THEME["surface_alt"],
        border=THEME["border"],
        fg=sensor_col,
        scale=0.66,
    )

    # 底栏克制化按钮
    for btn in buttons:
        is_pressed = bool(feedback and feedback.is_pressed(btn.action, ts))
        if btn.action == "false_positive":
            draw_button(canvas, btn, variant="danger_outline", accent=THEME["warn"], pressed=is_pressed)
        elif btn.action == "cloud_qa":
            draw_button(canvas, btn, variant="primary", accent=SIGHT_ACCENT, pressed=is_pressed)
        elif btn.action == "toggle_view":
            lbl = "实景HUD" if view_mode == CorridorView.DEPTH else "深度图"
            v_btn = Rect(btn.x, btn.y, btn.w, btn.h, label=lbl, action=btn.action)
            draw_button(
                canvas,
                v_btn,
                variant="active" if view_mode == CorridorView.DEPTH else "secondary",
                accent=SIGHT_ACCENT,
                pressed=is_pressed,
            )
        elif btn.action == "quit":
            draw_button(canvas, btn, variant="danger_outline", accent=THEME["danger"], pressed=is_pressed)
        else:
            draw_button(canvas, btn, variant="secondary", accent=SIGHT_ACCENT, pressed=is_pressed)

    if toast is not None:
        draw_toast(canvas, toast, now=ts, y=56)


class PineSightApp:
    """PineSight Pro 运行控制器（管理双视图、单声卡分时切换、AI-ISP 保护与 B25 频闪）。"""

    def __init__(
        self,
        *,
        dry_run: bool = False,
        initial_mode: SightMode = SightMode.CORRIDOR,
        initial_view: CorridorView = CorridorView.HUD,
        smoke_sec: float = 0.0,
        save_frame: str = "",
        audit_log_path: str = "",
    ) -> None:
        self.cfg = load_config()
        self.dry_run = bool(dry_run)
        self.mode = initial_mode
        self.view_mode = initial_view
        self.smoke_sec = max(0.0, float(smoke_sec))
        self.save_frame = save_frame.strip()

        default_log = audit_log_path.strip() or (
            str(Path(tempfile.gettempdir()) / "pinesight_audit.jsonl") if self.dry_run else "/tmp/pinesight_audit.jsonl"
        )
        self.audit = AuditLogger(default_log)
        self.corridor_analyzer = DepthCorridorAnalyzer(width=640, height=480)
        self.ttc_engine = TtcEngine(audit_logger=self.audit)
        self.radar = OdradekRadar(width=640, height=480)
        self.audio_bus = AudioBus(ai_isp_guard_factory=AiIspGuard)
        self.fill_light = FillLight()
        self.map_client = MapClient(self.cfg, timeout_sec=18.0) if (self.cfg.has_map_key and not self.dry_run) else None
        self.buttons = build_ui_buttons()
        self.feedback = TouchFeedback(0.18)
        self.toast = ToastBanner(1.8)

        self._target_box = TargetBox(label="目标物", x=270, y=190, w=100, h=100, image_width=640, image_height=480)
        self._running = True
        self._cloud_busy = False
        self._cloud_answer = ""
        self._last_tts_ts = -1e9
        self._last_sonar_ts = -1e9
        self._tts_lock = threading.Lock()
        self._sonar_lock = threading.Lock()
        self._beep_wav = Path(tempfile.gettempdir()) / "pinesight_sonar.wav"
        self._melotts_obj = None
        self._tts_player = None

        self._cam = None
        self._disp = None
        self._ts = None
        self._depth_model = None
        self._hand_model = None
        self._imu: Optional[ImuTracker] = None
        self._key_watcher = SideKeyWatcher()

    def _teardown_melotts_only(self) -> None:
        player = self._tts_player
        self._tts_player = None
        if player is not None:
            try:
                if hasattr(player, "reset"):
                    player.reset(False)
                elif hasattr(player, "stop"):
                    player.stop()
            except Exception:
                pass
        if self._melotts_obj is not None:
            try:
                if hasattr(self._melotts_obj, "stop"):
                    self._melotts_obj.stop()
            except Exception:
                pass
            self._melotts_obj = None

    def _release_offline_audio(self) -> None:
        self._teardown_melotts_only()
        self.audio_bus.force_release(reason="yield_to_cloud")

    def _speak_offline_tts(self, text: str) -> None:
        if not self.cfg.tts_enabled or self.dry_run or not HAS_MAIX:
            return
        if self.mode == SightMode.CLOUD_QA:
            return
        model_path = MODEL_PATHS.get("melotts_zh", "/root/models/melotts/melotts-zh.mud")
        if not Path(model_path).is_file():
            return
        if not self._tts_lock.acquire(blocking=False):
            return
        try:
            now = time.monotonic()
            if (now - self._last_tts_ts) < 2.2:
                return
            self._last_tts_ts = now
            with self.audio_bus.mode_guard(
                AudioMode.OFFLINE_TTS,
                "pinesight_tts",
                on_yield=self._teardown_melotts_only,
                allow_preempt=True,
                disable_ai_isp=True,
            ):
                from maix import audio, nn  # type: ignore

                if self._melotts_obj is None:
                    self._melotts_obj = nn.MeloTTS(model=model_path, speed=0.85, language="zh")
                if hasattr(self._melotts_obj, "infer"):
                    pcm = self._melotts_obj.infer(text, output_pcm=True)
                    player = audio.Player(sample_rate=44100)
                    self._tts_player = player
                    try:
                        if hasattr(player, "volume"):
                            player.volume(80)
                        player.play(pcm)
                    finally:
                        if hasattr(player, "reset"):
                            player.reset(False)
                        self._tts_player = None
                        del player
                elif hasattr(self._melotts_obj, "infer_and_play"):
                    self._melotts_obj.infer_and_play(text)
        except Exception:
            self._teardown_melotts_only()
        finally:
            self._tts_lock.release()

    def _play_sonar_pulse(self, freq_hz: float, duration_ms: int) -> None:
        if self.dry_run or not HAS_MAIX or self.mode == SightMode.CLOUD_QA:
            return
        if not self._sonar_lock.acquire(blocking=False):
            return
        try:
            generate_sonar_beep_wav(self._beep_wav, freq_hz=freq_hz, duration_ms=duration_ms)
            self.audio_bus.play_wav(str(self._beep_wav), owner="pinesight_sonar", volume=65)
        except Exception:
            return
        finally:
            self._sonar_lock.release()

    def _trigger_cloud_qa(self, cam_img) -> None:
        if self._cloud_busy:
            self.toast.show("云端提问进行中…", "info")
            return
        self._release_offline_audio()
        self.mode = SightMode.CLOUD_QA
        self.toast.show("声卡已让出，进入云端问答", "info")
        if self.map_client is None or cam_img is None:
            self._cloud_answer = "离线模式或未配置 MAP API Key；无法发起云端语义问答，请切回断网防撞模式。"
            return
        try:
            jpeg = cam_img.to_jpeg(quality=80).to_bytes()
        except Exception:
            self._cloud_answer = "画面编码失败，请重试。"
            return

        self._cloud_busy = True
        self._cloud_answer = "正在询问云端语义大脑..."

        def _worker() -> None:
            try:
                with self.audio_bus.mode_guard(AudioMode.ONLINE_O5, "pinesight_cloud", allow_preempt=True):
                    ans = self.map_client.chat_vision(
                        jpeg,
                        "请用不超过50个汉字告诉视障/夜间行人：正前方是什么障碍或物品，是否有风险。",
                        model=MAP_MODELS["vision_pro"],
                        enable_thinking=False,
                        max_tokens=160,
                    )
                    self._cloud_answer = ans
                    self.toast.show("云端语义回答已返回", "ok")
            except Exception as exc:
                self._cloud_answer = f"云端请求失败: {type(exc).__name__}"
                self.toast.show(f"云端异常: {type(exc).__name__}", "danger")
            finally:
                self._cloud_busy = False

        threading.Thread(target=_worker, daemon=True, name="pinesight-cloud-qa").start()

    def handle_action(self, action: str, cam_img=None) -> None:
        self.feedback.trigger(action)
        if action == "cycle_mode":
            if self.mode == SightMode.CLOUD_QA:
                self.audio_bus.release("pinesight_cloud")
                self.mode = SightMode.CORRIDOR
            else:
                self.mode = self.mode.next_offline()
            self.toast.show(f"已切至 {self.mode.label}", "info")
        elif action == "toggle_view":
            self.view_mode = self.view_mode.toggle()
            if self.mode != SightMode.CORRIDOR:
                self.mode = SightMode.CORRIDOR
            self.toast.show(f"已切换为 {self.view_mode.label}", "info")
        elif action == "lock_target":
            if self.mode == SightMode.ODRADECK:
                self.radar.cycle_target()
                self.toast.show("已切换雷达目标词表", "info")
            else:
                self._target_box = TargetBox(label="中心目标", x=260, y=180, w=120, h=120, image_width=640, image_height=480)
                self.toast.show("已重新锁定中心目标", "ok")
        elif action == "false_positive":
            zone = self.ttc_engine.last_decision.primary_zone if self.ttc_engine.last_decision else None
            self.audit.record_false_positive(zone=zone, note="touch_button_feedback")
            self.toast.show(f"已记录误报样本 #{self.audit.feedback_count}", "warn")
        elif action == "cloud_qa":
            self._trigger_cloud_qa(cam_img)
        elif action == "quit":
            self._running = False

    def _open_hardware(self) -> None:
        if not HAS_MAIX or self.dry_run:
            return
        from maix import camera, display, nn, touchscreen  # type: ignore

        load_board_font(name="sourcehansans", path=self.cfg.font_path, size=20, set_default=True)
        self._cam = camera.Camera(640, 480)
        self._disp = display.Display()
        self._ts = touchscreen.TouchScreen()
        self._key_watcher.open()
        self.fill_light.open()

        try:
            self._imu = ImuTracker(kp=2.0, ki=0.01)
            self._imu.open()
        except Exception:
            self._imu = None

        depth_path = MODEL_PATHS["yolo26_depth"]
        if Path(depth_path).is_file():
            self._depth_model = nn.YOLO26Depth(depth_path, dual_buff=True)

        hand_path = MODEL_PATHS["hand_landmarks"]
        if Path(hand_path).is_file():
            try:
                self._hand_model = nn.HandLandmarks(hand_path)
            except Exception:
                self._hand_model = None

        self.radar.try_load_board_model()

    def _close_hardware(self) -> None:
        self._release_offline_audio()
        self.fill_light.off()
        self._key_watcher.close()
        for attr in ("_cam", "_disp", "_ts", "_depth_model", "_hand_model"):
            setattr(self, attr, None)

    def _update_strobe_light(self, decision: Optional[TtcDecision], radar_state: Optional[RadarState], now: float) -> None:
        if self.dry_run:
            return
        if self.mode == SightMode.ODRADECK and radar_state is not None and radar_state.pulse.active:
            period = max(0.12, radar_state.pulse.interval_sec)
            phase = (now % period) < min(0.06, period * 0.4)
            self.fill_light.set_duty(radar_state.pulse.light_duty if phase else 0.0)
            return
        if decision is not None and decision.strobe.enabled and decision.strobe.freq_hz > 0:
            period = 1.0 / decision.strobe.freq_hz
            phase = (now % period) < (period * 0.5)
            self.fill_light.set_duty(decision.strobe.duty_pct if phase else 0.0)
            return
        self.fill_light.off()

    def run_dry_simulation(self) -> int:
        fake_depth = SyntheticDepthField()
        t0 = time.monotonic()
        for step in range(5):
            d_front = max(0.45, 2.8 - step * 0.42)
            tensor = {"left": 3.5, "center": d_front, "right": 3.2, "overhead": 2.9, "ground": 1.6}
            frame = self.corridor_analyzer.analyze(
                fake_depth,
                tensor,
                timestamp=t0 + step * 0.3,
                pitch_deg=1.5,
                roll_deg=-2.0,
                ambient_luma=35.0,
                is_synthetic=True,
            )
            self.ttc_engine.update(frame, gyro=(0.1, 0.0, 0.0))
        self.audit.record_false_positive(zone=CorridorZone.CENTER, note="dry_run_smoke")
        demo_tensor = {"center": 0.9}
        _ = compute_hand_object_alignment(
            fake_depth,
            demo_tensor,
            self._target_box,
            [(0.45, 0.55), (0.46, 0.52), (0.47, 0.50), (0.48, 0.50), (0.49, 0.49), (0.44, 0.50)],
        )
        _ = self.radar.update(None, fake_depth, {"center": 1.35}, roll_deg=1.0, pitch_deg=-1.0)
        if self.smoke_sec > 0:
            time.sleep(min(0.2, self.smoke_sec))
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
            fit_mode = image.Fit.FIT_CONTAIN
            start_ts = time.monotonic()
            fps_meter = FpsMeter(window_sec=0.4)
            last_touch_ts = 0.0
            fps = 0.0
            saved = False
            fallback_depth = SyntheticDepthField()

            while self._running and not app.need_exit():
                now = time.monotonic()
                fps = fps_meter.tick(now)

                if self.smoke_sec > 0 and (now - start_ts) >= self.smoke_sec:
                    break

                cam_img = self._cam.read() if self._cam is not None else None
                pitch_deg, roll_deg = 0.0, 0.0
                gyro = (0.0, 0.0, 0.0)
                if self._imu is not None:
                    try:
                        s = self._imu.read()
                        pitch_deg, roll_deg = s.pitch_deg, s.roll_deg
                        gyro = s.gyro
                    except Exception:
                        pass

                ev = self._key_watcher.poll()
                if ev is not None and ev[0] == KEY_FN_CODE and self._key_watcher.is_fn_press(ev):
                    self.handle_action("cycle_mode", cam_img=cam_img)

                if self._ts is not None:
                    tx, ty, pressed = self._ts.read()
                    if pressed and (now - last_touch_ts) > 0.25:
                        last_touch_ts = now
                        btn = hit_test(self.buttons, tx, ty)
                        if btn is not None:
                            self.handle_action(btn.action, cam_img=cam_img)

                depth_tensor = None
                active_depth_model = self._depth_model
                if active_depth_model is not None and cam_img is not None:
                    try:
                        depth_tensor = active_depth_model.get_depth(cam_img, fit_mode)
                    except Exception:
                        depth_tensor = None
                if depth_tensor is None:
                    active_depth_model = fallback_depth
                    depth_tensor = {"left": 3.0, "center": 2.6, "right": 3.1, "overhead": 2.8, "ground": 1.6}

                luma = _estimate_luma(cam_img)
                corridor = self.corridor_analyzer.analyze(
                    active_depth_model,
                    depth_tensor,
                    timestamp=now,
                    pitch_deg=pitch_deg,
                    roll_deg=roll_deg,
                    ambient_luma=luma,
                    is_synthetic=(active_depth_model is fallback_depth),
                )
                decision = self.ttc_engine.update(corridor, gyro=gyro)

                hand_res: Optional[HandGuideResult] = None
                radar_state: Optional[RadarState] = None
                info_text = decision.summary_text

                if self.mode == SightMode.HAND_GUIDE:
                    lms: List[Tuple[float, float]] = []
                    if self._hand_model is not None and cam_img is not None:
                        try:
                            hands = self._hand_model.detect(cam_img, conf_th=0.5, iou_th=0.45, landmarks_rel=False)
                            if hands:
                                lms = extract_hand_2d_points(hands[0].points)
                        except Exception:
                            lms = []
                    hand_res = compute_hand_object_alignment(
                        active_depth_model,
                        depth_tensor,
                        self._target_box,
                        lms,
                        fit=fit_mode if active_depth_model is self._depth_model else None,
                        normalized=False,
                    )
                    info_text = hand_res.speech_text
                    if hand_res.ok and not self._tts_lock.locked() and (now - self._last_tts_ts) >= 2.2:
                        threading.Thread(target=self._speak_offline_tts, args=(hand_res.speech_text,), daemon=True).start()

                elif self.mode == SightMode.ODRADECK:
                    radar_state = self.radar.update(
                        cam_img,
                        active_depth_model,
                        depth_tensor,
                        roll_deg=roll_deg,
                        pitch_deg=pitch_deg,
                        fit=fit_mode if active_depth_model is self._depth_model else None,
                    )
                    info_text = radar_state.status_hint
                    if not self._sonar_lock.locked() and self.radar.should_emit_beep(radar_state.pulse, now):
                        threading.Thread(
                            target=self._play_sonar_pulse,
                            args=(radar_state.pulse.tone_hz, radar_state.pulse.duration_ms),
                            daemon=True,
                        ).start()

                elif self.mode == SightMode.CORRIDOR:
                    if (
                        decision.alert_zones
                        and decision.overall_risk == RiskLevel.STOP
                        and not self._tts_lock.locked()
                        and (now - self._last_tts_ts) >= 2.2
                    ):
                        threading.Thread(target=self._speak_offline_tts, args=(decision.summary_text,), daemon=True).start()

                elif self.mode == SightMode.CLOUD_QA:
                    info_text = "云端问答中" if self._cloud_busy else "点击「切模式」返回断网快脑"

                self._update_strobe_light(decision, radar_state, now)

                render_sight_frame(
                    canvas,
                    cam_img,
                    active_depth_model if active_depth_model is self._depth_model else None,
                    depth_tensor if active_depth_model is self._depth_model else None,
                    self.mode,
                    corridor,
                    decision,
                    hand_res,
                    radar_state,
                    self.buttons,
                    info_text=info_text,
                    audit_count=self.audit.records_written,
                    fp_count=self.audit.feedback_count,
                    fps=fps,
                    cloud_answer=self._cloud_answer,
                    fit=fit_mode if active_depth_model is self._depth_model else None,
                    view_mode=self.view_mode,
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
    parser = argparse.ArgumentParser(description="PineSight Pro — 断网救命 TTC 碰撞引擎与 3D 手物对齐")
    parser.add_argument("--mode", default="corridor", choices=("corridor", "hand_guide", "odradek", "cloud_qa"))
    parser.add_argument("--view", default="hud", choices=("hud", "depth"), help="防撞走廊视图: hud(实景+雷达) / depth(纯深度热力)")
    parser.add_argument("--dry-run", action="store_true", help="纯安全演练模式（无需松果硬件）")
    parser.add_argument("--smoke-sec", type=float, default=0.0, help="无人值守烟雾运行秒数（>0 自动退出）")
    parser.add_argument("--save-frame", default="", help="保存 HUD 截图路径")
    parser.add_argument("--audit-log", default="", help="JSONL 审计日志输出路径")
    return parser.parse_args(argv)


def main(argv: Optional[List[str]] = None) -> int:
    args = parse_args(argv)
    app = PineSightApp(
        dry_run=args.dry_run,
        initial_mode=SightMode(args.mode),
        initial_view=CorridorView(args.view),
        smoke_sec=args.smoke_sec,
        save_frame=args.save_frame,
        audit_log_path=args.audit_log,
    )
    return app.run()


if __name__ == "__main__":
    sys.exit(main())
