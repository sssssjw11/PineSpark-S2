"""PineDive 主程序（640×480 跳伞霓虹橙深石墨硬件 HUD · 手机的硬件版 Skydive）。

深度复刻开源平替 `Freefall`：
- 4 模式：`DRY_RUN`（演练） / `GUIDE`（只画不点） / `BACKGROUND`（无障碍） / `DRIVE`（需解锁接管）；
- `FastDecider` + `BigPlanner` 分离架构 + 流式逐行 Action DSL 看板；
- 左屏原生镜像叠加 Freefall 标志性 **Click-Through Ink 黄色箭头/圆圈/涟漪** + **`Privacy Blackout` 实时黑块**；
- 三重物理急停：`Fn×2`（1 秒双按）/ 猛甩机身 `LSM6DSOW`（闪 `B25`）/ 触屏「急停回家」；
- `:8786` 伴侣墨迹控制台 + `:18786` MCP/HTTP Control Server。
"""

from __future__ import annotations

import argparse
import errno
import math
import os
import sys
import threading
import time
from pathlib import Path
from typing import List, Optional, Tuple

import cv2
import numpy as np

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
    compute_contain_rect,
    draw_button,
    draw_panel,
    draw_pill,
    draw_rounded_rect,
    draw_toast,
    draw_top_bar,
    hit_test,
    layout_bottom_bar,
    load_board_font,
    make_color,
    soft_border,
    soft_surface,
    wrap_text,
)

if __package__:
    from .action_dsl import InkAnnotation
    from .companion_server import (
        DEFAULT_MCP_HOST,
        DEFAULT_MCP_PORT,
        DEFAULT_WEB_HOST,
        DEFAULT_WEB_PORT,
        create_companion_web_server,
        create_mcp_http_server,
    )
    from .decider_planner import BigPlanner, DEMO_TASK_KEYS, FastDecider
    from .phone_bridge import PhoneBridge
    from .session_brain import DiveMode, DiveSnapshot, DiveState, SessionBrain
else:  # pragma: no cover - MaixApp 独立脚本启动路径
    from action_dsl import InkAnnotation  # type: ignore
    from companion_server import (  # type: ignore
        DEFAULT_MCP_HOST,
        DEFAULT_MCP_PORT,
        DEFAULT_WEB_HOST,
        DEFAULT_WEB_PORT,
        create_companion_web_server,
        create_mcp_http_server,
    )
    from decider_planner import BigPlanner, DEMO_TASK_KEYS, FastDecider  # type: ignore
    from phone_bridge import PhoneBridge  # type: ignore
    from session_brain import DiveMode, DiveSnapshot, DiveState, SessionBrain  # type: ignore

DIVE_ACCENT = APP_ACCENTS["pinedive"]
INK_YELLOW = (250, 204, 21)
INK_CYAN = (56, 189, 248)

# 640×480 零重叠双卡布局：268 + 6 + 346 = 620px
SCREEN_RECT = Rect(x=10, y=52, w=268, h=244)
BRAIN_RECT = Rect(x=284, y=52, w=346, h=244)
INFO_RECT = Rect(x=10, y=302, w=620, h=44)


def build_ui_buttons() -> Tuple[List[Rect], List[Rect]]:
    mid_row = layout_bottom_bar(
        [
            ("安全演练", "mode_dry"),
            ("引导标注", "mode_guide"),
            ("无障碍", "mode_bg"),
            ("接管", "mode_drive"),
            ("退出", "quit"),
        ],
        width=SCREEN_WIDTH,
        height=414,
        bar_height=38,
        margin=10,
        gap=8,
    )
    bottom_row = layout_bottom_bar(
        [
            ("切剧本", "next_demo"),
            ("看屏规划", "run_task"),
            ("画引导", "primary_cta"),
            ("急停回家", "stop"),
        ],
        width=SCREEN_WIDTH,
        height=SCREEN_HEIGHT,
        bar_height=52,
        margin=10,
        gap=10,
    )
    return mid_row, bottom_row


def _zh_verb_tag(raw: str) -> str:
    up = str(raw or "").strip().upper()
    return {
        "POINT": "定位",
        "ARROW": "指引",
        "CIRCLE": "圈选",
        "SAY": "提示",
        "PRESS": "点击",
        "TAP": "点击",
        "TYPE": "输入",
        "WAIT": "等待",
        "CONFIRM": "确认",
        "STOP": "急停",
        "RIPPLE": "涟漪",
        "HIGHLIGHT": "高亮",
    }.get(up, str(raw or "")[:4])


def _mode_zh_label(mode: DiveMode) -> str:
    return {
        DiveMode.DRY_RUN: "安全演练",
        DiveMode.GUIDE: "引导标注",
        DiveMode.BACKGROUND: "无障碍",
        DiveMode.DRIVE: "接管",
    }.get(mode, "引导标注")


def _clean_status_text(raw: str) -> str:
    s = str(raw or "").strip()
    if "sensitive_element:" in s:
        tail = s.split("sensitive_element:", 1)[1].split(")", 1)[0].strip()
        return f"检测到{tail or '敏感'}高危操作，请核对后放行"
    s = s.replace("DRY_RUN", "安全演练").replace("DRY", "演练").replace("GUIDE", "引导").replace("BG", "无障碍")
    s = s.replace("引导 引导模式", "引导标注模式").replace("引导  引导模式", "引导标注模式")
    s = s.replace("点击右上角设置或第2项订阅即可管理续费", "点右上角设置或第2项管理续费")
    return s


def _first_line(text: str, max_cols: float) -> str:
    lines = wrap_text(text, max_cols=max_cols, max_lines=1)
    return lines[0] if lines else ""


def _safe_text(canvas, x: int, y: int, text: str, rgb: Tuple[int, int, int], *, scale: float = 0.72) -> None:
    if canvas is None or not HAS_MAIX:
        return
    clean = str(text or "")
    if not clean:
        return
    canvas.draw_string(int(x), int(y), clean, color=make_color(rgb), scale=float(scale))


def _state_badge(state: DiveState) -> Tuple[str, Tuple[int, int, int]]:
    return {
        DiveState.IDLE: ("待机", THEME["muted"]),
        DiveState.OBSERVING: ("截屏", DIVE_ACCENT),
        DiveState.PLANNING: ("规划中", DIVE_ACCENT),
        DiveState.GUIDING: ("引导中", INK_YELLOW),
        DiveState.ACTING: ("执行中", THEME["ok"]),
        DiveState.AWAITING_CONFIRM: ("待确认", INK_YELLOW),
        DiveState.DONE: ("已完成", THEME["ok"]),
        DiveState.STOPPED: ("已急停", THEME["danger"]),
        DiveState.ERROR: ("异常", THEME["danger"]),
    }.get(state, (state.value, THEME["muted"]))


def _compose_phone_preview_rgb(masked_bgr: Optional[np.ndarray], ink_items: Tuple[InkAnnotation, ...], fit_rect: Rect) -> Optional[np.ndarray]:
    """用纯 `cv2 + numpy` 把隐私涂黑后的手机屏与 Click-Through Ink 墨迹合成为 RGB 图。"""
    if masked_bgr is None:
        return None
    resized = cv2.resize(masked_bgr, (fit_rect.w, fit_rect.h), interpolation=cv2.INTER_AREA)
    tw, th = fit_rect.w, fit_rect.h
    for it in ink_items:
        col_bgr = (248, 189, 56) if it.color == "cyan" else ((60, 146, 251) if it.color == "orange" else (21, 204, 250))
        x1 = int(round(it.x1 / 1000.0 * (tw - 1)))
        y1 = int(round(it.y1 / 1000.0 * (th - 1)))
        if it.kind in ("circle", "point"):
            rad = max(8, int(round(it.radius / 1000.0 * min(tw, th) * 1.4)))
            cv2.circle(resized, (x1, y1), rad, col_bgr, 2, cv2.LINE_AA)
            cv2.circle(resized, (x1, y1), max(4, rad // 3), col_bgr, 1, cv2.LINE_AA)
        elif it.kind == "ripple":
            cv2.circle(resized, (x1, y1), 16, col_bgr, 2, cv2.LINE_AA)
            cv2.circle(resized, (x1, y1), 8, col_bgr, -1, cv2.LINE_AA)
        elif it.kind == "arrow":
            x2 = int(round(it.x2 / 1000.0 * (tw - 1)))
            y2 = int(round(it.y2 / 1000.0 * (th - 1)))
            # 略微缩短箭尖避免直接糊在目标文字中心，改为 2px 精密细箭头
            dx, dy = x2 - x1, y2 - y1
            dist = math.hypot(dx, dy)
            if dist > 20.0:
                tx2 = int(round(x2 - (dx / dist) * 10.0))
                ty2 = int(round(y2 - (dy / dist) * 10.0))
            else:
                tx2, ty2 = x2, y2
            cv2.arrowedLine(resized, (x1, y1), (tx2, ty2), col_bgr, 2, cv2.LINE_AA, tipLength=0.18)
        elif it.kind == "highlight":
            x2 = int(round(it.x2 / 1000.0 * (tw - 1)))
            y2 = int(round(it.y2 / 1000.0 * (th - 1)))
            cv2.rectangle(resized, (x1, y1), (x2, y2), (248, 189, 56), 2, cv2.LINE_AA)
    return cv2.cvtColor(resized, cv2.COLOR_BGR2RGB)


def render_dive_frame(
    canvas,
    snap: DiveSnapshot,
    masked_bgr: Optional[np.ndarray],
    mid_buttons: List[Rect],
    bottom_buttons: List[Rect],
    *,
    web_url: str = "",
    feedback: Optional[TouchFeedback] = None,
    toast: Optional[ToastBanner] = None,
    now_ts: Optional[float] = None,
    fps: Optional[float] = None,
) -> None:
    """绘制 640×480 跳伞霓虹橙深石墨 HUD。"""
    if canvas is None or not HAS_MAIX:
        return
    from maix import image  # type: ignore

    ts = time.monotonic() if now_ts is None else float(now_ts)
    canvas.draw_rect(0, 0, SCREEN_WIDTH, SCREEN_HEIGHT, color=make_color(THEME["bg"]), thickness=-1)

    mode_col = DIVE_ACCENT if snap.mode in (DiveMode.GUIDE, DiveMode.DRY_RUN) else (THEME["ok"] if snap.mode == DiveMode.BACKGROUND else THEME["danger"])
    mode_zh = _mode_zh_label(snap.mode)
    st_txt, st_col = _state_badge(snap.state)
    draw_top_bar(
        canvas,
        "PineDive",
        accent=DIVE_ACCENT,
        pills=[
            {"text": mode_zh, "dot_rgb": mode_col, "scale": 0.66},
            {"text": st_txt, "dot_rgb": st_col, "scale": 0.66},
        ],
        fn_hint="[Fn×2]",
        fps=fps if (fps is not None and fps > 0) else None,
        height=44,
    )

    # 左卡：顶部独立信息条（将「盾:N / #N项」彻底移出手机模拟屏，避免遮挡状态栏）
    draw_panel(
        canvas,
        SCREEN_RECT.x,
        SCREEN_RECT.y,
        SCREEN_RECT.w,
        SCREEN_RECT.h,
        radius=10,
        elevated=False,
        border=soft_border(THEME["danger"], 0.36) if snap.state == DiveState.STOPPED else THEME["border_soft"],
    )
    priv_txt = f"隐私屏蔽 {snap.privacy_redactions} 处"
    priv_col = THEME["ok"] if snap.privacy_redactions > 0 else THEME["muted"]
    _safe_text(canvas, SCREEN_RECT.x + 12, SCREEN_RECT.y + 7, priv_txt, priv_col, scale=0.58)
    _safe_text(canvas, SCREEN_RECT.x2 - 96, SCREEN_RECT.y + 7, f"{snap.element_count} 控件 · {'演练' if snap.source == 'demo_phone' else '实时'}", THEME["muted"], scale=0.56)
    canvas.draw_line(SCREEN_RECT.x + 8, SCREEN_RECT.y + 26, SCREEN_RECT.x2 - 8, SCREEN_RECT.y + 26, color=make_color(THEME["border_soft"]), thickness=1)

    inner = Rect(SCREEN_RECT.x + 6, SCREEN_RECT.y + 30, SCREEN_RECT.w - 12, SCREEN_RECT.h - 36)
    fit_rect = compute_contain_rect(360, 640, inner)
    rgb = _compose_phone_preview_rgb(masked_bgr, snap.ink_items, fit_rect)
    if rgb is not None:
        m_img = image.cv2image(np.ascontiguousarray(rgb), bgr=False, copy=False)
        canvas.draw_image(fit_rect.x, fit_rect.y, m_img)

    # 右卡：Decider -> Planner -> Action 三段双脑看板（回归安静 border_soft）
    draw_panel(canvas, BRAIN_RECT.x, BRAIN_RECT.y, BRAIN_RECT.w, BRAIN_RECT.h, radius=10, accent_bar=DIVE_ACCENT)
    seg_labels = ("快判", "规划", "执行")
    seg_w = (BRAIN_RECT.w - 20) // 3
    cy = BRAIN_RECT.y + 16
    canvas.draw_line(BRAIN_RECT.x + 10 + seg_w // 2, cy, BRAIN_RECT.x + 10 + seg_w * 2 + seg_w // 2, cy, color=make_color(THEME["border"]), thickness=1)
    for i, sl in enumerate(seg_labels):
        cx = BRAIN_RECT.x + 10 + i * seg_w + seg_w // 2
        dot_c = DIVE_ACCENT if (i == 2 and snap.state == DiveState.AWAITING_CONFIRM) else (THEME["ok"] if i == 0 else DIVE_ACCENT)
        canvas.draw_circle(cx, cy, 4, color=make_color(dot_c), thickness=-1)
        _safe_text(canvas, cx - 14, cy + 8, sl, THEME["text"] if i != 2 else dot_c, scale=0.58)
    canvas.draw_line(BRAIN_RECT.x + 12, BRAIN_RECT.y + 42, BRAIN_RECT.x2 - 12, BRAIN_RECT.y + 42, color=make_color(THEME["border_soft"]), thickness=1)

    _safe_text(canvas, BRAIN_RECT.x + 16, BRAIN_RECT.y + 49, _first_line(snap.title, 30.0), THEME["text"], scale=0.74)

    row_y = BRAIN_RECT.y + 76
    for verb_tag, risk, text in snap.action_log[:4]:
        if row_y + 28 > BRAIN_RECT.y2 - 32:
            break
        stripe_col = THEME["warn"] if risk == "confirm" else (THEME["danger"] if risk == "blocked" else THEME["ok"])
        draw_rounded_rect(canvas, BRAIN_RECT.x + 12, row_y, BRAIN_RECT.w - 24, 28, 6, fill=THEME["surface_alt"])
        canvas.draw_rect(BRAIN_RECT.x + 12, row_y + 6, 2, 16, color=make_color(stripe_col), thickness=-1)
        _safe_text(canvas, BRAIN_RECT.x + 20, row_y + 7, _zh_verb_tag(verb_tag), stripe_col, scale=0.60)
        _safe_text(canvas, BRAIN_RECT.x + 62, row_y + 6, _first_line(_clean_status_text(text), 34.0), THEME["text"] if risk == "safe" else stripe_col, scale=0.64)
        row_y += 33

    canvas.draw_line(BRAIN_RECT.x + 12, BRAIN_RECT.y2 - 28, BRAIN_RECT.x2 - 12, BRAIN_RECT.y2 - 28, color=make_color(THEME["border_soft"]), thickness=1)
    foot = f"伴侣 {web_url}" if web_url else "双按Fn或轻甩急停 · 隐私自动屏蔽"
    _safe_text(canvas, BRAIN_RECT.x + 16, BRAIN_RECT.y2 - 21, _first_line(foot, 46.0), THEME["muted"], scale=0.58)

    # 信息条
    draw_panel(canvas, INFO_RECT.x, INFO_RECT.y, INFO_RECT.w, INFO_RECT.h, radius=9, elevated=False)
    draw_pill(
        canvas,
        INFO_RECT.x + 10,
        INFO_RECT.y + 10,
        96,
        24,
        mode_zh,
        fill=soft_surface(mode_col, 0.14),
        border=None,
        fg=THEME["text"],
        dot_rgb=mode_col,
        scale=0.62,
        radius=6,
    )
    _safe_text(canvas, INFO_RECT.x + 116, INFO_RECT.y + 5, _first_line(_clean_status_text(snap.say_text), 44.0), THEME["text"], scale=0.66)
    _safe_text(canvas, INFO_RECT.x + 116, INFO_RECT.y + 24, _first_line(_clean_status_text(snap.status_message), 46.0), THEME["muted"], scale=0.62)

    # 中排 5 键（轻量导航，「退出」强锁 exit）
    mode_map = {
        "mode_dry": snap.mode == DiveMode.DRY_RUN,
        "mode_guide": snap.mode == DiveMode.GUIDE,
        "mode_bg": snap.mode == DiveMode.BACKGROUND,
        "mode_drive": snap.mode == DiveMode.DRIVE,
    }
    for btn in mid_buttons:
        is_p = bool(feedback and feedback.is_pressed(btn.action, ts))
        if btn.action == "quit":
            draw_button(canvas, btn, variant="exit", accent=DIVE_ACCENT, pressed=is_p)
        elif mode_map.get(btn.action, False):
            draw_button(canvas, btn, variant="active", accent=DIVE_ACCENT, pressed=is_p)
        else:
            draw_button(canvas, btn, variant="secondary", accent=DIVE_ACCENT, pressed=is_p)

    # 底排 4 键（统一橙色家族，急停独占低噪砖红描边）
    cta_label = "确认放行" if snap.state == DiveState.AWAITING_CONFIRM else ("画引导" if snap.mode == DiveMode.GUIDE else "立即执行")
    for btn in bottom_buttons:
        is_p = bool(feedback and feedback.is_pressed(btn.action, ts))
        if btn.action == "primary_cta":
            cbtn = Rect(btn.x, btn.y, btn.w, btn.h, label=cta_label, action=btn.action)
            draw_button(canvas, cbtn, variant="primary", accent=DIVE_ACCENT, pressed=is_p)
        elif btn.action == "stop":
            draw_button(canvas, btn, variant="danger_outline", accent=THEME["danger"], pressed=is_p)
        else:
            draw_button(canvas, btn, variant="secondary", accent=DIVE_ACCENT, pressed=is_p)

    if toast is not None:
        draw_toast(canvas, toast, now=ts, y=50)


class PineDiveApp:
    """PineDive 运行期控制器（对标 Freefall 守护进程 + 硬件 HUD）。"""

    def __init__(
        self,
        *,
        dry_run: bool = False,
        mode: str = "guide",
        allow_drive: bool = False,
        demo_key: str = "guide_renew",
        port: int = DEFAULT_MCP_PORT,
        web_port: int = DEFAULT_WEB_PORT,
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
        self._demo_idx = DEMO_TASK_KEYS.index(demo_key) if demo_key in DEMO_TASK_KEYS else 0

        self.map_client = MapClient(self.cfg, timeout_sec=20.0) if (self.cfg.has_map_key and not self.dry_run) else None
        self.bridge = PhoneBridge(dry_run=self.dry_run)
        self._light = FillLight()
        self.brain = SessionBrain(
            self.bridge,
            decider=FastDecider(),
            planner=BigPlanner(self.map_client),
            initial_mode=DiveMode(mode) if mode in [m.value for m in DiveMode] else DiveMode.GUIDE,
            allow_drive=allow_drive,
            dry_run=self.dry_run,
            fill_light_fn=self._flash_alert,
        )
        self.mid_buttons, self.bottom_buttons = build_ui_buttons()
        self.feedback = TouchFeedback(0.18)
        self.toast = ToastBanner(1.8)
        self._running = True
        self._web_server = None
        self._mcp_server = None
        self._disp = None
        self._ts = None
        self._imu: Optional[ImuTracker] = None
        self._key_watcher = SideKeyWatcher()
        self._token = os.environ.get("PINESPARK_O5_TOKEN", "").strip()

    def _flash_alert(self) -> None:
        if self.dry_run or not HAS_MAIX:
            return
        try:
            self._light.pulse(duty=65.0, duration_sec=0.08)
        except Exception:
            pass

    def handle_action(self, action: str) -> None:
        self.feedback.trigger(action)
        if action == "mode_dry":
            self.brain.set_mode(DiveMode.DRY_RUN)
            self.toast.show("已切至 DRY 演练模式", "info")
        elif action == "mode_guide":
            self.brain.set_mode(DiveMode.GUIDE)
            self.toast.show("GUIDE 引导模式：只画不点", "warn")
        elif action == "mode_bg":
            self.brain.set_mode(DiveMode.BACKGROUND)
            self.toast.show("BG 无障碍后台模式", "ok")
        elif action == "mode_drive":
            res = self.brain.set_mode(DiveMode.DRIVE)
            self.toast.show(res.get("message", "已切 DRIVE") if not res.get("ok") else "已进入 DRIVE 接管模式", "danger" if res.get("ok") else "warn")
        elif action == "next_demo":
            self._demo_idx = (self._demo_idx + 1) % len(DEMO_TASK_KEYS)
            key = DEMO_TASK_KEYS[self._demo_idx]
            self.brain.run_utterance("", demo_key=key, force_demo=True)
            self.toast.show(f"已切剧本: {key}", "info")
        elif action in ("run_task", "primary_cta"):
            if action == "primary_cta" and self.brain.state == DiveState.AWAITING_CONFIRM:
                self.brain.confirm(approved=True)
                self.toast.show("已确认放行高危动作", "ok")
            else:
                key = DEMO_TASK_KEYS[self._demo_idx]
                self.brain.run_utterance("", demo_key=key, force_demo=True)
                self.toast.show("已完成流式规划与标注", "ok")
        elif action == "stop":
            self.brain.emergency_stop(reason="touch_stop")
            self.toast.show("已急停并回到手机桌面", "danger")
        elif action == "quit":
            self.brain.emergency_stop(reason="app_exit")
            self._running = False

    def _start_servers(self) -> None:
        if self.enable_web:
            bind_host = "127.0.0.1" if self.dry_run else DEFAULT_WEB_HOST
            for idx, p in enumerate([self.web_port, 8796, 8797, 0] if self.web_port == DEFAULT_WEB_PORT else [self.web_port]):
                try:
                    srv = create_companion_web_server(self.brain, host=bind_host, port=p)
                    srv.start()
                    self._web_server = srv
                    self.web_port = srv.port
                    break
                except OSError as exc:
                    if exc.errno != errno.EADDRINUSE or idx == 3:
                        raise
        if self.enable_http:
            for idx, p in enumerate([self.port, 18796, 18797, 0] if self.port == DEFAULT_MCP_PORT else [self.port]):
                try:
                    srv = create_mcp_http_server(self.brain, host=DEFAULT_MCP_HOST, port=p, auth_token=self._token)
                    srv.start()
                    self._mcp_server = srv
                    self.port = srv.port
                    break
                except OSError as exc:
                    if exc.errno != errno.EADDRINUSE or idx == 3:
                        raise

    def _close_all(self) -> None:
        try:
            self._light.off()
        except Exception:
            pass
        for attr in ("_web_server", "_mcp_server"):
            srv = getattr(self, attr)
            if srv is not None:
                try:
                    srv.stop()
                finally:
                    setattr(self, attr, None)
        self._key_watcher.close()
        for attr in ("_disp", "_ts"):
            obj = getattr(self, attr)
            if obj is not None and hasattr(obj, "close"):
                try:
                    obj.close()
                except Exception:
                    pass
            setattr(self, attr, None)

    def run(self) -> int:
        busy_ctx = BusyLock(self.cfg.busy_lock_path) if (HAS_MAIX and not self.dry_run) else None
        if busy_ctx is not None:
            busy_ctx.acquire()
        try:
            self._start_servers()
            # 启动即运行默认剧本，确保第 0 帧即呈现 Freefall 标志性墨迹与隐私涂黑
            self.brain.run_utterance("", demo_key=DEMO_TASK_KEYS[self._demo_idx], force_demo=True)

            if not HAS_MAIX or self.dry_run:
                deadline = time.monotonic() + (self.smoke_sec if self.smoke_sec > 0 else 0.1)
                while self._running and time.monotonic() < deadline:
                    time.sleep(0.04)
                return 0

            from maix import app, display, image, touchscreen  # type: ignore

            load_board_font(name="sourcehansans", path=self.cfg.font_path, size=20, set_default=True)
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

            canvas = image.Image(SCREEN_WIDTH, SCREEN_HEIGHT, image.Format.FMT_RGB888)
            fps_meter = FpsMeter(window_sec=0.4)
            start_ts = time.monotonic()
            last_touch_ts = 0.0
            saved = False
            web_url = self._web_server.url if self._web_server is not None else ""

            while self._running and not app.need_exit():
                now_loop = time.monotonic()
                fps = fps_meter.tick(now_loop)
                if self.smoke_sec > 0 and (now_loop - start_ts) >= self.smoke_sec:
                    break

                if self._imu is not None:
                    try:
                        s = self._imu.read()
                        if self.brain.feed_imu(s.acc, s.gyro, s.timestamp):
                            self.toast.show("甩机急停已触发", "danger")
                    except Exception:
                        pass

                ev = self._key_watcher.poll()
                if ev is not None and ev[0] == KEY_FN_CODE and self._key_watcher.is_fn_press(ev):
                    if self.brain.double_tap.tap(now_loop):
                        self.brain.emergency_stop(reason="fn_double_tap")
                        self.toast.show("Fn×2 急停已触发", "danger")
                    else:
                        self.handle_action("primary_cta")

                if self._ts is not None:
                    tx, ty, pressed = self._ts.read()
                    if pressed and (now_loop - last_touch_ts) > 0.25:
                        last_touch_ts = now_loop
                        btn = hit_test(self.mid_buttons + self.bottom_buttons, tx, ty)
                        if btn is not None:
                            self.handle_action(btn.action)

                snap = self.brain.snapshot()
                render_dive_frame(
                    canvas,
                    snap,
                    self.brain.get_masked_frame_bgr(),
                    self.mid_buttons,
                    self.bottom_buttons,
                    web_url=web_url,
                    feedback=self.feedback,
                    toast=self.toast,
                    now_ts=now_loop,
                    fps=fps,
                )
                self._disp.show(canvas)

                if self.save_frame and not saved and (now_loop - start_ts) >= 1.2:
                    Path(self.save_frame).parent.mkdir(parents=True, exist_ok=True)
                    canvas.save(self.save_frame)
                    saved = True

            if self.save_frame and not saved:
                Path(self.save_frame).parent.mkdir(parents=True, exist_ok=True)
                canvas.save(self.save_frame)
            print(
                f"PINEDIVE_DONE mode={self.brain.mode.value} state={self.brain.state.value} "
                f"port={self.port} web_port={self.web_port} url={web_url} fps={fps_meter.value:.1f}"
            )
            return 0
        finally:
            self._close_all()
            if busy_ctx is not None:
                busy_ctx.release()


def parse_args(argv: Optional[List[str]] = None) -> argparse.Namespace:
    parser = argparse.ArgumentParser(description="PineDive 手机版硬件 Skydive（致敬开源 Freefall）")
    parser.add_argument("--dry-run", action="store_true", help="无硬件演练模式")
    parser.add_argument("--smoke-sec", type=float, default=0.0, help="烟雾测试自动退出秒数")
    parser.add_argument("--save-frame", default="", help="保存 640×480 真机截图路径")
    parser.add_argument("--mode", default="guide", choices=[m.value for m in DiveMode], help="初始运行模式")
    parser.add_argument("--allow-drive", action="store_true", help="解锁 DRIVE 接管模式")
    parser.add_argument("--demo", default="guide_renew", choices=DEMO_TASK_KEYS, help="初始演示剧本")
    parser.add_argument("--port", type=int, default=DEFAULT_MCP_PORT, help="本地 MCP HTTP 端口")
    parser.add_argument("--web-port", type=int, default=DEFAULT_WEB_PORT, help=":8786 伴侣控制台端口")
    parser.add_argument("--no-http", action="store_true", help="禁用 MCP HTTP Server")
    parser.add_argument("--no-web", action="store_true", help="禁用伴侣 Web 控制台")
    return parser.parse_args(argv)


def main(argv: Optional[List[str]] = None) -> int:
    args = parse_args(argv)
    return PineDiveApp(
        dry_run=args.dry_run,
        mode=args.mode,
        allow_drive=args.allow_drive,
        demo_key=args.demo,
        port=args.port,
        web_port=args.web_port,
        smoke_sec=args.smoke_sec,
        save_frame=args.save_frame,
        enable_http=not args.no_http,
        enable_web=not args.no_web,
    ).run()


if __name__ == "__main__":
    sys.exit(main())
