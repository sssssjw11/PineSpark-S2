"""PineLink 主程序（640×480 电光紫罗兰深石墨 HUD · 双视图：跨端控机 + 50 GB 随身 AI SkyDrive）。

特性：
- 无线 ADB 主引擎 + USB/BLE 免驱 HID 备用双引擎路由；
- 3 步流转进度条（看物 → 审单 → 控机）+ 高危步骤强审单确认门控；
- 内置 `:8785` 手机端零安装 AI SkyDrive（流式 64 KiB 上传、SHA-256 去重秒传、远程拍图、AI 标签）；
- 纯 Python 原生矩阵二维码（零 Pillow），手机相机扫码免装 App 直连；
- 侧面 `[Fn]` 键（`431`）与 IMU 猛甩物理急停回桌面 + `B25` 闪灯。
"""

from __future__ import annotations

import argparse
import errno
import os
import sys
import threading
import time
from pathlib import Path
from typing import Any, Dict, List, Optional, Tuple

_APP_DIR = Path(__file__).resolve().parent
_CANDIDATE_ROOT = _APP_DIR.parent.parent
if str(_CANDIDATE_ROOT) not in sys.path and (_CANDIDATE_ROOT / "pinecore").is_dir():
    sys.path.insert(0, str(_CANDIDATE_ROOT))
if str(_APP_DIR) not in sys.path:
    sys.path.insert(0, str(_APP_DIR))

from pinecore.config import load_config  # noqa: E402
from pinecore.hardware import (  # noqa: E402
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
    from .adb_engine import WirelessAdbEngine
    from .hid_engine import AndroidHidEngine, BleHidStatusProbe, DualPhoneTransport, ENGINE_MODES
    from .o5_tools import DEFAULT_HOST, DEFAULT_PORT, create_link_o5_server
    from .qr_matrix import encode_qr_matrix
    from .safety_guard import LinkSnapshot, LinkState, SafetyGuard
    from .skydrive_hub import (
        DEFAULT_VAULT_DIR,
        DEFAULT_WEB_HOST,
        DEFAULT_WEB_PORT,
        SkyDriveVault,
        VaultItem,
        create_skydrive_server,
        detect_lan_ipv4,
    )
    from .voice_planner import DEMO_SCENARIOS, PhoneActionStep, VoiceVisionPlanner, build_demo_plan, plan_offline
else:  # pragma: no cover - MaixApp 独立脚本启动路径
    from adb_engine import WirelessAdbEngine  # type: ignore
    from hid_engine import AndroidHidEngine, BleHidStatusProbe, DualPhoneTransport, ENGINE_MODES  # type: ignore
    from o5_tools import DEFAULT_HOST, DEFAULT_PORT, create_link_o5_server  # type: ignore
    from qr_matrix import encode_qr_matrix  # type: ignore
    from safety_guard import LinkSnapshot, LinkState, SafetyGuard  # type: ignore
    from skydrive_hub import (  # type: ignore
        DEFAULT_VAULT_DIR,
        DEFAULT_WEB_HOST,
        DEFAULT_WEB_PORT,
        SkyDriveVault,
        VaultItem,
        create_skydrive_server,
        detect_lan_ipv4,
    )
    from voice_planner import DEMO_SCENARIOS, PhoneActionStep, VoiceVisionPlanner, build_demo_plan, plan_offline  # type: ignore

LINK_ACCENT = APP_ACCENTS["pinelink"]
VIEW_MODES = ("control", "skydrive")

# 640×480 零重叠黄金双卡布局：300 + 6 + 314 = 620px
PREVIEW_RECT = Rect(x=10, y=52, w=300, h=244)
PANEL_RECT = Rect(x=316, y=52, w=314, h=244)
INFO_RECT = Rect(x=10, y=302, w=620, h=44)

_STEP_LABELS = ("看物", "审单", "控机")


def build_ui_buttons(view_mode: str = "control") -> Tuple[List[Rect], List[Rect]]:
    """按当前视图生成 `(中排 5 键, 底排 4 键)` 触控布局。"""
    mid_row = layout_bottom_bar(
        [
            ("搜同款", "demo_taobao"),
            ("存名片", "demo_contact"),
            ("云盘码", "toggle_skydrive"),
            ("切引擎", "cycle_engine"),
            ("退出", "quit"),
        ],
        width=SCREEN_WIDTH,
        height=414,
        bar_height=46,
        margin=10,
        gap=8,
    )
    if view_mode == "skydrive":
        bottom_items = [
            ("拍入云盘", "snap_vault"),
            ("备份相册", "sync_photos"),
            ("返回控机", "view_control"),
            ("急停回家", "abort"),
        ]
    else:
        bottom_items = [
            ("扫实物", "scan"),
            ("快捷宏", "quick_macro"),
            ("确认执行", "confirm"),
            ("急停回家", "abort"),
        ]
    bottom_row = layout_bottom_bar(
        bottom_items,
        width=SCREEN_WIDTH,
        height=SCREEN_HEIGHT,
        bar_height=58,
        margin=10,
        gap=10,
    )
    return mid_row, bottom_row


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


def _state_badge(state: LinkState) -> Tuple[str, Tuple[int, int, int]]:
    mapping = {
        LinkState.IDLE: ("待机", THEME["muted"]),
        LinkState.PLANNING: ("规划中", LINK_ACCENT),
        LinkState.REVIEW: ("待执行", LINK_ACCENT),
        LinkState.CONFIRM_REQUIRED: ("待确认", THEME["warn"]),
        LinkState.EXECUTING: ("执行中", THEME["ok"]),
        LinkState.DONE: ("已完成", THEME["ok"]),
        LinkState.ABORTED: ("已急停", THEME["danger"]),
        LinkState.ERROR: ("异常", THEME["danger"]),
    }
    return mapping.get(state, (state.value, THEME["muted"]))


def _step_index(state: LinkState) -> int:
    if state in (LinkState.IDLE, LinkState.PLANNING):
        return 0
    if state in (LinkState.REVIEW, LinkState.CONFIRM_REQUIRED):
        return 1
    if state in (LinkState.EXECUTING, LinkState.DONE):
        return 2
    return -1


def _tone_color(tone: str) -> Tuple[int, int, int]:
    if tone == "ok":
        return THEME["ok"]
    if tone == "warn":
        return THEME["warn"]
    if tone == "danger":
        return THEME["danger"]
    return LINK_ACCENT


def _draw_3step_bar(canvas, x: int, y: int, w: int, state: LinkState) -> None:
    active_idx = _step_index(state)
    is_aborted = state in (LinkState.ABORTED, LinkState.ERROR)
    seg_w = w // 3
    cy = y + 8
    start_cx = x + seg_w // 2
    end_cx = x + seg_w * 2 + seg_w // 2
    canvas.draw_line(start_cx, cy, end_cx, cy, color=make_color(THEME["border"]), thickness=2)
    if active_idx > 0 and not is_aborted:
        done_cx = x + seg_w * active_idx + seg_w // 2
        line_col = THEME["ok"] if state == LinkState.DONE else LINK_ACCENT
        canvas.draw_line(start_cx, cy, done_cx, cy, color=make_color(line_col), thickness=2)

    for idx, label in enumerate(_STEP_LABELS):
        cx = x + idx * seg_w + seg_w // 2
        if is_aborted:
            dot_col = THEME["danger"] if idx == 0 else THEME["border"]
            txt_col = THEME["danger"] if idx == 0 else THEME["muted"]
        elif state == LinkState.DONE or (active_idx >= 0 and idx < active_idx):
            dot_col = THEME["ok"]
            txt_col = THEME["ok"]
        elif idx == active_idx:
            dot_col = THEME["warn"] if state == LinkState.CONFIRM_REQUIRED else LINK_ACCENT
            txt_col = THEME["text"]
        else:
            dot_col = THEME["surface_hi"]
            txt_col = THEME["muted"]
        canvas.draw_circle(cx, cy, 6, color=make_color(dot_col), thickness=-1)
        if idx == active_idx and not is_aborted:
            canvas.draw_circle(cx, cy, 8, color=make_color(dot_col), thickness=1)
        _safe_text(canvas, cx - 13, cy + 9, label, txt_col, scale=0.60)


def _draw_native_qr_card(canvas, rect: Rect, matrix: Optional[List[List[bool]]], url_text: str) -> None:
    """在左卡居中绘制高对比纯白圆角静区卡片 + 纯黑整像素原生 QR 矩阵。"""
    draw_rounded_rect(
        canvas,
        rect.x - 1,
        rect.y - 1,
        rect.w + 2,
        rect.h + 2,
        10,
        fill=THEME["surface"],
        border=LINK_ACCENT,
        border_thickness=1,
    )
    if matrix:
        n = len(matrix)
        # 为纯白静区预留左右上下 >= 3~4 模块宽度，整像素缩放确保锐利无抗锯齿
        card_side = 196
        card_x = rect.x + (rect.w - card_side) // 2
        card_y = rect.y + 10
        draw_rounded_rect(canvas, card_x, card_y, card_side, card_side, 10, fill=THEME["white"])

        mod_px = max(3, min(7, (card_side - 28) // n))
        qr_px = mod_px * n
        ox = card_x + (card_side - qr_px) // 2
        oy = card_y + (card_side - qr_px) // 2
        black = make_color(THEME["black"])
        for r, row in enumerate(matrix):
            y0 = oy + r * mod_px
            c = 0
            while c < n:
                if row[c]:
                    c_start = c
                    while c < n and row[c]:
                        c += 1
                    # 水平游程合并矩形，绘制速度提升 3×
                    canvas.draw_rect(ox + c_start * mod_px, y0, (c - c_start) * mod_px, mod_px, color=black, thickness=-1)
                else:
                    c += 1
    else:
        _safe_text(canvas, rect.x + 88, rect.y + 106, "二维码准备中", THEME["muted"], scale=0.76)

    # 卡片下方高对比网址胶囊
    draw_pill(
        canvas,
        rect.x + 14,
        rect.y2 - 30,
        rect.w - 28,
        22,
        _first_line(url_text, 30.0),
        fill=THEME["bg"],
        border=LINK_ACCENT,
        fg=LINK_ACCENT,
        dot_rgb=THEME["ok"],
        scale=0.64,
    )


def _draw_skydrive_panel(canvas, rect: Rect, quota: Dict[str, Any], recent_items: List[VaultItem]) -> None:
    """在右卡绘制 50 GB 随身 AI SkyDrive 容量仪表与最近文件列表。"""
    draw_rounded_rect(canvas, rect.x, rect.y, rect.w, rect.h, 10, fill=THEME["surface"], border=THEME["border"], border_thickness=1)
    _safe_text(canvas, rect.x + 14, rect.y + 12, "50GB 随身 AI 云盘", LINK_ACCENT, scale=0.80)
    free_gb = float(quota.get("free_gb", 0.0))
    total_gb = float(quota.get("total_gb", 58.0))
    used_pct = float(quota.get("used_pct", 15.0))
    count = int(quota.get("item_count", 0))
    vault_mb = float(quota.get("vault_used_mb", 0.0))

    draw_pill(
        canvas,
        rect.x2 - 86,
        rect.y + 10,
        74,
        22,
        f"余{free_gb:.1f}G",
        fill=THEME["surface_alt"],
        border=THEME["ok"],
        fg=THEME["ok"],
        dot_rgb=THEME["ok"],
        scale=0.62,
    )
    draw_progress_bar(
        canvas,
        rect.x + 14,
        rect.y + 42,
        rect.w - 28,
        10,
        used_pct / 100.0,
        track_rgb=THEME["bg"],
        fill_rgb=LINK_ACCENT,
        border_rgb=THEME["border_soft"],
    )
    stat_txt = f"总{total_gb:.1f}G · 已归档 {count} 项 ({vault_mb:.1f}MB)"
    _safe_text(canvas, rect.x + 14, rect.y + 58, _first_line(stat_txt, 38.0), THEME["muted"], scale=0.62)
    canvas.draw_line(rect.x + 12, rect.y + 78, rect.x2 - 12, rect.y + 78, color=make_color(THEME["border_soft"]), thickness=1)

    row_y = rect.y + 86
    if not recent_items:
        _safe_text(canvas, rect.x + 16, row_y + 12, "暂无入库文件", THEME["text"], scale=0.72)
        _safe_text(canvas, rect.x + 16, row_y + 38, "1. 手机相机扫左侧二维码直连", THEME["muted"], scale=0.64)
        _safe_text(canvas, rect.x + 16, row_y + 60, "2. 点「拍入云盘」实时存镜头帧", THEME["muted"], scale=0.64)
        _safe_text(canvas, rect.x + 16, row_y + 82, "3. 网页端可一键 AI 打标签检索", THEME["muted"], scale=0.64)
        return

    src_map = {"cam_snap": ("[实拍]", LINK_ACCENT), "phone_upload": ("[手机]", THEME["ok"]), "adb_backup": ("[ADB]", THEME["warn"])}
    for it in recent_items[:4]:
        tag_txt, tag_col = src_map.get(it.source, ("[文件]", THEME["muted"]))
        draw_rounded_rect(canvas, rect.x + 10, row_y, rect.w - 20, 30, 6, fill=THEME["surface_alt"])
        draw_rounded_rect(canvas, rect.x + 10, row_y + 4, 3, 22, 2, fill=tag_col)
        _safe_text(canvas, rect.x + 18, row_y + 7, tag_txt, tag_col, scale=0.62)
        _safe_text(canvas, rect.x + 62, row_y + 7, _first_line(it.display_name, 22.0), THEME["text"], scale=0.64)
        row_y += 36


def render_link_frame(
    canvas,
    cam_img,
    snap: LinkSnapshot,
    mid_buttons: List[Rect],
    bottom_buttons: List[Rect],
    *,
    view_mode: str = "control",
    qr_matrix: Optional[List[List[bool]]] = None,
    skydrive_url: str = "",
    quota: Optional[Dict[str, Any]] = None,
    recent_items: Optional[List[VaultItem]] = None,
    feedback: Optional[TouchFeedback] = None,
    toast: Optional[ToastBanner] = None,
    now_ts: Optional[float] = None,
    fps: Optional[float] = None,
) -> None:
    """绘制 640×480 电光紫罗兰深石墨双视图 HUD。"""
    if canvas is None or not HAS_MAIX:
        return
    from maix import image  # type: ignore

    ts = time.monotonic() if now_ts is None else float(now_ts)
    canvas.draw_rect(0, 0, SCREEN_WIDTH, SCREEN_HEIGHT, color=make_color(THEME["bg"]), thickness=-1)

    eng_col = _tone_color(snap.engine_tone)
    st_txt, st_col = ("云盘在线", THEME["ok"]) if view_mode == "skydrive" else _state_badge(snap.state)
    pills = [
        {
            "text": snap.engine_label,
            "fill": THEME["surface_alt"],
            "border": eng_col,
            "fg": eng_col,
            "dot_rgb": eng_col,
            "scale": 0.68,
        },
        {
            "text": st_txt,
            "fill": THEME["surface_alt"],
            "border": st_col,
            "fg": st_col,
            "dot_rgb": st_col,
            "scale": 0.68,
        },
    ]
    if snap.is_demo and view_mode == "control":
        pills.append(
            {
                "text": "DEMO",
                "w": 46,
                "fill": THEME["surface_alt"],
                "border": THEME["warn"],
                "fg": THEME["warn"],
                "scale": 0.62,
            }
        )
    draw_top_bar(
        canvas,
        "PineLink",
        accent=LINK_ACCENT,
        pills=pills,
        fn_hint="[Fn]",
        fps=fps if (fps is not None and fps > 0) else None,
        height=44,
    )

    eff_quota = quota or {}
    if view_mode == "skydrive":
        _draw_native_qr_card(canvas, PREVIEW_RECT, qr_matrix, skydrive_url or "http://127.0.0.1:8785")
        _draw_skydrive_panel(canvas, PANEL_RECT, eff_quota, list(recent_items or ()))
    else:
        # 左侧 300×244 圆角实时取景窗
        frame_border = (
            THEME["warn"]
            if snap.state == LinkState.CONFIRM_REQUIRED
            else (THEME["danger"] if snap.state == LinkState.ABORTED else THEME["border"])
        )
        draw_rounded_rect(
            canvas,
            PREVIEW_RECT.x - 1,
            PREVIEW_RECT.y - 1,
            PREVIEW_RECT.w + 2,
            PREVIEW_RECT.h + 2,
            10,
            fill=THEME["black"],
            border=frame_border,
            border_thickness=2 if snap.state in (LinkState.CONFIRM_REQUIRED, LinkState.ABORTED) else 1,
        )
        if cam_img is not None:
            resized = cam_img.resize(PREVIEW_RECT.w - 4, PREVIEW_RECT.h - 4, fit=image.Fit.FIT_COVER)
            canvas.draw_image(PREVIEW_RECT.x + 2, PREVIEW_RECT.y + 2, resized)
        else:
            cx = PREVIEW_RECT.x + PREVIEW_RECT.w // 2
            cy = PREVIEW_RECT.y + PREVIEW_RECT.h // 2
            canvas.draw_circle(cx, cy, 34, color=make_color(THEME["border_soft"]), thickness=1)
            canvas.draw_line(cx - 22, cy, cx + 22, cy, color=make_color(LINK_ACCENT), thickness=1)
            canvas.draw_line(cx, cy - 22, cx, cy + 22, color=make_color(LINK_ACCENT), thickness=1)
            _safe_text(canvas, cx - 44, cy + 44, "跨端视觉取景", THEME["muted"], scale=0.72)

        corner_col = THEME["warn"] if snap.state == LinkState.CONFIRM_REQUIRED else (THEME["danger"] if snap.state == LinkState.ABORTED else LINK_ACCENT)
        draw_viewfinder_corners(
            canvas,
            PREVIEW_RECT.x,
            PREVIEW_RECT.y,
            PREVIEW_RECT.w,
            PREVIEW_RECT.h,
            color=corner_col,
            length=18,
            thickness=2,
            inset=8,
        )

        if snap.state == LinkState.PLANNING:
            sy = PREVIEW_RECT.y + 12 + round(((ts * 0.9) % 1.0) * (PREVIEW_RECT.h - 24))
            canvas.draw_line(PREVIEW_RECT.x + 12, sy, PREVIEW_RECT.x2 - 12, sy, color=make_color(LINK_ACCENT), thickness=2)

        obj_txt = _first_line(f"识别: {snap.detected_object}", 18.0)
        draw_pill(
            canvas,
            PREVIEW_RECT.x + 12,
            PREVIEW_RECT.y2 - 31,
            min(PREVIEW_RECT.w - 24, 176),
            22,
            obj_txt,
            fill=THEME["surface"],
            border=LINK_ACCENT if not snap.needs_confirm else THEME["warn"],
            fg=THEME["text"],
            dot_rgb=THEME["warn"] if snap.needs_confirm else LINK_ACCENT,
            scale=0.64,
        )

        # 右侧 314×244 结构化流转卡
        panel_border = THEME["warn"] if snap.state == LinkState.CONFIRM_REQUIRED else (THEME["danger"] if snap.state == LinkState.ABORTED else THEME["border"])
        draw_rounded_rect(
            canvas,
            PANEL_RECT.x,
            PANEL_RECT.y,
            PANEL_RECT.w,
            PANEL_RECT.h,
            10,
            fill=THEME["surface"],
            border=panel_border,
            border_thickness=1,
        )
        _draw_3step_bar(canvas, PANEL_RECT.x + 10, PANEL_RECT.y + 8, PANEL_RECT.w - 20, snap.state)
        canvas.draw_line(
            PANEL_RECT.x + 12,
            PANEL_RECT.y + 42,
            PANEL_RECT.x2 - 12,
            PANEL_RECT.y + 42,
            color=make_color(THEME["border_soft"]),
            thickness=1,
        )
        _safe_text(canvas, PANEL_RECT.x + 12, PANEL_RECT.y + 49, _first_line(snap.title, 26.0), LINK_ACCENT, scale=0.76)

        row_y = PANEL_RECT.y + 76
        for idx, step in enumerate(snap.steps[:4]):
            if row_y + 28 > PANEL_RECT.y2 - 34:
                break
            is_high = step.requires_confirm or step.risk_level == "high"
            stripe_col = THEME["warn"] if is_high else (THEME["ok"] if idx < snap.executed_count else LINK_ACCENT)
            draw_rounded_rect(canvas, PANEL_RECT.x + 10, row_y, PANEL_RECT.w - 20, 28, 6, fill=THEME["surface_alt"])
            draw_rounded_rect(canvas, PANEL_RECT.x + 10, row_y + 3, 3, 22, 2, fill=stripe_col)

            eng_tag = "[HID]" if step.preferred_engine == "hid" else "[ADB]"
            eng_tag_col = THEME["ok"] if step.preferred_engine == "hid" else LINK_ACCENT
            _safe_text(canvas, PANEL_RECT.x + 19, row_y + 6, eng_tag, eng_tag_col, scale=0.64)
            _safe_text(
                canvas,
                PANEL_RECT.x + 62,
                row_y + 6,
                _first_line(step.label, 28.0),
                (253, 224, 158) if is_high else THEME["text"],
                scale=0.68,
            )
            row_y += 34

        if not snap.steps:
            _safe_text(canvas, PANEL_RECT.x + 14, row_y + 6, _first_line(snap.summary, 28.0), THEME["muted"], scale=0.68)

        canvas.draw_line(
            PANEL_RECT.x + 12,
            PANEL_RECT.y2 - 30,
            PANEL_RECT.x2 - 12,
            PANEL_RECT.y2 - 30,
            color=make_color(THEME["border_soft"]),
            thickness=1,
        )
        free_gb = float(eff_quota.get("free_gb", 0.0))
        space_txt = f"余{free_gb:.1f}G" if free_gb > 0 else ("USB已连" if snap.usb_attached else "USB待连")
        ble_compact = snap.ble_detail.replace(" · ", "·").replace("BT 在线", "BT在线").replace("HID 走 ", "HID走")
        foot_txt = f"{space_txt} · {ble_compact}"
        _safe_text(canvas, PANEL_RECT.x + 12, PANEL_RECT.y2 - 22, _first_line(foot_txt, 42.0), THEME["muted"], scale=0.62)

    # 单行信息条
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
    if view_mode == "skydrive":
        draw_pill(
            canvas,
            INFO_RECT.x + 8,
            INFO_RECT.y + 9,
            104,
            26,
            "扫码免安装",
            fill=THEME["surface_alt"],
            border=THEME["ok"],
            fg=THEME["ok"],
            dot_rgb=THEME["ok"],
            scale=0.66,
        )
        _safe_text(canvas, INFO_RECT.x + 120, INFO_RECT.y + 4, "手机相机扫码直连随身云盘，秒传原图与视频", THEME["text"], scale=0.68)
        _safe_text(canvas, INFO_RECT.x + 120, INFO_RECT.y + 23, "支持 SHA-256 秒传去重、AI 自动打标签与网页配对无线 ADB", THEME["muted"], scale=0.64)
    else:
        mode_lbl = {"auto": "自动双引擎", "adb": "纯无线ADB", "hid": "免驱HID"}.get(snap.engine_mode, snap.engine_mode)
        draw_pill(
            canvas,
            INFO_RECT.x + 8,
            INFO_RECT.y + 9,
            104,
            26,
            mode_lbl,
            fill=THEME["surface_alt"],
            border=LINK_ACCENT,
            fg=LINK_ACCENT,
            dot_rgb=eng_col,
            scale=0.66,
        )
        _safe_text(canvas, INFO_RECT.x + 120, INFO_RECT.y + 4, _first_line(snap.summary, 42.0), THEME["text"], scale=0.68)
        _safe_text(canvas, INFO_RECT.x + 120, INFO_RECT.y + 23, _first_line(snap.status_message, 44.0), THEME["muted"], scale=0.66)

    # 中排 5 键
    for btn in mid_buttons:
        is_pressed = bool(feedback and feedback.is_pressed(btn.action, ts))
        if btn.action == "quit":
            draw_button(canvas, btn, variant="danger_outline", accent=THEME["danger"], pressed=is_pressed)
        elif btn.action == "toggle_skydrive":
            draw_button(
                canvas,
                btn,
                variant="active" if view_mode == "skydrive" else "secondary",
                accent=THEME["ok"] if view_mode == "skydrive" else LINK_ACCENT,
                pressed=is_pressed,
            )
        elif btn.action == "cycle_engine":
            draw_button(canvas, btn, variant="active", accent=LINK_ACCENT, pressed=is_pressed)
        else:
            draw_button(canvas, btn, variant="secondary", accent=LINK_ACCENT, pressed=is_pressed)

    # 底排 4 键
    if view_mode == "skydrive":
        for btn in bottom_buttons:
            is_pressed = bool(feedback and feedback.is_pressed(btn.action, ts))
            if btn.action == "snap_vault":
                draw_button(canvas, btn, variant="primary", accent=LINK_ACCENT, pressed=is_pressed)
            elif btn.action == "abort":
                draw_button(canvas, btn, variant="danger_outline", accent=THEME["danger"], pressed=is_pressed)
            else:
                draw_button(canvas, btn, variant="secondary", accent=LINK_ACCENT, pressed=is_pressed)
    else:
        confirm_hot = snap.state in (LinkState.REVIEW, LinkState.CONFIRM_REQUIRED)
        scan_hot = snap.state in (LinkState.IDLE, LinkState.DONE, LinkState.ABORTED, LinkState.ERROR)
        abort_hot = snap.state in (LinkState.EXECUTING, LinkState.ABORTED)
        for btn in bottom_buttons:
            is_pressed = bool(feedback and feedback.is_pressed(btn.action, ts))
            if btn.action == "confirm":
                lbl = "确认控机" if snap.state == LinkState.CONFIRM_REQUIRED else ("立即执行" if snap.state == LinkState.REVIEW else "载入剧本")
                cbtn = Rect(btn.x, btn.y, btn.w, btn.h, label=lbl, action=btn.action)
                cta_col = THEME["warn"] if snap.state == LinkState.CONFIRM_REQUIRED else LINK_ACCENT
                draw_button(canvas, cbtn, variant="primary" if confirm_hot else "secondary", accent=cta_col, pressed=is_pressed)
            elif btn.action == "scan":
                draw_button(canvas, btn, variant="primary" if scan_hot else "secondary", accent=LINK_ACCENT, pressed=is_pressed)
            elif btn.action == "abort":
                draw_button(canvas, btn, variant="primary" if abort_hot else "danger_outline", accent=THEME["danger"], pressed=is_pressed)
            else:
                draw_button(canvas, btn, variant="secondary", accent=LINK_ACCENT, pressed=is_pressed)

    if toast is not None:
        draw_toast(canvas, toast, now=ts, y=260)


class PineLinkApp:
    """PineLink 2.0 运行期主控制器（双引擎控机 + 50 GB 随身 AI SkyDrive）。"""

    def __init__(
        self,
        *,
        dry_run: bool = False,
        engine_mode: str = "auto",
        initial_scenario: str = "pickup",
        view_mode: str = "control",
        port: int = DEFAULT_PORT,
        web_port: int = DEFAULT_WEB_PORT,
        vault_dir: str | Path = DEFAULT_VAULT_DIR,
        smoke_sec: float = 0.0,
        save_frame: str = "",
        enable_http: bool = True,
        enable_web: bool = True,
    ) -> None:
        self.cfg = load_config()
        self.dry_run = bool(dry_run)
        self.port = int(port)
        self.web_port = int(web_port)
        self.smoke_sec = max(0.0, float(smoke_sec))
        self.save_frame = save_frame.strip()
        self.enable_http = bool(enable_http)
        self.enable_web = bool(enable_web)
        self.initial_scenario = initial_scenario if initial_scenario in DEMO_SCENARIOS else "pickup"
        self.view_mode = view_mode if view_mode in VIEW_MODES else "control"

        self.map_client = MapClient(self.cfg, timeout_sec=20.0) if (self.cfg.has_map_key and not self.dry_run) else None
        self.planner = VoiceVisionPlanner(self.map_client)
        self.adb = WirelessAdbEngine(dry_run=self.dry_run)
        self.hid = AndroidHidEngine(dry_run=self.dry_run)
        self.ble_probe = BleHidStatusProbe()
        self.transport = DualPhoneTransport(
            self.adb,
            self.hid,
            ble_probe=self.ble_probe,
            mode=engine_mode if engine_mode in ENGINE_MODES else "auto",
            dry_run=self.dry_run,
        )
        self.vault = SkyDriveVault(vault_dir)
        self._light = FillLight()
        self.guard = SafetyGuard(
            self.transport,
            dry_run=self.dry_run,
            fill_light_fn=self._flash_alert_light,
        )
        self.mid_buttons, self.bottom_buttons = build_ui_buttons(self.view_mode)
        self.feedback = TouchFeedback(0.18)
        self.toast = ToastBanner(1.8)

        self._running = True
        self._last_jpeg: Optional[bytes] = None
        self._last_jpeg_ts = 0.0
        self._jpeg_lock = threading.Lock()
        self._plan_lock = threading.Lock()
        self._o5_server = None
        self._web_server = None
        self._skydrive_url = f"http://{detect_lan_ipv4()}:{self.web_port}"
        self._qr_cache_url = ""
        self._qr_matrix: Optional[List[List[bool]]] = None
        self._quota_cache: Dict[str, Any] = self.vault.get_quota()
        self._quota_ts = 0.0
        self._cam = None
        self._disp = None
        self._ts = None
        self._imu: Optional[ImuTracker] = None
        self._key_watcher = SideKeyWatcher()
        self._o5_token = os.environ.get("PINESPARK_O5_TOKEN", "").strip()
        self._macro_idx = 0
        self._macros = ("下一首", "向上滑刷视频", "拍照", "打开云盘")

    def _get_skydrive_url(self) -> str:
        return self._skydrive_url

    def _ensure_qr_cached(self) -> Optional[List[List[bool]]]:
        url = self._skydrive_url
        if self._qr_matrix is None or self._qr_cache_url != url:
            try:
                self._qr_matrix = encode_qr_matrix(url)
                self._qr_cache_url = url
            except Exception:
                self._qr_matrix = None
        return self._qr_matrix

    def _refresh_quota_cached(self, now_ts: float) -> Dict[str, Any]:
        if (now_ts - self._quota_ts) >= 2.0:
            self._quota_cache = self.vault.get_quota()
            self._quota_ts = now_ts
        return self._quota_cache

    def _set_view(self, mode: str) -> None:
        self.view_mode = mode if mode in VIEW_MODES else "control"
        self.mid_buttons, self.bottom_buttons = build_ui_buttons(self.view_mode)
        if self.view_mode == "skydrive":
            self._ensure_qr_cached()
            self._quota_ts = 0.0

    def _flash_alert_light(self) -> None:
        if self.dry_run or not HAS_MAIX:
            return
        try:
            self._light.pulse(duty=65.0, duration_sec=0.08)
        except Exception:
            pass

    def _capture_jpeg(self) -> Optional[bytes]:
        with self._jpeg_lock:
            return self._last_jpeg

    def _trigger_scan_async(self, *, scenario: Optional[str] = None) -> None:
        if not self._plan_lock.acquire(blocking=False):
            self.toast.show("正在规划中，请稍候", "info")
            return
        self.guard.begin_planning()
        self.toast.show("正在识别画面并规划…", "info")
        jpeg = self._capture_jpeg()
        fallback = scenario or self.initial_scenario

        def _worker() -> None:
            try:
                plan = self.planner.plan_from_vision(jpeg, scenario_fallback=fallback)
                snap = self.guard.submit_plan(plan)
                if snap.needs_confirm:
                    self.toast.show("含高危步骤，请二次确认", "warn")
                else:
                    self.toast.show("已生成跨端计划", "ok")
            except Exception as exc:
                self.guard.set_error(f"规划失败: {type(exc).__name__}")
                self.toast.show(f"规划异常: {type(exc).__name__}", "danger")
            finally:
                self._plan_lock.release()

        threading.Thread(target=_worker, daemon=True, name="pinelink-plan").start()

    def _snap_to_vault(self) -> None:
        jpg = self._capture_jpeg()
        if not jpg and self.dry_run:
            jpg = b"\xff\xd8\xff\xe0\x00\x10JFIF\xff\xd9"
        if not jpg:
            self.toast.show("暂无实时画面帧", "warn")
            return
        try:
            item = self.vault.save_camera_capture(jpg, note="松果屏幕快门直拍")
            self._quota_ts = 0.0
            self.toast.show(f"已存入云盘: {item.display_name}", "ok")
        except Exception as exc:
            self.toast.show(f"入库失败: {type(exc).__name__}", "danger")

    def handle_action(self, action: str) -> None:
        self.feedback.trigger(action)
        if action == "toggle_skydrive":
            self._set_view("control" if self.view_mode == "skydrive" else "skydrive")
            self.toast.show("已展开随身 AI 云盘二维码" if self.view_mode == "skydrive" else "已返回跨端控机视图", "info")
        elif action == "view_control":
            self._set_view("control")
            self.toast.show("已返回跨端控机视图", "info")
        elif action == "snap_vault":
            self._snap_to_vault()
        elif action == "demo_taobao":
            self._set_view("control")
            self.guard.submit_plan(build_demo_plan("taobao"))
            self.toast.show("已载入淘宝搜同款剧本", "info")
        elif action == "demo_contact":
            self._set_view("control")
            self.guard.submit_plan(build_demo_plan("contact"))
            self.toast.show("名片录入需二次确认", "warn")
        elif action == "sync_photos":
            step = PhoneActionStep("backup_photos", "备份最近 5 张照片", {"limit": 5}, preferred_engine="adb")
            res = self.transport.execute_step(step)
            self._quota_ts = 0.0
            self.toast.show(str(res.get("message") or "已尝试同步相册")[:26], "ok" if res.get("ok") else "warn")
        elif action == "cycle_engine":
            new_mode = self.transport.cycle_mode()
            self.toast.show(f"已切换引擎: {new_mode.upper()}", "info")
        elif action == "scan":
            self._trigger_scan_async()
        elif action == "quick_macro":
            cmd = self._macros[self._macro_idx % len(self._macros)]
            self._macro_idx += 1
            plan = plan_offline(cmd)
            if plan.intent_name == "open_skydrive":
                self._set_view("skydrive")
                self.toast.show("快捷宏: 打开 SkyDrive", "ok")
            else:
                self.guard.submit_plan(plan)
                self.toast.show(f"快捷宏: {cmd}", "info")
        elif action == "confirm":
            st = self.guard.state
            if st in (LinkState.REVIEW, LinkState.CONFIRM_REQUIRED):
                self.toast.show("正在执行跨端控机…", "ok")
                threading.Thread(
                    target=lambda: self.guard.execute(confirmed=(st == LinkState.CONFIRM_REQUIRED)),
                    daemon=True,
                    name="pinelink-exec",
                ).start()
            else:
                self.guard.submit_plan(build_demo_plan(self.initial_scenario))
                self.toast.show("已载入跨端演示剧本", "warn")
        elif action == "abort":
            self.guard.abort(reason="touch_abort")
            self.toast.show("已急停并发送回桌面", "danger")
        elif action == "quit":
            self.guard.abort(reason="app_exit")
            self._running = False

    def _handle_fn_key(self) -> None:
        if self.view_mode == "skydrive":
            self._snap_to_vault()
            return
        st = self.guard.state
        if st in (LinkState.IDLE, LinkState.DONE, LinkState.ABORTED, LinkState.ERROR):
            self._trigger_scan_async()
        elif st in (LinkState.REVIEW, LinkState.CONFIRM_REQUIRED):
            self.guard.execute(confirmed=True)
            self.toast.show("[Fn] 已确认执行", "ok")
        elif st == LinkState.EXECUTING:
            self.guard.abort(reason="fn_abort")
            self.toast.show("[Fn] 已急停回桌面", "danger")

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

    def _close_hardware(self) -> None:
        try:
            self._light.off()
        except Exception:
            pass
        for attr in ("_web_server", "_o5_server"):
            srv = getattr(self, attr)
            if srv is not None:
                try:
                    srv.stop()
                finally:
                    setattr(self, attr, None)
        self._key_watcher.close()
        self._imu = None
        for attr in ("_cam", "_disp", "_ts"):
            obj = getattr(self, attr)
            if obj is not None and hasattr(obj, "close"):
                try:
                    obj.close()
                except Exception:
                    pass
            setattr(self, attr, None)

    def _start_o5_server(self) -> None:
        candidates = [self.port]
        if self.port == DEFAULT_PORT:
            candidates.extend([18795, 18796, 0])
        last_exc: Optional[OSError] = None
        for idx, cand_port in enumerate(candidates):
            try:
                srv = create_link_o5_server(
                    self.guard,
                    self.planner,
                    host=DEFAULT_HOST,
                    port=cand_port,
                    capture_jpeg_fn=self._capture_jpeg,
                    auth_token=self._o5_token,
                    plan_lock=self._plan_lock,
                    vault=self.vault,
                    skydrive_url_fn=self._get_skydrive_url,
                )
                srv.start()
                self._o5_server = srv
                self.port = int(srv.port)
                if idx > 0:
                    self.toast.show(f"端口{DEFAULT_PORT}忙，已切至:{self.port}", "warn", 2.4)
                return
            except OSError as exc:
                last_exc = exc
                if exc.errno != errno.EADDRINUSE or idx == len(candidates) - 1:
                    raise
        if last_exc is not None:
            raise last_exc

    def _start_web_server(self) -> None:
        bind_host = "127.0.0.1" if self.dry_run else DEFAULT_WEB_HOST
        candidates = [self.web_port]
        if self.web_port == DEFAULT_WEB_PORT:
            candidates.extend([8795, 8796, 0])
        last_exc: Optional[OSError] = None
        for idx, cand_port in enumerate(candidates):
            try:
                srv = create_skydrive_server(
                    self.vault,
                    self.guard,
                    host=bind_host,
                    port=cand_port,
                    capture_jpeg_fn=self._capture_jpeg,
                    map_client=self.map_client,
                )
                srv.start()
                self._web_server = srv
                self.web_port = int(srv.port)
                self._skydrive_url = srv.url
                self._qr_cache_url = ""
                if idx > 0:
                    self.toast.show(f"云盘端口{DEFAULT_WEB_PORT}忙，切至:{self.web_port}", "warn", 2.4)
                return
            except OSError as exc:
                last_exc = exc
                if exc.errno != errno.EADDRINUSE or idx == len(candidates) - 1:
                    raise
        if last_exc is not None:
            raise last_exc

    def run(self) -> int:
        busy_ctx = BusyLock(self.cfg.busy_lock_path) if (HAS_MAIX and not self.dry_run) else None
        if busy_ctx is not None:
            busy_ctx.acquire()
        try:
            self._open_hardware()
            if self.enable_web:
                self._start_web_server()
            if self.enable_http:
                self._start_o5_server()

            self.guard.submit_plan(build_demo_plan(self.initial_scenario))
            if self.view_mode == "skydrive":
                self._ensure_qr_cached()

            if not HAS_MAIX or self.dry_run:
                deadline = time.monotonic() + (self.smoke_sec if self.smoke_sec > 0 else 0.1)
                while self._running and time.monotonic() < deadline:
                    time.sleep(0.04)
                if self.dry_run:
                    self.guard.execute(confirmed=True, force_dry_run=True)
                return 0

            from maix import app, image  # type: ignore

            canvas = image.Image(SCREEN_WIDTH, SCREEN_HEIGHT, image.Format.FMT_RGB888)
            fps_meter = FpsMeter(window_sec=0.4)
            start_ts = time.monotonic()
            last_touch_ts = 0.0
            saved = False
            while self._running and not app.need_exit():
                now_loop = time.monotonic()
                fps = fps_meter.tick(now_loop)
                if self.smoke_sec > 0 and (now_loop - start_ts) >= self.smoke_sec:
                    break

                cam_img = self._cam.read() if self._cam is not None else None
                if cam_img is not None and (now_loop - self._last_jpeg_ts) >= 0.25:
                    self._last_jpeg_ts = now_loop
                    try:
                        jpg = cam_img.to_jpeg(quality=80)
                        with self._jpeg_lock:
                            self._last_jpeg = jpg.to_bytes()
                    except Exception:
                        pass

                if self._imu is not None:
                    try:
                        s = self._imu.read()
                        if self.guard.feed_imu(s.acc, s.gyro, s.timestamp):
                            self.toast.show("检测到甩机，已急停回桌面", "danger")
                    except Exception:
                        pass

                ev = self._key_watcher.poll()
                if ev is not None and ev[0] == KEY_FN_CODE and self._key_watcher.is_fn_press(ev):
                    self._handle_fn_key()

                if self._ts is not None:
                    tx, ty, pressed = self._ts.read()
                    if pressed and (now_loop - last_touch_ts) > 0.25:
                        last_touch_ts = now_loop
                        btn = hit_test(self.mid_buttons + self.bottom_buttons, tx, ty)
                        if btn is not None:
                            self.handle_action(btn.action)

                snap = self.guard.snapshot()
                quota = self._refresh_quota_cached(now_loop)
                qr_mat = self._ensure_qr_cached() if self.view_mode == "skydrive" else None
                recent = self.vault.list_items(limit=4) if self.view_mode == "skydrive" else []
                render_link_frame(
                    canvas,
                    cam_img,
                    snap,
                    self.mid_buttons,
                    self.bottom_buttons,
                    view_mode=self.view_mode,
                    qr_matrix=qr_mat,
                    skydrive_url=self._skydrive_url,
                    quota=quota,
                    recent_items=recent,
                    feedback=self.feedback,
                    toast=self.toast,
                    now_ts=now_loop,
                    fps=fps,
                )
                if self._disp is not None:
                    self._disp.show(canvas)

                if self.save_frame and not saved and (now_loop - start_ts) >= 1.5:
                    Path(self.save_frame).parent.mkdir(parents=True, exist_ok=True)
                    canvas.save(self.save_frame)
                    saved = True

            if self.save_frame and not saved:
                Path(self.save_frame).parent.mkdir(parents=True, exist_ok=True)
                canvas.save(self.save_frame)
            print(
                f"PINELINK_DONE view={self.view_mode} engine={self.transport.mode} "
                f"port={self.port} web_port={self.web_port} url={self._skydrive_url} "
                f"fps={fps_meter.value:.1f} state={self.guard.state.value}"
            )
            return 0
        finally:
            self._close_hardware()
            if busy_ctx is not None:
                busy_ctx.release()


def parse_args(argv: Optional[List[str]] = None) -> argparse.Namespace:
    parser = argparse.ArgumentParser(description="PineLink 2.0 松果安卓跨端 AI 语音副驾 & 50GB SkyDrive")
    parser.add_argument("--dry-run", action="store_true", help="无硬件演练模式")
    parser.add_argument("--smoke-sec", type=float, default=0.0, help="烟雾测试自动退出秒数")
    parser.add_argument("--save-frame", default="", help="保存 640×480 真机画面路径")
    parser.add_argument("--engine", default="auto", choices=ENGINE_MODES, help="双引擎路由模式")
    parser.add_argument("--scenario", default="pickup", choices=DEMO_SCENARIOS, help="初始零道具剧本")
    parser.add_argument("--view", default="control", choices=VIEW_MODES, help="启动视图 (control|skydrive)")
    parser.add_argument("--port", type=int, default=DEFAULT_PORT, help="本地 O5 HTTP 端口")
    parser.add_argument("--web-port", type=int, default=DEFAULT_WEB_PORT, help="随身 SkyDrive 手机控制台端口")
    parser.add_argument("--vault-dir", default=str(DEFAULT_VAULT_DIR), help="50GB SkyDrive 存储目录")
    parser.add_argument("--no-http", action="store_true", help="禁用本地 O5 HTTP Tool Server")
    parser.add_argument("--no-web", action="store_true", help="禁用 :8785 手机云盘 Web 服务")
    return parser.parse_args(argv)


def main(argv: Optional[List[str]] = None) -> int:
    args = parse_args(argv)
    app_inst = PineLinkApp(
        dry_run=args.dry_run,
        engine_mode=args.engine,
        initial_scenario=args.scenario,
        view_mode=args.view,
        port=args.port,
        web_port=args.web_port,
        vault_dir=args.vault_dir,
        smoke_sec=args.smoke_sec,
        save_frame=args.save_frame,
        enable_http=not args.no_http,
        enable_web=not args.no_web,
    )
    return app_inst.run()


if __name__ == "__main__":
    sys.exit(main())
