"""PineDeck Pro 主程序（640×480 产品级深石墨硬件 HUD + 原生中文字体）。

支持双运行模式：
- 松果真机模式：实时摄像头 + `ImuTracker` 摇晃急停 + 侧面 `Func` 键（431）
  + USB HID 双通道注入 + 本地 `O5ToolServer`（127.0.0.1:18782）+ `BusyLock`
- `--dry-run` / `--smoke-sec` 演练与无人值守烟雾模式：零道具开机即跑，安全保存帧截图。
"""

from __future__ import annotations

import argparse
import errno
import os
import sys
import threading
import time
from pathlib import Path
from typing import List, Optional, Tuple

_APP_DIR = Path(__file__).resolve().parent
_CANDIDATE_ROOT = _APP_DIR.parent.parent
if str(_CANDIDATE_ROOT) not in sys.path and (_CANDIDATE_ROOT / "pinecore").is_dir():
    sys.path.insert(0, str(_CANDIDATE_ROOT))
if str(_APP_DIR) not in sys.path:
    sys.path.insert(0, str(_APP_DIR))

from pinecore.config import load_config  # noqa: E402
from pinecore.hardware import (  # noqa: E402
    BusyLock,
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
    from .o5_tools import DEFAULT_HOST, DEFAULT_PORT, create_o5_server
    from .review_guard import DeckState, ReviewGuard, ReviewSnapshot
    from .vision_extract import DeckMode, VisionExtractor
else:  # pragma: no cover - MaixApp 独立脚本启动路径
    from o5_tools import DEFAULT_HOST, DEFAULT_PORT, create_o5_server  # type: ignore
    from review_guard import DeckState, ReviewGuard, ReviewSnapshot  # type: ignore
    from vision_extract import DeckMode, VisionExtractor  # type: ignore


DECK_ACCENT = APP_ACCENTS["pinedeck"]

# 左右双卡黄金布局：316 + 6 + 298 = 620px（左右各留 10px 呼吸边距）
PREVIEW_RECT = Rect(x=10, y=52, w=316, h=240)
PANEL_RECT = Rect(x=332, y=52, w=298, h=240)
INFO_RECT = Rect(x=10, y=300, w=620, h=46)

_STEP_LABELS = ("扫描", "审单", "武装", "注入")


def build_ui_buttons() -> Tuple[List[Rect], List[Rect]]:
    """返回 `(中排快切按钮, 底排主控按钮)`，严格避开视觉预览与信息条区域。"""
    mode_row = layout_bottom_bar(
        [
            ("纸单", "mode_table"),
            ("KVM", "mode_kvm"),
            ("触控", "mode_touch"),
            ("Demo", "load_demo"),
            ("退出", "quit"),
        ],
        width=SCREEN_WIDTH,
        height=414,  # 底部落在 y=404
        bar_height=48,
        margin=10,
        gap=8,
    )
    main_row = layout_bottom_bar(
        [
            ("扫描", "scan"),
            ("Shift防IME", "toggle_ime"),
            ("确认武装", "confirm"),
            ("急停撤销", "abort"),
        ],
        width=SCREEN_WIDTH,
        height=SCREEN_HEIGHT,
        bar_height=58,
        margin=10,
        gap=10,
    )
    return mode_row, main_row


def _first_line(text: str, max_cols: float) -> str:
    lines = wrap_text(text, max_cols=max_cols, max_lines=1)
    return lines[0] if lines else ""


def _safe_text(canvas, x: int, y: int, text: str, rgb: Tuple[int, int, int], *, scale: float = 0.78) -> None:
    if canvas is None or not HAS_MAIX:
        return
    clean = str(text or "")
    if not clean:
        return
    canvas.draw_string(int(x), int(y), clean, color=make_color(rgb), scale=float(scale))


def _state_badge(state: DeckState) -> Tuple[str, Tuple[int, int, int]]:
    mapping = {
        DeckState.IDLE: ("待机", THEME["muted"]),
        DeckState.SCANNING: ("识别中", DECK_ACCENT),
        DeckState.REVIEW: ("待审单", THEME["warn"]),
        DeckState.ARMED: ("已武装", THEME["ok"]),
        DeckState.INJECTING: ("注入中", DECK_ACCENT),
        DeckState.DONE: ("已完成", THEME["ok"]),
        DeckState.ABORTED: ("已急停", THEME["danger"]),
        DeckState.ERROR: ("异常", THEME["danger"]),
    }
    return mapping.get(state, (state.value, THEME["muted"]))


def _step_index(state: DeckState) -> int:
    """将状态机映射为 4 步进度下标（0=扫描, 1=审单, 2=武装, 3=注入, -1=待机）。"""
    if state == DeckState.SCANNING:
        return 0
    if state == DeckState.REVIEW:
        return 1
    if state == DeckState.ARMED:
        return 2
    if state in (DeckState.INJECTING, DeckState.DONE):
        return 3
    return -1


def _split_kv_line(raw_line: str) -> Optional[Tuple[str, str]]:
    """识别 `键名: 数值` 或 `键名：数值` 结构用于左灰键名 / 右白数值双列排版。"""
    text = str(raw_line or "").strip()
    if not text or text.startswith("[") or text.startswith("▶"):
        return None
    for sep in ("：", ":"):
        if sep in text:
            k, v = text.split(sep, 1)
            k_s = k.strip()
            v_s = v.strip()
            if k_s and v_s and len(k_s) <= 6:
                return (k_s, v_s)
    return None


def _draw_step_indicator(canvas, x: int, y: int, w: int, state: DeckState) -> None:
    """在审单卡片顶部绘制 4 步圆点进度条（1扫描→2审单→3武装→4注入）。"""
    active_idx = _step_index(state)
    is_aborted = state in (DeckState.ABORTED, DeckState.ERROR)
    seg_w = w // 4
    cy = y + 8
    # 先画背景连接线
    start_cx = x + seg_w // 2
    end_cx = x + seg_w * 3 + seg_w // 2
    canvas.draw_line(start_cx, cy, end_cx, cy, color=make_color(THEME["border"]), thickness=2)
    if active_idx > 0 and not is_aborted:
        done_cx = x + seg_w * active_idx + seg_w // 2
        canvas.draw_line(start_cx, cy, done_cx, cy, color=make_color(THEME["ok"] if state == DeckState.DONE else DECK_ACCENT), thickness=2)

    for idx, label in enumerate(_STEP_LABELS):
        cx = x + idx * seg_w + seg_w // 2
        if is_aborted:
            dot_col = THEME["danger"] if idx == 0 else THEME["border"]
            txt_col = THEME["danger"] if idx == 0 else THEME["muted"]
        elif state == DeckState.DONE or (active_idx >= 0 and idx < active_idx):
            dot_col = THEME["ok"]
            txt_col = THEME["ok"]
        elif idx == active_idx:
            dot_col = THEME["warn"] if state == DeckState.REVIEW else (THEME["ok"] if state == DeckState.ARMED else DECK_ACCENT)
            txt_col = THEME["text"]
        else:
            dot_col = THEME["surface_hi"]
            txt_col = THEME["muted"]
        canvas.draw_circle(cx, cy, 6, color=make_color(dot_col), thickness=-1)
        if idx == active_idx and not is_aborted:
            canvas.draw_circle(cx, cy, 8, color=make_color(dot_col), thickness=1)
        _safe_text(canvas, cx - 14, cy + 8, label, txt_col, scale=0.60)


def render_deck_frame(
    canvas,
    cam_img,
    snap: ReviewSnapshot,
    mode_buttons: List[Rect],
    main_buttons: List[Rect],
    *,
    auto_shift: bool = False,
    feedback: Optional[TouchFeedback] = None,
    toast: Optional[ToastBanner] = None,
    now_ts: Optional[float] = None,
    fps: Optional[float] = None,
) -> None:
    """在 640×480 MaixPy `Image` 上绘制产品级 PineDeck Pro 深石墨 HUD。"""
    if canvas is None or not HAS_MAIX:
        return
    from maix import image  # type: ignore

    ts = time.monotonic() if now_ts is None else float(now_ts)

    # 深石墨背景
    canvas.draw_rect(0, 0, SCREEN_WIDTH, SCREEN_HEIGHT, color=make_color(THEME["bg"]), thickness=-1)

    # 顶栏：冰青竖标 + 模式 + 状态 + USB 光点胶囊 + [Fn] 提示
    st_text, st_color = _state_badge(snap.state)
    if snap.dry_run:
        usb_label, usb_color = "DRY演练", THEME["warn"]
    elif not snap.usb_connected:
        usb_label, usb_color = "无USB", THEME["danger"]
    elif snap.usb_attached:
        usb_label, usb_color = "USB已连", THEME["ok"]
    else:
        usb_label, usb_color = "USB待连", THEME["warn"]

    pills = [
        {
            "text": snap.mode.label,
            "fill": THEME["surface_alt"],
            "border": DECK_ACCENT,
            "fg": DECK_ACCENT,
            "scale": 0.70,
        },
        {
            "text": st_text,
            "fill": THEME["surface_alt"],
            "border": st_color,
            "fg": st_color,
            "dot_rgb": st_color,
            "scale": 0.70,
        },
        {
            "text": usb_label,
            "fill": THEME["surface_alt"],
            "border": usb_color,
            "fg": usb_color,
            "dot_rgb": usb_color,
            "scale": 0.70,
        },
    ]
    if snap.is_demo:
        pills.append(
            {
                "text": "DEMO",
                "w": 48,
                "fill": THEME["surface_alt"],
                "border": THEME["warn"],
                "fg": THEME["warn"],
                "scale": 0.64,
            }
        )
    draw_top_bar(
        canvas,
        "PineDeck Pro",
        accent=DECK_ACCENT,
        pills=pills,
        fn_hint="[Fn]",
        fps=fps if (fps is not None and fps > 0) else None,
        height=44,
    )

    # 左侧 316×240 圆角取景窗
    frame_border = (
        THEME["ok"]
        if snap.armed
        else (THEME["danger"] if snap.state == DeckState.ABORTED else THEME["border"])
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
        border_thickness=2 if (snap.armed or snap.state == DeckState.ABORTED) else 1,
    )
    if cam_img is not None:
        resized = cam_img.resize(PREVIEW_RECT.w - 4, PREVIEW_RECT.h - 4, fit=image.Fit.FIT_COVER)
        canvas.draw_image(PREVIEW_RECT.x + 2, PREVIEW_RECT.y + 2, resized)
    else:
        cx = PREVIEW_RECT.x + PREVIEW_RECT.w // 2
        cy = PREVIEW_RECT.y + PREVIEW_RECT.h // 2
        canvas.draw_circle(cx, cy, 34, color=make_color(THEME["border_soft"]), thickness=1)
        canvas.draw_line(cx - 24, cy, cx + 24, cy, color=make_color(THEME["border"]), thickness=1)
        canvas.draw_line(cx, cy - 24, cx, cy + 24, color=make_color(THEME["border"]), thickness=1)
        _safe_text(canvas, cx - 44, cy + 44, "实时取景就绪", THEME["muted"], scale=0.74)

    # 精密 L 型取景四角标
    corner_col = THEME["ok"] if snap.armed else (THEME["danger"] if snap.state == DeckState.ABORTED else DECK_ACCENT)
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

    # SCANNING 态青色扫线动画
    if snap.state == DeckState.SCANNING:
        prog = (ts * 0.9) % 1.0
        sy = PREVIEW_RECT.y + 12 + round(prog * (PREVIEW_RECT.h - 24))
        canvas.draw_line(PREVIEW_RECT.x + 12, sy - 1, PREVIEW_RECT.x2 - 12, sy - 1, color=make_color((24, 118, 160)), thickness=1)
        canvas.draw_line(PREVIEW_RECT.x + 12, sy, PREVIEW_RECT.x2 - 12, sy, color=make_color(DECK_ACCENT), thickness=2)
        draw_pill(
            canvas,
            PREVIEW_RECT.x + 14,
            PREVIEW_RECT.y + 12,
            88,
            22,
            "扫描中…",
            fill=THEME["surface"],
            border=DECK_ACCENT,
            fg=DECK_ACCENT,
            dot_rgb=DECK_ACCENT,
            scale=0.66,
        )

    # LUMI_TOUCH 选中目标双圈准星（坐标钳位避免越出取景窗）
    if snap.mode == DeckMode.LUMI_TOUCH and snap.selected_target is not None:
        tx = max(PREVIEW_RECT.x + 20, min(PREVIEW_RECT.x2 - 20, PREVIEW_RECT.x + round(snap.selected_target.nx * PREVIEW_RECT.w)))
        ty = max(PREVIEW_RECT.y + 20, min(PREVIEW_RECT.y2 - 20, PREVIEW_RECT.y + round(snap.selected_target.ny * PREVIEW_RECT.h)))
        canvas.draw_circle(tx, ty, 18, color=make_color(DECK_ACCENT), thickness=1)
        canvas.draw_circle(tx, ty, 10, color=make_color(THEME["ok"]), thickness=2)
        canvas.draw_line(tx - 24, ty, tx - 6, ty, color=make_color(THEME["ok"]), thickness=2)
        canvas.draw_line(tx + 6, ty, tx + 24, ty, color=make_color(THEME["ok"]), thickness=2)
        canvas.draw_line(tx, ty - 24, tx, ty - 6, color=make_color(THEME["ok"]), thickness=2)
        canvas.draw_line(tx, ty + 6, tx, ty + 24, color=make_color(THEME["ok"]), thickness=2)

    # 取景窗左下角低调模式标签胶囊
    if snap.state != DeckState.SCANNING:
        tag_lbl = "已武装·可注入" if snap.armed else ("DEMO 样例" if snap.is_demo else "LIVE 预览")
        tag_dot = THEME["ok"] if snap.armed else (THEME["warn"] if snap.is_demo else DECK_ACCENT)
        draw_pill(
            canvas,
            PREVIEW_RECT.x + 12,
            PREVIEW_RECT.y2 - 30,
            106 if snap.armed else 92,
            22,
            tag_lbl,
            fill=THEME["surface"],
            border=THEME["border"],
            fg=THEME["text"],
            dot_rgb=tag_dot,
            scale=0.64,
        )

    # 右侧 298×240 圆角结构化审单卡片
    panel_border = THEME["ok"] if snap.armed else (THEME["danger"] if snap.state == DeckState.ABORTED else THEME["border"])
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

    # 卡片顶部 4 步进度条
    _draw_step_indicator(canvas, PANEL_RECT.x + 10, PANEL_RECT.y + 8, PANEL_RECT.w - 20, snap.state)
    canvas.draw_line(
        PANEL_RECT.x + 12,
        PANEL_RECT.y + 42,
        PANEL_RECT.x2 - 12,
        PANEL_RECT.y + 42,
        color=make_color(THEME["border_soft"]),
        thickness=1,
    )

    # 标题行
    title_str = _first_line(snap.title, max_cols=28.0)
    _safe_text(canvas, PANEL_RECT.x + 12, PANEL_RECT.y + 49, title_str, DECK_ACCENT, scale=0.76)

    # 结构化字段行：左灰键名 / 右白数值 + 风险左侧竖条（先画背景再画竖条，防遮盖）
    row_y = PANEL_RECT.y + 76
    for raw_line in snap.summary_lines[:6]:
        if row_y + 22 > PANEL_RECT.y2 - 6:
            break
        stripe_col: Optional[Tuple[int, int, int]] = None
        val_col = THEME["text"]
        if "[拦]" in raw_line or "[!]" in raw_line:
            stripe_col = THEME["danger"]
            val_col = (255, 168, 168)
        elif "[警]" in raw_line:
            stripe_col = THEME["warn"]
            val_col = (253, 216, 138)
        elif "[安]" in raw_line or raw_line.startswith("▶"):
            stripe_col = THEME["ok"]
            val_col = (167, 243, 208)

        kv = _split_kv_line(raw_line)
        text_x = PANEL_RECT.x + (18 if stripe_col is not None else 12)
        if kv is not None and snap.mode == DeckMode.TABLE_OCR:
            k_txt, v_txt = kv
            draw_rounded_rect(canvas, PANEL_RECT.x + 10, row_y - 1, PANEL_RECT.w - 20, 22, 5, fill=THEME["surface_alt"])
            if stripe_col is not None:
                draw_rounded_rect(canvas, PANEL_RECT.x + 10, row_y + 1, 3, 18, 2, fill=stripe_col)
            _safe_text(canvas, text_x + 2, row_y + 3, _first_line(k_txt, 6.0), THEME["muted"], scale=0.70)
            _safe_text(canvas, PANEL_RECT.x + 80, row_y + 3, _first_line(v_txt, 24.0), val_col, scale=0.70)
        else:
            if stripe_col is not None:
                draw_rounded_rect(canvas, PANEL_RECT.x + 10, row_y + 2, 3, 18, 2, fill=stripe_col)
            _safe_text(canvas, text_x, row_y + 3, _first_line(raw_line, 33.0), val_col, scale=0.68)
        row_y += 26

    # 单行通道胶囊条 + 状态副提示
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
    ch_col = THEME["ok"] if snap.channel_code == "ascii" else DECK_ACCENT
    ch_w = 132 if len(snap.channel_label) >= 6 else 108
    draw_pill(
        canvas,
        INFO_RECT.x + 8,
        INFO_RECT.y + 10,
        ch_w,
        26,
        snap.channel_label,
        fill=THEME["surface_alt"],
        border=ch_col,
        fg=ch_col,
        dot_rgb=ch_col,
        scale=0.68,
    )
    ime_x = INFO_RECT.x + ch_w + 16
    _safe_text(canvas, ime_x, INFO_RECT.y + 4, _first_line(snap.ime_hint, 38.0), THEME["text"], scale=0.70)
    _safe_text(canvas, ime_x, INFO_RECT.y + 24, _first_line(snap.status_message, 40.0), THEME["muted"], scale=0.68)

    # 中排模式切换 + 低调退出（danger_outline 杜绝抢视觉焦点）
    active_map = {
        "mode_table": snap.mode == DeckMode.TABLE_OCR,
        "mode_kvm": snap.mode == DeckMode.KVM_FIX,
        "mode_touch": snap.mode == DeckMode.LUMI_TOUCH,
    }
    for btn in mode_buttons:
        is_pressed = bool(feedback and feedback.is_pressed(btn.action, ts))
        if btn.action == "quit":
            draw_button(canvas, btn, variant="danger_outline", accent=THEME["danger"], pressed=is_pressed)
        elif btn.action == "load_demo":
            draw_button(canvas, btn, variant="ghost", accent=THEME["warn"], pressed=is_pressed)
        elif active_map.get(btn.action, False):
            draw_button(canvas, btn, variant="active", accent=DECK_ACCENT, pressed=is_pressed)
        else:
            draw_button(canvas, btn, variant="secondary", accent=DECK_ACCENT, pressed=is_pressed)

    # 底排唯一高饱和主 CTA + Shift防IME + 急停撤销（常态红描边，急停态亮红）
    scan_is_cta = snap.state in (DeckState.IDLE, DeckState.ABORTED, DeckState.ERROR)
    confirm_is_cta = snap.state in (DeckState.REVIEW, DeckState.ARMED, DeckState.DONE)
    abort_hot = snap.state in (DeckState.INJECTING, DeckState.ABORTED)

    for btn in main_buttons:
        is_pressed = bool(feedback and feedback.is_pressed(btn.action, ts))
        if btn.action == "confirm":
            btn_lbl = "立即注入" if snap.armed else ("确认武装" if snap.state in (DeckState.REVIEW, DeckState.DONE) else "载入审单")
            lbl_btn = Rect(btn.x, btn.y, btn.w, btn.h, label=btn_lbl, action=btn.action)
            cta_col = THEME["ok"] if snap.armed else DECK_ACCENT
            draw_button(
                canvas,
                lbl_btn,
                variant="primary" if confirm_is_cta else "secondary",
                accent=cta_col,
                pressed=is_pressed,
            )
        elif btn.action == "scan":
            draw_button(
                canvas,
                btn,
                variant="primary" if scan_is_cta else "secondary",
                accent=DECK_ACCENT,
                pressed=is_pressed,
            )
        elif btn.action == "abort":
            draw_button(
                canvas,
                btn,
                variant="primary" if abort_hot else "danger_outline",
                accent=THEME["danger"],
                pressed=is_pressed,
            )
        elif btn.action == "toggle_ime":
            draw_button(
                canvas,
                btn,
                variant="active" if auto_shift else "secondary",
                accent=THEME["warn"],
                pressed=is_pressed,
            )
        else:
            draw_button(canvas, btn, variant="secondary", accent=DECK_ACCENT, pressed=is_pressed)

    # 浮层 Toast 放在双卡底部留白带，避免压住审单卡顶部的 4 步进度条
    if toast is not None:
        draw_toast(canvas, toast, now=ts, y=258)


class PineDeckApp:
    """PineDeck Pro 运行期控制器。"""

    def __init__(
        self,
        *,
        dry_run: bool = False,
        initial_mode: DeckMode = DeckMode.TABLE_OCR,
        port: int = DEFAULT_PORT,
        smoke_sec: float = 0.0,
        save_frame: str = "",
        enable_http: bool = True,
    ) -> None:
        self.cfg = load_config()
        self.dry_run = bool(dry_run)
        self.port = int(port)
        self.smoke_sec = max(0.0, float(smoke_sec))
        self.save_frame = save_frame.strip()
        self.enable_http = bool(enable_http)

        self.map_client = MapClient(self.cfg, timeout_sec=20.0) if self.cfg.has_map_key and not self.dry_run else None
        self.extractor = VisionExtractor(self.map_client)
        self.guard = ReviewGuard(dry_run=self.dry_run)
        self.guard.set_mode(initial_mode)
        self.mode_buttons, self.main_buttons = build_ui_buttons()
        self.feedback = TouchFeedback(0.18)
        self.toast = ToastBanner(1.8)

        self._running = True
        self._last_jpeg: Optional[bytes] = None
        self._last_jpeg_ts = 0.0
        self._jpeg_lock = threading.Lock()
        self._scan_lock = threading.Lock()
        self._busy_scanning = False
        self._o5_server = None
        self._cam = None
        self._disp = None
        self._ts = None
        self._imu: Optional[ImuTracker] = None
        self._key_watcher = SideKeyWatcher()
        self._o5_token = os.environ.get("PINESPARK_O5_TOKEN", "").strip()

    def _capture_jpeg(self) -> Optional[bytes]:
        with self._jpeg_lock:
            return self._last_jpeg

    def _trigger_scan_async(self, *, force_demo: bool = False) -> None:
        if not self._scan_lock.acquire(blocking=False):
            self.toast.show("正在识别中，请稍候", "info")
            return
        self._busy_scanning = True
        self.toast.show("开始采集识别…", "info")
        try:
            target_mode = self.guard.mode
            self.guard.begin_scan(target_mode)
            jpeg = None if force_demo else self._capture_jpeg()

            def _worker() -> None:
                try:
                    if force_demo:
                        self.guard.load_demo(target_mode)
                        self.toast.show("已载入 DEMO 审单样例", "warn")
                    else:
                        res = self.extractor.extract(jpeg, target_mode, use_demo_fallback=True)
                        self.guard.submit_result(res, mode=target_mode)
                        self.toast.show("识别完成，请核对后武装", "ok")
                except Exception as exc:
                    self.guard.set_error(f"识别失败: {type(exc).__name__}")
                    self.toast.show(f"识别异常: {type(exc).__name__}", "danger")
                finally:
                    self._busy_scanning = False
                    self._scan_lock.release()

            threading.Thread(target=_worker, daemon=True, name="pinedeck-scan").start()
        except Exception as exc:
            self._busy_scanning = False
            self._scan_lock.release()
            try:
                self.guard.set_error(f"扫描启动失败: {type(exc).__name__}")
            except Exception:
                pass

    def handle_action(self, action: str) -> None:
        self.feedback.trigger(action)
        if action == "mode_table":
            self.guard.set_mode(DeckMode.TABLE_OCR)
            self.toast.show("已切至纸单 OCR 模式", "info")
        elif action == "mode_kvm":
            self.guard.set_mode(DeckMode.KVM_FIX)
            self.toast.show("已切至口袋 AI KVM 模式", "info")
        elif action == "mode_touch":
            self.guard.set_mode(DeckMode.LUMI_TOUCH)
            self.toast.show("已切至视觉触控模式", "info")
        elif action == "load_demo":
            self.guard.load_demo(self.guard.mode)
            self.toast.show("已载入 DEMO 审单数据", "warn")
        elif action == "scan":
            self._trigger_scan_async(force_demo=False)
        elif action == "toggle_ime":
            enabled = self.guard.toggle_auto_shift()
            self.toast.show(f"Shift 防 IME {'已开启' if enabled else '已关闭'}", "warn" if enabled else "info")
        elif action == "confirm":
            if self.guard.state == DeckState.ARMED:
                self.toast.show("正在物理注入…", "ok")
                threading.Thread(target=self.guard.inject, daemon=True, name="pinedeck-inject").start()
            elif self.guard.state in (DeckState.REVIEW, DeckState.DONE):
                self.guard.arm()
                self.toast.show("已武装，再点立即注入", "ok")
            else:
                self.guard.load_demo(self.guard.mode)
                self.toast.show("已载入审单样例，请核对", "info")
        elif action == "abort":
            self.guard.abort()
            self.toast.show("已触发急停并发送撤销", "danger")
        elif action == "quit":
            self.guard.abort(send_undo=False, reason="app_exit")
            self._running = False

    def _handle_fn_key(self) -> None:
        st = self.guard.state
        if st in (DeckState.IDLE, DeckState.ABORTED, DeckState.ERROR):
            self._trigger_scan_async(force_demo=False)
        elif st in (DeckState.REVIEW, DeckState.DONE):
            self.guard.arm()
            self.toast.show("[Fn] 已武装，再按立即注入", "ok")
        elif st == DeckState.ARMED:
            self.toast.show("[Fn] 开始执行物理注入", "ok")
            threading.Thread(target=self.guard.inject, daemon=True, name="pinedeck-inject").start()
        elif st == DeckState.INJECTING:
            self.guard.abort(reason="fn_key_abort")
            self.toast.show("[Fn] 已急停撤销", "danger")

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
            self._imu = ImuTracker(kp=2.0, ki=0.01)
            self._imu.open()
        except Exception:
            self._imu = None

    def _close_hardware(self) -> None:
        if self._o5_server is not None:
            try:
                self._o5_server.stop()
            finally:
                self._o5_server = None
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
        """启动本地 O5 HTTP Tool Server；默认 18782 被旧服务占用时平滑回退避免闪退。"""
        candidates = [self.port]
        if self.port == DEFAULT_PORT:
            candidates.extend([18792, 18793, 0])
        last_exc: Optional[OSError] = None
        for idx, cand_port in enumerate(candidates):
            try:
                srv = create_o5_server(
                    self.guard,
                    self.extractor,
                    host=DEFAULT_HOST,
                    port=cand_port,
                    capture_jpeg_fn=self._capture_jpeg,
                    auth_token=self._o5_token,
                    scan_lock=self._scan_lock,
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

    def run(self) -> int:
        busy_ctx = BusyLock(self.cfg.busy_lock_path) if (HAS_MAIX and not self.dry_run) else None
        if busy_ctx is not None:
            busy_ctx.acquire()
        try:
            self._open_hardware()
            if self.enable_http:
                self._start_o5_server()

            if self.dry_run or self.smoke_sec > 0 or not self.cfg.has_map_key:
                self.guard.load_demo(self.guard.mode)

            if not HAS_MAIX or self.dry_run:
                deadline = time.monotonic() + (self.smoke_sec if self.smoke_sec > 0 else 0.1)
                while self._running and time.monotonic() < deadline:
                    time.sleep(0.05)
                if self.dry_run:
                    self.guard.arm()
                    self.guard.inject(force_dry_run=True)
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
                        self.guard.feed_imu(s.acc, s.gyro, s.timestamp)
                    except Exception:
                        pass

                ev = self._key_watcher.poll()
                if ev is not None and ev[0] == KEY_FN_CODE and self._key_watcher.is_fn_press(ev):
                    self._handle_fn_key()

                if self._ts is not None:
                    tx, ty, pressed = self._ts.read()
                    if pressed and (now_loop - last_touch_ts) > 0.25:
                        last_touch_ts = now_loop
                        btn = hit_test(self.mode_buttons + self.main_buttons, tx, ty)
                        if btn is not None:
                            self.handle_action(btn.action)

                snap = self.guard.snapshot()
                render_deck_frame(
                    canvas,
                    cam_img,
                    snap,
                    self.mode_buttons,
                    self.main_buttons,
                    auto_shift=self.guard.ime_config.auto_shift_before_ascii,
                    feedback=self.feedback,
                    toast=self.toast,
                    now_ts=now_loop,
                    fps=fps,
                )
                if self._disp is not None:
                    self._disp.show(canvas)

                if self.save_frame and not saved and (now_loop - start_ts) >= min(1.8, max(0.3, self.smoke_sec * 0.6)):
                    out_path = Path(self.save_frame)
                    out_path.parent.mkdir(parents=True, exist_ok=True)
                    canvas.save(str(out_path))
                    saved = True

            if self.save_frame and not saved:
                out_path = Path(self.save_frame)
                out_path.parent.mkdir(parents=True, exist_ok=True)
                canvas.save(str(out_path))
            return 0
        finally:
            self._close_hardware()
            if busy_ctx is not None:
                busy_ctx.release()


def parse_args(argv: Optional[List[str]] = None) -> argparse.Namespace:
    parser = argparse.ArgumentParser(description="PineDeck Pro — 零机械臂 AI Dock 与口袋 AI KVM")
    parser.add_argument("--mode", default="table_ocr", choices=("table_ocr", "kvm_fix", "lumi_touch"))
    parser.add_argument("--dry-run", action="store_true", help="纯安全演练模式（不打开硬件或盲打 USB）")
    parser.add_argument("--port", type=int, default=DEFAULT_PORT, help="本地 O5 HTTP Tool Server 端口")
    parser.add_argument("--no-http", action="store_true", help="禁用本地 O5 HTTP Tool Server")
    parser.add_argument("--smoke-sec", type=float, default=0.0, help="无人值守烟雾运行秒数（>0 自动退出）")
    parser.add_argument("--save-frame", default="", help="保存 HUD 截图路径（便于真机验收）")
    return parser.parse_args(argv)


def main(argv: Optional[List[str]] = None) -> int:
    args = parse_args(argv)
    app = PineDeckApp(
        dry_run=args.dry_run,
        initial_mode=DeckMode(args.mode),
        port=args.port,
        smoke_sec=args.smoke_sec,
        save_frame=args.save_frame,
        enable_http=not args.no_http,
    )
    return app.run()


if __name__ == "__main__":
    sys.exit(main())
