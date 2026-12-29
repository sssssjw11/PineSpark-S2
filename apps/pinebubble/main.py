"""PineBubble 主程序（640×480 原生深石墨玻璃 UI · 24 合一潮玩 AI 泡泡伴侣 + `:8789` 工坊）。

致敬并全面超越 OPPO Bubble 社区 20+ 爆改玩法：
- 零板端 Pillow，全部采用 MaixPy 原生几何原语 + `SourceHanSansCN-Regular.otf` + `cv2`/`numpy`；
- 真实复用松果 CAM 独有硬件：摄像头（热成像/黑客矩阵/赛博/像素/鱼眼）、6 轴 `LSM6DSOW` IMU
  （战机 HUD / 摇机敲木鱼 & 摇转盘 & 摇晕桌宠 / 体感玩贪吃蛇、打砖块与陨石躲避）、`B25` 物理呼吸补光灯、
  USB HID 闭麦/截屏/锁屏/老板键/媒体遥控、以及 `:8789` 零 CDN 手机泡泡工坊。
"""

from __future__ import annotations

import argparse
import gc
import math
import sys
import threading
import time
from pathlib import Path
from typing import Any, Dict, List, Optional, Tuple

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
    ShakeDetector,
    SideKeyWatcher,
)
from pinecore.hid_bridge import (  # noqa: E402
    ASCII_KEYMAP,
    HidBridge,
    KEY_SPACE,
    MOD_LCTRL,
    MOD_LGUI,
    MOD_LSHIFT,
    MOD_NONE,
)
from pinecore.qr_matrix import encode_qr_matrix  # noqa: E402
from pinecore.telemetry import BoardTelemetry  # noqa: E402
from pinecore.ui import (  # noqa: E402
    APP_ACCENTS,
    FpsMeter,
    Rect,
    SCREEN_HEIGHT,
    SCREEN_WIDTH,
    THEME,
    ToastBanner,
    TouchFeedback,
    TouchGestureTracker,
    draw_button,
    draw_panel,
    draw_pill,
    draw_progress_bar,
    draw_qr_plate,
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
    from .bubble_server import PineBubbleServer, detect_lan_ip
    from .camera_fx import fx_cyber_edge, fx_fisheye, fx_matrix, fx_pixel_gb, fx_thermal, make_synthetic_demo_frame
    from .mini_games import BreakoutGame, DodgeGame, FlappyGame, Game2048, SnakeGame
    from .modes_core import (
        BUBBLE_CATEGORIES,
        BUBBLE_MODES,
        MODE_MAP,
        WHEEL_PALETTE,
        BadgeGallery,
        BreathMetronomeEngine,
        BubblePetState,
        DanmakuEngine,
        DeskMonitorState,
        FoodWheelEngine,
        MouthpieceDeck,
        MuyuEngine,
        PomodoroTimer,
        QrCardWall,
        StockTickerState,
        TeleprompterEngine,
        TranslatorEngine,
        load_bubble_state,
        modes_in_category,
        save_bubble_state,
    )
else:  # pragma: no cover - MaixApp 独立运行路径
    from bubble_server import PineBubbleServer, detect_lan_ip  # type: ignore
    from camera_fx import fx_cyber_edge, fx_fisheye, fx_matrix, fx_pixel_gb, fx_thermal, make_synthetic_demo_frame  # type: ignore
    from mini_games import BreakoutGame, DodgeGame, FlappyGame, Game2048, SnakeGame  # type: ignore
    from modes_core import (  # type: ignore
        BUBBLE_CATEGORIES,
        BUBBLE_MODES,
        MODE_MAP,
        WHEEL_PALETTE,
        BadgeGallery,
        BreathMetronomeEngine,
        BubblePetState,
        DanmakuEngine,
        DeskMonitorState,
        FoodWheelEngine,
        MouthpieceDeck,
        MuyuEngine,
        PomodoroTimer,
        QrCardWall,
        StockTickerState,
        TeleprompterEngine,
        TranslatorEngine,
        load_bubble_state,
        modes_in_category,
        save_bubble_state,
    )

BUBBLE_ACCENT = APP_ACCENTS["pinebubble"]
CYBER_SUBMODES = ("edge", "pixel", "fisheye")
CYBER_SUBMODE_ZH = {"edge": "赛博线稿", "pixel": "复古像素", "fisheye": "趣味鱼眼"}
CLOCK_STYLES = ("analog", "flip", "cyber", "minimal")
CLOCK_STYLE_ZH = {"analog": "机械表盘", "flip": "复古翻页", "cyber": "赛博光环", "minimal": "极简数字"}


def _is_usb_udc_configured() -> bool:
    try:
        for state_file in Path("/sys/class/udc").glob("*/state"):
            if state_file.read_text(encoding="utf-8", errors="ignore").strip().lower() == "configured":
                return True
    except OSError:
        pass
    return False


def _t(canvas, x: int, y: int, text: str, rgb: Tuple[int, int, int], *, scale: float = 0.76) -> None:
    if canvas is None or not HAS_MAIX:
        return
    s = str(text or "")
    if s:
        canvas.draw_string(int(x), int(y), s, color=make_color(rgb), scale=scale)


def _clip1(text: str, max_cols: float) -> str:
    lines = wrap_text(str(text or ""), max_cols=max_cols, max_lines=1)
    return lines[0] if lines else ""


def _draw_bubble_shell(canvas, cx: int, cy: int, r: int, accent: Tuple[int, int, int]) -> None:
    """绘制克制精密阳极氧化圆屏仪表壳（细 2px 主环 + 极弱外晕，去粗霓虹边）。"""
    if canvas is None or not HAS_MAIX:
        return
    canvas.draw_circle(cx, cy, r + 3, color=make_color(THEME["border_soft"]), thickness=1)
    canvas.draw_circle(cx, cy, r, color=make_color(THEME["inset"]), thickness=-1)
    canvas.draw_circle(cx, cy, r, color=make_color(soft_border(accent, 0.72)), thickness=2)
    canvas.draw_circle(cx, cy, r - 6, color=make_color(THEME["border_soft"]), thickness=1)


def _draw_hub_glyph(canvas, mode_id: str, cx: int, cy: int, col: Tuple[int, int, int]) -> None:
    """纯原生几何微图标（零 Pillow、零占位圆圈）：一眼识别 24 种玩法功能。"""
    c_fg = make_color(col)
    c_hi = make_color(THEME["text"])
    c_dim = make_color(THEME["surface_hi"])
    if mode_id == "pet":
        # 猫耳轮廓 + 柔白双眼
        canvas.draw_circle(cx - 7, cy - 6, 4, color=c_fg, thickness=1)
        canvas.draw_circle(cx + 7, cy - 6, 4, color=c_fg, thickness=1)
        canvas.draw_circle(cx, cy + 2, 9, color=c_fg, thickness=1)
        canvas.draw_circle(cx - 3, cy + 1, 1, color=c_hi, thickness=-1)
        canvas.draw_circle(cx + 3, cy + 1, 1, color=c_hi, thickness=-1)
    elif mode_id == "badge":
        # 双同心徽章圆
        canvas.draw_circle(cx, cy, 11, color=c_fg, thickness=2)
        canvas.draw_circle(cx, cy, 5, color=c_hi, thickness=1)
    elif mode_id == "mouthpiece":
        # 对话方框 + 底部三角尾
        canvas.draw_rect(cx - 10, cy - 8, 20, 13, color=c_fg, thickness=1)
        canvas.draw_line(cx - 4, cy + 5, cx - 7, cy + 9, color=c_fg, thickness=1)
        canvas.draw_line(cx - 7, cy + 9, cx + 1, cy + 5, color=c_fg, thickness=1)
        canvas.draw_line(cx - 6, cy - 2, cx + 6, cy - 2, color=c_hi, thickness=1)
    elif mode_id == "clock":
        # 圆形表盘 + 90° 指针
        canvas.draw_circle(cx, cy, 10, color=c_fg, thickness=1)
        canvas.draw_line(cx, cy, cx, cy - 6, color=c_hi, thickness=2)
        canvas.draw_line(cx, cy, cx + 5, cy, color=c_fg, thickness=2)
    elif mode_id == "danmaku":
        # 三条错位跑马灯细条
        canvas.draw_rect(cx - 10, cy - 7, 15, 3, color=c_fg, thickness=-1)
        canvas.draw_rect(cx - 5, cy - 1, 16, 3, color=c_hi, thickness=-1)
        canvas.draw_rect(cx - 11, cy + 5, 13, 3, color=c_dim, thickness=-1)
    elif mode_id == "qrcard":
        # 2×2 精密二维码方阵
        canvas.draw_rect(cx - 9, cy - 9, 8, 8, color=c_fg, thickness=1)
        canvas.draw_rect(cx + 1, cy - 9, 8, 8, color=c_fg, thickness=1)
        canvas.draw_rect(cx - 9, cy + 1, 8, 8, color=c_fg, thickness=1)
        canvas.draw_rect(cx + 2, cy + 2, 6, 6, color=c_hi, thickness=-1)
    elif mode_id in ("cam_thermal", "cam_matrix", "cam_cyber"):
        # 光学镜头十字准星
        canvas.draw_circle(cx, cy, 9, color=c_fg, thickness=1)
        canvas.draw_circle(cx, cy, 3, color=c_hi, thickness=1)
        canvas.draw_line(cx - 12, cy, cx - 6, cy, color=c_fg, thickness=1)
        canvas.draw_line(cx + 6, cy, cx + 12, cy, color=c_fg, thickness=1)
    elif mode_id == "hud_horizon":
        # 水平仪翼形标
        canvas.draw_circle(cx, cy, 10, color=c_fg, thickness=1)
        canvas.draw_line(cx - 9, cy, cx - 3, cy, color=c_hi, thickness=2)
        canvas.draw_line(cx + 3, cy, cx + 9, cy, color=c_hi, thickness=2)
    elif mode_id == "muyu":
        # 极简木鱼椭圆弧 + 小槌点
        canvas.draw_circle(cx, cy + 2, 9, color=c_fg, thickness=2)
        canvas.draw_line(cx - 6, cy + 2, cx + 6, cy + 2, color=c_dim, thickness=2)
        canvas.draw_circle(cx + 5, cy - 8, 3, color=c_hi, thickness=-1)
    elif mode_id == "food_wheel":
        # 十字分盘 + 顶标
        canvas.draw_circle(cx, cy, 10, color=c_fg, thickness=1)
        canvas.draw_line(cx, cy - 10, cx, cy + 10, color=c_dim, thickness=1)
        canvas.draw_line(cx - 10, cy, cx + 10, cy, color=c_dim, thickness=1)
        canvas.draw_circle(cx, cy, 3, color=c_hi, thickness=-1)
    elif mode_id in ("music_viz", "metronome"):
        # 四根律动竖柱
        for idx, bh in enumerate((6, 14, 10, 16)):
            bx = cx - 9 + idx * 5
            canvas.draw_rect(bx, cy + 8 - bh, 3, bh, color=c_fg if idx % 2 else c_hi, thickness=-1)
    elif mode_id in ("deskmonitor", "ticker"):
        # 折线趋势图
        canvas.draw_line(cx - 10, cy + 6, cx - 3, cy - 1, color=c_dim, thickness=2)
        canvas.draw_line(cx - 3, cy - 1, cx + 3, cy + 3, color=c_fg, thickness=2)
        canvas.draw_line(cx + 3, cy + 3, cx + 10, cy - 7, color=c_hi, thickness=2)
    elif mode_id == "game_2048":
        # 2×2 方格棋盘
        canvas.draw_rect(cx - 9, cy - 9, 8, 8, color=c_fg, thickness=-1)
        canvas.draw_rect(cx + 1, cy - 9, 8, 8, color=c_dim, thickness=-1)
        canvas.draw_rect(cx - 9, cy + 1, 8, 8, color=c_dim, thickness=-1)
        canvas.draw_rect(cx + 1, cy + 1, 8, 8, color=c_hi, thickness=-1)
    else:
        # 通用精密 4 象限圆标
        canvas.draw_rect(cx - 8, cy - 8, 16, 16, color=c_fg, thickness=1)
        canvas.draw_rect(cx - 3, cy - 3, 6, 6, color=c_hi, thickness=-1)


def _rgb_to_maix_image(rgb: np.ndarray):
    """将 RGB uint8 numpy 数组转为 MaixPy `image.Image`（PC 单测安全返回 None）。"""
    if not HAS_MAIX:
        return None
    from maix import image as maix_image

    bgr = cv2.cvtColor(rgb, cv2.COLOR_RGB2BGR)
    return maix_image.cv2image(bgr, bgr=True, copy=True)


class PineBubbleApp:
    """PineBubble 24 合一主控制器（同时支持真机交互与 PC 离屏单测）。"""

    def __init__(
        self,
        *,
        initial_mode: str = "hub",
        enable_web: bool = True,
        web_port: int = 8789,
        dry_run: bool = False,
        state_path: Optional[Path] = None,
        photo_dir: Optional[Path] = None,
    ) -> None:
        self.cfg = load_config()
        self.dry_run = bool(dry_run)
        self.enable_web = bool(enable_web)
        self.web_port = int(web_port)
        self.mode: str = initial_mode if (initial_mode == "hub" or initial_mode in MODE_MAP) else "hub"
        self.active_cat_idx: int = 0
        self.cyber_sub_idx: int = 0
        self.clock_style_idx: int = 0

        self.state_path = Path(state_path) if state_path else Path("/root/pinespark_bubble_state.json")
        self.photo_dir = Path(photo_dir) if photo_dir else Path("/root/pinespark_bubble_badges")
        self.snap_dir = Path("/root/pinespark_bubble_snaps")

        saved = load_bubble_state(self.state_path) if not self.dry_run else {}
        self.pet = BubblePetState(affection=int(saved.get("pet_affection", 20)), hunger=int(saved.get("pet_hunger", 82)))
        self.mouthpiece = MouthpieceDeck()
        self.gallery = BadgeGallery(self.photo_dir)
        self.prompter = TeleprompterEngine()
        self.translator = TranslatorEngine()
        self.desk = DeskMonitorState()
        self.ticker = StockTickerState()
        self.pomo = PomodoroTimer(completed=int(saved.get("pomo_completed", 0)))
        self.breath = BreathMetronomeEngine()
        self.muyu = MuyuEngine(merit=int(saved.get("merit", 0)))
        self.wheel = FoodWheelEngine()
        self.danmaku = DanmakuEngine()

        self.lan_ip = detect_lan_ip()
        self.qr_wall = QrCardWall(f"http://{self.lan_ip}:{self.web_port}/")

        # 五款完整可玩小游戏
        self.g_flappy = FlappyGame(580, 330)
        self.g_snake = SnakeGame(24, 14)
        self.g_breakout = BreakoutGame(580, 330)
        self.g_dodge = DodgeGame(580, 330)
        self.g_2048 = Game2048()
        self.g_flappy.best_score = int(saved.get("best_flappy", 0))
        self.g_snake.best_score = int(saved.get("best_snake", 0))
        self.g_breakout.best_score = int(saved.get("best_breakout", 0))
        self.g_dodge.best_score = int(saved.get("best_dodge", 0))
        self.g_2048.best_score = int(saved.get("best_2048", 0))

        self.telemetry = BoardTelemetry(interval_sec=2.0, enable_wifi_probe=not self.dry_run)
        self.toast = ToastBanner(default_duration_sec=2.1)
        self.feedback = TouchFeedback(duration_sec=0.16)
        self.gesture = TouchGestureTracker(swipe_px=56.0, long_press_sec=0.65, debounce_sec=0.11)
        self.fps_meter = FpsMeter()
        self.imu = ImuTracker()
        self.shake = ShakeDetector(acc_delta_threshold_g=1.15, peak_window_sec=0.55, min_peaks=2, cooldown_sec=1.2)
        self.light = FillLight()
        self.hid = HidBridge(dry_run=self.dry_run)
        self.side_key = SideKeyWatcher()

        self._lock = threading.Lock()
        self._web: Optional[PineBubbleServer] = None
        self._cam = None
        self._cached_qr: Tuple[str, List[List[bool]]] = ("", [])
        self._cached_photo: Tuple[str, Any] = ("", None)
        self._last_rgb_fx: Optional[np.ndarray] = None
        self._last_thermal_info: Dict[str, Any] = {}
        self._music_peaks: List[float] = [0.2] * 24
        self._music_playing: bool = True
        self._running = True
        self._last_save_ts = time.monotonic()

        # 当前帧可点击热区（每帧渲染时刷新）
        self._btn_rects: List[Rect] = []
        self._tile_rects: List[Rect] = []
        self._tab_rects: List[Rect] = []
        self._extra_rects: List[Rect] = []

    def _persist_state(self, force: bool = False) -> None:
        if self.dry_run:
            return
        now = time.monotonic()
        if not force and (now - self._last_save_ts) < 6.0:
            return
        self._last_save_ts = now
        save_bubble_state(
            self.state_path,
            {
                "merit": self.muyu.merit,
                "pet_affection": self.pet.affection,
                "pet_hunger": self.pet.hunger,
                "pomo_completed": self.pomo.completed,
                "best_flappy": self.g_flappy.best_score,
                "best_snake": self.g_snake.best_score,
                "best_breakout": self.g_breakout.best_score,
                "best_dodge": self.g_dodge.best_score,
                "best_2048": self.g_2048.best_score,
            },
        )

    # ------------------------------------------------------------------
    # HTTP `:8789` 伴侣工坊回调
    # ------------------------------------------------------------------

    def get_status_dict(self) -> Dict[str, Any]:
        with self._lock:
            spec = MODE_MAP.get(self.mode)
            return {
                "ok": True,
                "mode": self.mode,
                "mode_title": spec.title if spec else "泡泡首页",
                "merit": self.muyu.merit,
                "pet_affection": self.pet.affection,
                "pet_mood": self.pet.mood,
                "badge_count": len(self.gallery.list_items()),
                "lan_url": f"http://{self.lan_ip}:{self.web_port}/",
                "categories": [{"id": cid, "name": cname} for cid, cname, _ in BUBBLE_CATEGORIES],
                "modes": [
                    {
                        "mode_id": m.mode_id,
                        "title": m.title,
                        "short_title": m.short_title,
                        "subtitle": m.subtitle,
                        "category": m.category,
                    }
                    for m in BUBBLE_MODES
                ],
            }

    def handle_web_command(self, cmd: str, data: Dict[str, Any]) -> Dict[str, Any]:
        with self._lock:
            if cmd == "mode":
                target = str(data.get("mode") or "hub")
                if target != "hub" and target not in MODE_MAP:
                    return {"ok": False, "error": f"未知模式: {target}"}
                self.mode = target
                title = MODE_MAP[target].title if target in MODE_MAP else "泡泡首页"
                self.toast.show(f"工坊切换：{title}", level="info")
                return {"ok": True, "mode": self.mode, "message": f"已切换到 {title}"}

            if cmd == "action":
                act = str(data.get("action") or "")
                if act == "pet_head":
                    q = self.pet.pet_head()
                    self.mode = "pet"
                    self.toast.show(q, level="ok")
                    return {"ok": True, "message": q, "affection": self.pet.affection}
                if act == "muyu_strike":
                    d, crit = self.muyu.strike()
                    self.mode = "muyu"
                    return {"ok": True, "message": f"功德 +{d}{' 暴击!' if crit else ''}", "merit": self.muyu.merit}
                if act == "food_spin":
                    self.mode = "food_wheel"
                    self.wheel.spin()
                    return {"ok": True, "message": "吃啥大转盘已启动!"}
                if act == "next_item":
                    self._trigger_next_in_mode()
                    return {"ok": True, "message": "已切换下一项"}
                return {"ok": False, "error": f"未知动作: {act}"}

            if cmd == "mouthpiece":
                head, sub, _ = self.mouthpiece.set_custom(str(data.get("headline") or ""), str(data.get("subline") or ""))
                self.mode = "mouthpiece"
                self.toast.show(f"嘴替已上屏：{head}", level="ok")
                return {"ok": True, "message": f"嘴替已上屏：{head}", "headline": head, "subline": sub}

            if cmd == "danmaku":
                txt = self.danmaku.set_text(str(data.get("text") or ""))
                self.mode = "danmaku"
                self.toast.show("弹幕已开滚", level="ok")
                return {"ok": True, "message": f"弹幕已开滚：{txt}"}

            if cmd == "teleprompter":
                self.prompter.set_script(str(data.get("script") or ""))
                self.mode = "teleprompter"
                self.toast.show("提词稿已更新", level="ok")
                return {"ok": True, "message": f"已载入 {len(self.prompter.lines)} 行提词"}

            if cmd == "translate":
                src, dst = self.translator.push_translation(str(data.get("source") or ""), str(data.get("target") or ""))
                self.mode = "translator"
                self.toast.show("翻译已上屏", level="ok")
                return {"ok": True, "message": f"{src} -> {dst}"}

            if cmd == "food":
                opts = data.get("options") or []
                if not isinstance(opts, list) or len(opts) < 2:
                    return {"ok": False, "error": "至少提供 2 个菜名"}
                saved = self.wheel.set_options(opts)
                self.mode = "food_wheel"
                self.wheel.spin()
                return {"ok": True, "message": f"已更新 {len(saved)} 个选项并开转"}

            if cmd == "qrcode":
                card = self.qr_wall.set_custom_card(
                    str(data.get("title") or "自定义名片码"),
                    str(data.get("payload") or ""),
                    str(data.get("subtitle") or "来自 :8789 工坊"),
                )
                self.mode = "qrcard"
                self.toast.show("自定义名片码已生成", level="ok")
                return {"ok": True, "message": f"已生成：{card['title']}"}

            if cmd == "pc_stats":
                snap = self.desk.update_pc_stats(data)
                return {"ok": True, "message": f"PC指标已同步 ({snap.host_name})"}

            if cmd == "ticker":
                it = self.ticker.upsert_quote(
                    str(data.get("symbol") or "CUSTOM"),
                    float(data.get("price") or 100.0),
                    float(data.get("change_pct") or 0.0),
                    str(data.get("name") or ""),
                )
                return {"ok": True, "message": f"行情已更新：{it.symbol} {it.price}"}

            if cmd == "badge_upload":
                res = self.gallery.save_uploaded_image(str(data.get("filename") or "badge.jpg"), bytes(data.get("raw") or b""))
                self.mode = "badge"
                self.toast.show("新吧唧已上屏!", level="ok")
                return res

            return {"ok": False, "error": f"不支持的指令: {cmd}"}

    # ------------------------------------------------------------------
    # USB HID 物理宏安全执行
    # ------------------------------------------------------------------

    def _run_hid_macro(self, macro: str) -> None:
        if not self.dry_run and HAS_MAIX and not _is_usb_udc_configured():
            self.toast.show("请先用 USB-C 连电脑以使用物理宏", level="warn")
            self.desk.last_action = "USB未连"
            return
        try:
            if macro == "mute_mic":
                self.hid.tap_combo(MOD_LCTRL | MOD_LSHIFT, ASCII_KEYMAP["m"][1])
                self.desk.mic_muted = not self.desk.mic_muted
                self.desk.last_action = "已闭麦" if self.desk.mic_muted else "已开麦"
                self.toast.show(f"USB 宏：{self.desk.last_action} (Ctrl+Shift+M)", level="ok")
            elif macro == "screenshot":
                self.hid.tap_combo(MOD_LGUI | MOD_LSHIFT, ASCII_KEYMAP["s"][1])
                self.desk.last_action = "已触发截屏"
                self.toast.show("USB 宏：已发 Win+Shift+S 截屏", level="ok")
            elif macro == "lock_screen":
                self.hid.tap_combo(MOD_LGUI, ASCII_KEYMAP["l"][1])
                self.desk.last_action = "已锁屏"
                self.toast.show("USB 宏：已发 Win+L 锁屏", level="ok")
            elif macro == "boss_key":
                self.hid.tap_combo(MOD_LGUI, ASCII_KEYMAP["d"][1])
                self.desk.last_action = "老板键返回桌面"
                self.toast.show("USB 宏：Win+D 极速切桌面", level="warn")
            elif macro == "media_play":
                self.hid.tap_combo(MOD_NONE, KEY_SPACE)
                self._music_playing = not self._music_playing
                self.toast.show("播放" if self._music_playing else "暂停", level="info")
            elif macro == "media_next":
                self.hid.tap_combo(MOD_LCTRL, 0x4F)  # Ctrl+Right
                self.toast.show("已发送下一曲", level="info")
            elif macro == "media_prev":
                self.hid.tap_combo(MOD_LCTRL, 0x50)  # Ctrl+Left
                self.toast.show("已发送上一曲", level="info")
        except Exception as exc:
            self.toast.show(f"HID 宏未就绪: {exc}", level="warn")

    # ------------------------------------------------------------------
    # 交互分发（触屏 / 滑动 / 侧键 Fn / IMU 摇机）
    # ------------------------------------------------------------------

    def _trigger_next_in_mode(self) -> None:
        if self.mode == "mouthpiece":
            self.mouthpiece.next_card()
        elif self.mode == "badge":
            self.gallery.next_item()
        elif self.mode == "clock":
            self.clock_style_idx = (self.clock_style_idx + 1) % len(CLOCK_STYLES)
        elif self.mode == "danmaku":
            self.danmaku.next_preset()
        elif self.mode == "qrcard":
            self.qr_wall.next_card()
        elif self.mode == "translator":
            self.translator.next_phrase()
        elif self.mode == "ticker":
            self.ticker.next_symbol()
        elif self.mode == "cam_cyber":
            self.cyber_sub_idx = (self.cyber_sub_idx + 1) % len(CYBER_SUBMODES)

    def _save_camera_snapshot(self) -> None:
        if self._last_rgb_fx is None:
            self.toast.show("等待画面就绪…", level="warn")
            return
        try:
            self.snap_dir.mkdir(parents=True, exist_ok=True)
            fn = f"bubble_{self.mode}_{int(time.time())}.jpg"
            bgr = cv2.cvtColor(self._last_rgb_fx, cv2.COLOR_RGB2BGR)
            cv2.imwrite(str(self.snap_dir / fn), bgr)
            self.light.pulse(duty=45.0, duration_sec=0.06)
            self.toast.show(f"已存相册：{fn[-14:]}", level="ok")
        except Exception as exc:
            self.toast.show(f"拍照失败：{exc}", level="danger")

    def on_fn_press(self, now: Optional[float] = None) -> None:
        ts = time.monotonic() if now is None else float(now)
        if self.mode == "hub":
            self.active_cat_idx = (self.active_cat_idx + 1) % len(BUBBLE_CATEGORIES)
        elif self.mode == "pet":
            self.toast.show(self.pet.pet_head(ts), level="ok")
        elif self.mode == "muyu":
            d, crit = self.muyu.strike(ts)
            if crit:
                self.light.pulse(duty=40.0, duration_sec=0.05)
            self._persist_state()
        elif self.mode == "food_wheel":
            self.wheel.spin()
        elif self.mode == "game_flappy":
            self.g_flappy.flap()
        elif self.mode == "pomodoro":
            self.pomo.toggle()
        elif self.mode == "teleprompter":
            self.prompter.paused = not self.prompter.paused
            self.toast.show("提词暂停" if self.prompter.paused else "提词继续", level="info")
        elif self.mode in ("cam_thermal", "cam_matrix", "cam_cyber"):
            self._save_camera_snapshot()
        elif self.mode == "deskmonitor":
            self._run_hid_macro("mute_mic")
        else:
            self._trigger_next_in_mode()

    def on_shake(self, now: Optional[float] = None) -> None:
        ts = time.monotonic() if now is None else float(now)
        if self.mode == "pet":
            self.toast.show(self.pet.on_shake(ts), level="warn")
        elif self.mode == "muyu":
            self.muyu.strike(ts)
            self._persist_state()
        elif self.mode == "food_wheel":
            self.wheel.spin()
            self.toast.show("摇签成功！转盘启动", level="ok")
        elif self.mode == "mouthpiece":
            head, _, _ = self.mouthpiece.random_card()
            self.toast.show(f"摇一摇换嘴替：{head}", level="info")

    def handle_action(self, action: str, now: Optional[float] = None) -> None:
        ts = time.monotonic() if now is None else float(now)
        self.feedback.trigger(action, now=ts)
        if action == "quit":
            self._running = False
            return
        if action == "hub":
            self.mode = "hub"
            self.light.off()
            return
        if action.startswith("cat:"):
            cid = action.split(":", 1)[1]
            for i, (c, _, _) in enumerate(BUBBLE_CATEGORIES):
                if c == cid:
                    self.active_cat_idx = i
                    break
            return
        if action.startswith("mode:"):
            target = action.split(":", 1)[1]
            if target in MODE_MAP:
                self.mode = target
                self.light.off()
            return
        if action == "pet_head":
            self.toast.show(self.pet.pet_head(ts), level="ok")
            self._persist_state()
        elif action == "pet_feed":
            self.toast.show(self.pet.feed(ts), level="ok")
            self._persist_state()
        elif action == "pet_shake":
            self.toast.show(self.pet.on_shake(ts), level="warn")
        elif action == "next":
            self._trigger_next_in_mode()
        elif action == "rand_mouth":
            self.mouthpiece.random_card()
        elif action == "badge_auto":
            self.gallery.auto_slide = not self.gallery.auto_slide
            self.toast.show("轮播已开" if self.gallery.auto_slide else "轮播暂停", level="info")
        elif action == "prompter_mode":
            self.prompter.voice_follow = not self.prompter.voice_follow
            self.toast.show("语音跟读模式" if self.prompter.voice_follow else "匀速自动滚动", level="info")
        elif action == "prompter_pause":
            self.prompter.paused = not self.prompter.paused
        elif action == "prompter_reset":
            self.prompter.reset()
        elif action == "prompter_faster":
            self.prompter.speed_px_s = min(90.0, self.prompter.speed_px_s + 10.0)
            self.toast.show(f"速度 {int(self.prompter.speed_px_s)}px/s", level="info")
        elif action == "trans_lang":
            lang = self.translator.toggle_lang()
            self.toast.show("切换为：英汉互译" if lang == "en" else "切换为：日汉互译", level="info")
        elif action in ("mute_mic", "screenshot", "lock_screen", "boss_key", "media_play", "media_next", "media_prev"):
            self._run_hid_macro(action)
        elif action == "ticker_color":
            self.ticker.cn_color = not self.ticker.cn_color
            self.toast.show("A股红涨绿跌" if self.ticker.cn_color else "美股绿涨红跌", level="info")
        elif action == "pomo_toggle":
            self.pomo.toggle()
        elif action == "pomo_preset":
            self.toast.show(f"番茄档位：{self.pomo.cycle_preset()}", level="info")
        elif action == "pomo_reset":
            self.pomo.reset()
        elif action == "breath_sub":
            sub = self.breath.toggle_submode()
            self.toast.show("4-7-8 物理呼吸灯" if sub == "breath" else f"节拍器 {self.breath.bpm} BPM", level="info")
        elif action == "bpm_minus":
            self.breath.adjust_bpm(-8)
        elif action == "bpm_plus":
            self.breath.adjust_bpm(+8)
        elif action == "snap":
            self._save_camera_snapshot()
        elif action == "muyu_hit":
            _, crit = self.muyu.strike(ts)
            if crit:
                self.light.pulse(duty=42.0, duration_sec=0.05)
            self._persist_state()
        elif action == "muyu_auto":
            self.muyu.auto_tap = not self.muyu.auto_tap
            self.toast.show("自动挂机敲木鱼：开" if self.muyu.auto_tap else "自动敲击已停", level="info")
        elif action == "wheel_spin":
            self.wheel.spin()
        elif action == "game_reset":
            if self.mode == "game_flappy":
                self.g_flappy.reset()
            elif self.mode == "game_snake":
                self.g_snake.reset()
            elif self.mode == "game_breakout":
                self.g_breakout.reset()
            elif self.mode == "game_dodge":
                self.g_dodge.reset()
            elif self.mode == "game_2048":
                self.g_2048.reset()
        elif action == "flappy_flap":
            self.g_flappy.flap()
        elif action.startswith("dir:"):
            d = action.split(":", 1)[1]
            if self.mode == "game_snake":
                dmap = {"left": (-1, 0), "right": (1, 0), "up": (0, -1), "down": (0, 1)}
                self.g_snake.set_direction(*dmap[d])
            elif self.mode == "game_2048":
                self.g_2048.move(d)
                self._persist_state()
            elif self.mode == "game_dodge":
                self.g_dodge.nudge(-42.0 if d == "left" else 42.0)

    def handle_touch_event(self, ev, now: Optional[float] = None) -> None:
        ts = time.monotonic() if now is None else float(now)
        if ev is None:
            return
        # 滑动手势优先分发给游戏与分页
        if ev.kind in ("swipe_left", "swipe_right"):
            if self.mode == "hub":
                delta = 1 if ev.kind == "swipe_left" else -1
                self.active_cat_idx = (self.active_cat_idx + delta) % len(BUBBLE_CATEGORIES)
                return
            if self.mode == "game_2048":
                self.g_2048.move("left" if ev.kind == "swipe_left" else "right")
                return
            if self.mode == "game_snake":
                self.g_snake.set_direction(-1 if ev.kind == "swipe_left" else 1, 0)
                return
            if self.mode in ("mouthpiece", "badge", "clock", "danmaku", "qrcard", "translator", "ticker"):
                self._trigger_next_in_mode()
                return

        if ev.kind == "tap":
            # 优先命中按钮、瓷砖、Tab 与额外热区
            for group in (self._btn_rects, self._tab_rects, self._tile_rects, self._extra_rects):
                hit = hit_test(group, ev.x, ev.y)
                if hit is not None:
                    self.handle_action(hit.action, now=ts)
                    return

            # 主画布直接点击交互（高度还原圆屏直觉！）
            if 44 <= ev.y <= 408:
                if self.mode == "pet":
                    self.toast.show(self.pet.pet_head(ts), level="ok")
                elif self.mode == "muyu":
                    self.handle_action("muyu_hit", now=ts)
                elif self.mode == "food_wheel":
                    self.wheel.spin()
                elif self.mode == "game_flappy":
                    self.g_flappy.flap()
                elif self.mode == "game_breakout":
                    self.g_breakout.move_paddle_to(ev.x - 30.0)
                elif self.mode == "game_dodge":
                    self.g_dodge.nudge(-48.0 if ev.x < 320 else 48.0)
                elif self.mode == "game_2048":
                    # 点四象限也可滑动 2048，兼容轻点玩家
                    dx, dy = ev.x - 320.0, ev.y - 220.0
                    if abs(dx) >= abs(dy):
                        self.g_2048.move("right" if dx > 0 else "left")
                    else:
                        self.g_2048.move("down" if dy > 0 else "up")
                elif self.mode == "game_snake":
                    dx, dy = ev.x - 320.0, ev.y - 220.0
                    if abs(dx) >= abs(dy):
                        self.g_snake.set_direction(1 if dx > 0 else -1, 0)
                    else:
                        self.g_snake.set_direction(0, 1 if dy > 0 else -1)
                elif self.mode in ("mouthpiece", "badge", "clock", "danmaku", "qrcard", "translator", "ticker"):
                    self._trigger_next_in_mode()

    # ------------------------------------------------------------------
    # 摄像头按需获取与帧推进
    # ------------------------------------------------------------------

    def _ensure_camera(self, needed: bool) -> None:
        if not HAS_MAIX or self.dry_run:
            return
        if needed and self._cam is None:
            from maix import camera

            self._cam = camera.Camera(640, 480)
        elif not needed and self._cam is not None:
            try:
                self._cam.close()
            except Exception:
                pass
            self._cam = None
            gc.collect()

    def _capture_camera_rgb(self, now: float) -> np.ndarray:
        if self._cam is not None and HAS_MAIX:
            from maix import image as maix_image

            frame = self._cam.read()
            if frame is not None:
                bgr = maix_image.image2cv(frame, ensure_bgr=True, copy=False)
                small_bgr = cv2.resize(bgr, (320, 240), interpolation=cv2.INTER_AREA)
                return cv2.cvtColor(small_bgr, cv2.COLOR_BGR2RGB)
        return make_synthetic_demo_frame(320, 240, tick=now)

    def _get_qr_matrix(self, payload: str) -> List[List[bool]]:
        if self._cached_qr[0] != payload:
            try:
                mat = encode_qr_matrix(payload, ecc="M")
            except Exception:
                mat = encode_qr_matrix(payload[:120], ecc="L")
            self._cached_qr = (payload, mat)
        return self._cached_qr[1]

    # ------------------------------------------------------------------
    # 主渲染器（全部 24 种玩法 + Hub 泡泡首页）
    # ------------------------------------------------------------------

    def render(self, canvas, *, dt: float, now: float, roll_deg: float = 0.0, pitch_deg: float = 0.0, acc_g: float = 1.0) -> None:
        self._tile_rects = []
        self._tab_rects = []
        self._extra_rects = []

        spec = MODE_MAP.get(self.mode)
        accent = spec.color if spec else BUBBLE_ACCENT
        status_text = spec.title if spec else f"24合一 · :{self.web_port}"

        if canvas is not None and HAS_MAIX:
            canvas.draw_rect(0, 0, SCREEN_WIDTH, SCREEN_HEIGHT, color=make_color(THEME["bg"]), thickness=-1)
            tel_snap = self.telemetry.sample(now)
            draw_top_bar(
                canvas,
                "PineBubble",
                accent=BUBBLE_ACCENT,
                pills=[{"text": status_text, "dot_rgb": accent}],
                fn_hint="[Fn]互动",
                fps=self.fps_meter.value,
                telemetry=tel_snap.temp_badge(),
            )

        tilt_x = max(-1.0, min(1.0, roll_deg / 28.0))
        tilt_y = max(-1.0, min(1.0, pitch_deg / 28.0))

        # 分发具体玩法逻辑与绘制
        if self.mode == "hub":
            self._render_hub(canvas)
        elif self.mode == "pet":
            self.pet.step(dt, tilt_x=tilt_x, tilt_y=tilt_y, now=now)
            self._render_pet(canvas, now)
        elif self.mode == "badge":
            self.gallery.tick(now)
            self._render_badge(canvas, now)
        elif self.mode == "mouthpiece":
            self._render_mouthpiece(canvas)
        elif self.mode == "clock":
            self._render_clock(canvas, now)
        elif self.mode == "danmaku":
            self.danmaku.step(dt)
            self._render_danmaku(canvas)
        elif self.mode == "qrcard":
            self._render_qrcard(canvas)
        elif self.mode == "teleprompter":
            # 演示平滑模拟或实时节奏输入
            sim_voice = 0.25 if (int(now) % 6) < 4 else 0.04
            self.prompter.step(dt, voice_level=sim_voice, now=now)
            self._render_teleprompter(canvas)
        elif self.mode == "translator":
            self._render_translator(canvas)
        elif self.mode == "deskmonitor":
            self._render_deskmonitor(canvas, now)
        elif self.mode == "ticker":
            self.ticker.tick(now)
            self._render_ticker(canvas)
        elif self.mode == "pomodoro":
            if self.pomo.step(dt):
                self.light.pulse(duty=45.0, duration_sec=0.18)
                self.toast.show("番茄专注完成！休息一下吧", level="ok")
                self._persist_state(force=True)
            self._render_pomodoro(canvas)
        elif self.mode == "metronome":
            info = self.breath.step(dt)
            if not self.dry_run and HAS_MAIX:
                duty = round(info["level"] * 38.0, 1) if info["submode"] == "breath" else (35.0 if info["beat_pulse"] else 0.0)
                self.light.set_duty(duty)
            self._render_metronome(canvas, info)
        elif self.mode in ("cam_thermal", "cam_matrix", "cam_cyber"):
            self._render_camera_fx(canvas, now)
        elif self.mode == "hud_horizon":
            self._render_hud_horizon(canvas, roll_deg, pitch_deg, acc_g)
        elif self.mode == "music_viz":
            self._render_music_viz(canvas, dt, now)
        elif self.mode == "muyu":
            self.muyu.step(dt, now=now)
            self._render_muyu(canvas)
        elif self.mode == "food_wheel":
            if self.wheel.step(dt):
                self.toast.show(f"今天就吃：{self.wheel.selected}！", level="ok")
            self._render_food_wheel(canvas)
        elif self.mode == "game_flappy":
            self.g_flappy.step(dt)
            self._render_flappy(canvas)
        elif self.mode == "game_snake":
            self.g_snake.apply_tilt(tilt_x, tilt_y)
            self.g_snake.step(dt)
            self._render_snake(canvas)
        elif self.mode == "game_breakout":
            self.g_breakout.step(dt, tilt_x=tilt_x)
            self._render_breakout(canvas)
        elif self.mode == "game_dodge":
            self.g_dodge.step(dt, tilt_x=tilt_x)
            self._render_dodge(canvas)
        elif self.mode == "game_2048":
            self._render_2048(canvas)

        # 绘制底栏按钮与 Toast（退出强锁 exit 终结七十二变；单主 CTA）
        if canvas is not None and HAS_MAIX:
            primary_actions = {"muyu_hit", "wheel_spin", "flappy_flap", "pet_head", "snap", "pomo_toggle"}
            for r in self._btn_rects:
                if r.action == "quit":
                    variant = "exit"
                elif r.action in primary_actions:
                    variant = "primary"
                elif self.mode == "hub" and r.action == "mode:qrcard":
                    variant = "active"
                else:
                    variant = "secondary"
                draw_button(
                    canvas,
                    r,
                    accent=BUBBLE_ACCENT,
                    variant=variant,
                    pressed=self.feedback.is_pressed(r.action, now=now),
                )
            draw_toast(canvas, self.toast, now=now, y=380 if self.mode == "qrcard" else 50)

    # ------------------------------------------------------------------
    # 各页面精细绘制实现
    # ------------------------------------------------------------------

    def _render_hub(self, canvas) -> None:
        # 顶部分类 Tab（统一沉稳紫蓝单主色，去彩虹争艳）
        tab_w = 148
        for idx, (cid, cname, _ccol) in enumerate(BUBBLE_CATEGORIES):
            rx = 12 + idx * (tab_w + 8)
            rect = Rect(rx, 50, tab_w, 34, cname, f"cat:{cid}")
            self._tab_rects.append(rect)
            active = idx == self.active_cat_idx
            if canvas is not None and HAS_MAIX:
                draw_button(canvas, rect, accent=BUBBLE_ACCENT, variant="active" if active else "ghost", scale=0.76)

        cid, cname, _ccol = BUBBLE_CATEGORIES[self.active_cat_idx]
        items = modes_in_category(cid)

        # 精密卡片瓷砖网格（y=96..402）：去 6 根彩虹顶条和亮框胶囊，换专属几何微图标
        cols = 4 if len(items) > 6 else 3
        gap = 10
        tw = (SCREEN_WIDTH - 24 - gap * (cols - 1)) // cols
        th = 146
        for i, m in enumerate(items):
            r_idx = i // cols
            c_idx = i % cols
            x = 12 + c_idx * (tw + gap)
            y = 96 + r_idx * (th + 10)
            tile = Rect(x, y, tw, th, m.title, f"mode:{m.mode_id}")
            self._tile_rects.append(tile)
            if canvas is not None and HAS_MAIX:
                draw_panel(canvas, x, y, tw, th, radius=10, elevated=False)
                # 圆形深槽底 + 专属几何微图标
                draw_rounded_rect(canvas, x + 14, y + 18, 40, 40, 10, fill=THEME["inset"], border=THEME["border_soft"], border_thickness=1)
                _draw_hub_glyph(canvas, m.mode_id, x + 34, y + 38, BUBBLE_ACCENT if i == 0 else m.color)
                _t(canvas, x + 64, y + 26, m.short_title if cols == 4 else m.title, THEME["text"], scale=0.84 if cols == 3 else 0.78)
                if cols == 4:
                    _t(canvas, x + 14, y + 78, _clip1(m.title, 10.0), THEME["text"], scale=0.70)
                    _t(canvas, x + 14, y + 106, _clip1(m.subtitle, 14.5), THEME["muted"], scale=0.58)
                else:
                    _t(canvas, x + 14, y + 78, _clip1(m.subtitle, 18.0), THEME["muted"], scale=0.66)
                    tag = "圆屏美学" if m.circular_shell else ("真机相机" if m.needs_camera else "触控交互")
                    canvas.draw_rect(x + 14, y + 114, 2, 12, color=make_color(BUBBLE_ACCENT), thickness=-1)
                    _t(canvas, x + 22, y + 112, tag, THEME["muted"], scale=0.60)

        self._btn_rects = layout_bottom_bar(
            [
                ("萌宠", "mode:pet"),
                ("热成像", "mode:cam_thermal"),
                ("木鱼", "mode:muyu"),
                ("转盘", "mode:food_wheel"),
                ("扫码工坊", "mode:qrcard"),
                ("退出", "quit"),
            ],
            width=SCREEN_WIDTH,
            height=SCREEN_HEIGHT,
            bar_height=56,
            margin=10,
            gap=6,
        )

    def _render_pet(self, canvas, now: float) -> None:
        cx, cy, r = 200, 228, 152
        accent = MODE_MAP["pet"].color
        if canvas is not None and HAS_MAIX:
            _draw_bubble_shell(canvas, cx, cy, r, accent)
            px = int(cx + self.pet.offset_x)
            py = int(cy + self.pet.offset_y + math.sin(now * 2.6) * 5.0)
            # Q 萌圆脸泡泡体
            body_col = (244, 114, 182) if self.pet.mood != "dizzy" else (167, 139, 250)
            canvas.draw_circle(px, py, 68, color=make_color(body_col), thickness=-1)
            canvas.draw_circle(px - 22, py - 24, 10, color=make_color((253, 224, 240)), thickness=-1)
            # 两只萌耳
            canvas.draw_circle(px - 44, py - 50, 20, color=make_color(body_col), thickness=-1)
            canvas.draw_circle(px + 44, py - 50, 20, color=make_color(body_col), thickness=-1)
            canvas.draw_circle(px - 44, py - 50, 10, color=make_color((251, 207, 232)), thickness=-1)
            canvas.draw_circle(px + 44, py - 50, 10, color=make_color((251, 207, 232)), thickness=-1)

            # 眼睛与嘴
            blink = (int(now * 3.0) % 11) == 0
            if self.pet.mood == "dizzy":
                for ex in (px - 22, px + 22):
                    canvas.draw_line(ex - 8, py - 12, ex + 8, py + 4, color=make_color((25, 14, 30)), thickness=3)
                    canvas.draw_line(ex + 8, py - 12, ex - 8, py + 4, color=make_color((25, 14, 30)), thickness=3)
                canvas.draw_circle(px, py + 24, 9, color=make_color((25, 14, 30)), thickness=3)
            elif self.pet.mood == "happy":
                for ex in (px - 22, px + 22):
                    canvas.draw_line(ex - 10, py - 2, ex, py - 12, color=make_color((25, 14, 30)), thickness=3)
                    canvas.draw_line(ex, py - 12, ex + 10, py - 2, color=make_color((25, 14, 30)), thickness=3)
                canvas.draw_line(px - 12, py + 18, px, py + 26, color=make_color((25, 14, 30)), thickness=3)
                canvas.draw_line(px, py + 26, px + 12, py + 18, color=make_color((25, 14, 30)), thickness=3)
            elif self.pet.mood == "sleepy" or blink:
                canvas.draw_line(px - 32, py - 6, px - 12, py - 6, color=make_color((25, 14, 30)), thickness=3)
                canvas.draw_line(px + 12, py - 6, px + 32, py - 6, color=make_color((25, 14, 30)), thickness=3)
                canvas.draw_line(px - 8, py + 18, px + 8, py + 18, color=make_color((25, 14, 30)), thickness=2)
            else:
                canvas.draw_circle(px - 22, py - 8, 9, color=make_color((25, 14, 30)), thickness=-1)
                canvas.draw_circle(px + 22, py - 8, 9, color=make_color((25, 14, 30)), thickness=-1)
                canvas.draw_circle(px - 25, py - 11, 3, color=make_color((255, 255, 255)), thickness=-1)
                canvas.draw_circle(px + 19, py - 11, 3, color=make_color((255, 255, 255)), thickness=-1)
                canvas.draw_line(px - 10, py + 16, px, py + 22, color=make_color((25, 14, 30)), thickness=3)
                canvas.draw_line(px, py + 22, px + 10, py + 16, color=make_color((25, 14, 30)), thickness=3)

            # 腮红与飘心
            canvas.draw_circle(px - 38, py + 8, 8, color=make_color((251, 113, 133)), thickness=-1)
            canvas.draw_circle(px + 38, py + 8, 8, color=make_color((251, 113, 133)), thickness=-1)
            for p in self.pet.particles:
                _t(canvas, int(cx + p.x), int(cy + p.y), p.text, (253, 164, 175), scale=0.95)

            # 右侧状态卡片（精密暗板 + 大号仪表数值）
            draw_panel(canvas, 376, 66, 250, 326, radius=10, accent_bar=accent)
            _t(canvas, 394, 84, f"{self.pet.name} · 桌面搭子", THEME["text"], scale=0.84)
            _t(canvas, 394, 120, _clip1(self.pet.quote, 22.0), THEME["muted"], scale=0.66)
            _t(canvas, 394, 156, "好感度", THEME["muted"], scale=0.64)
            from pinecore.ui import _measure_text as _ui_measure
            aff_txt = f"{self.pet.affection:03d}"
            aff_w, _ = _ui_measure(aff_txt, 0.92)
            _t(canvas, 394 + 212 - aff_w, 148, aff_txt, accent, scale=0.92)
            draw_progress_bar(canvas, 394, 182, 212, 8, min(1.0, (self.pet.affection % 100) / 100.0), fill_rgb=accent)
            _t(canvas, 394, 210, "饱食度", THEME["muted"], scale=0.64)
            hng_txt = f"{self.pet.hunger:3d}%"
            hng_w, _ = _ui_measure(hng_txt, 0.92)
            _t(canvas, 394 + 212 - hng_w, 202, hng_txt, THEME["ok"], scale=0.92)
            draw_progress_bar(canvas, 394, 236, 212, 8, self.pet.hunger / 100.0, fill_rgb=THEME["ok"])
            canvas.draw_line(394, 266, 606, 266, color=make_color(THEME["border_soft"]), thickness=1)
            _t(canvas, 394, 282, "互动方式", THEME["text"], scale=0.68)
            _t(canvas, 394, 308, "点圆屏撸头冒爱心", THEME["muted"], scale=0.62)
            _t(canvas, 394, 332, "倾斜机身物理滑动", THEME["muted"], scale=0.62)
            _t(canvas, 394, 356, "轻摇松果触发头晕", THEME["muted"], scale=0.62)

        self._btn_rects = layout_bottom_bar(
            [("首页", "hub"), ("撸头 +2", "pet_head"), ("喂小鱼干", "pet_feed"), ("摇晕它", "pet_shake"), ("退出", "quit")],
            width=SCREEN_WIDTH, height=SCREEN_HEIGHT, bar_height=56, margin=10, gap=6,
        )

    def _render_badge(self, canvas, now: float) -> None:
        item = self.gallery.current()
        cx, cy, r = 200, 228, 152
        accent = MODE_MAP["badge"].color
        if canvas is not None and HAS_MAIX:
            _draw_bubble_shell(canvas, cx, cy, r, accent)
            if item["kind"] == "builtin":
                c1, c2 = item["c1"], item["c2"]
                canvas.draw_circle(cx, cy, r - 12, color=make_color((18, 16, 32)), thickness=-1)
                canvas.draw_circle(cx, cy, r - 22, color=make_color(c1), thickness=4)
                canvas.draw_circle(cx, cy, r - 48, color=make_color(c2), thickness=2)
                # 动态旋转星轨光点
                for k in range(6):
                    ang = now * 0.9 + k * (math.pi / 3.0)
                    sx = int(cx + math.cos(ang) * (r - 36))
                    sy = int(cy + math.sin(ang) * (r - 36))
                    canvas.draw_circle(sx, sy, 6 if k % 2 == 0 else 4, color=make_color(c1 if k % 2 == 0 else c2), thickness=-1)
                _t(canvas, cx - 72, cy - 34, item["tag"], c2, scale=0.88)
                _t(canvas, cx - 84, cy + 4, item["motto"], THEME["text"], scale=1.08)
                _t(canvas, cx - 64, cy + 52, item["title"], c1, scale=0.72)
            else:
                path = item["path"]
                if self._cached_photo[0] != path:
                    raw = cv2.imread(path)
                    if raw is not None:
                        sq = cv2.resize(raw, (240, 240), interpolation=cv2.INTER_AREA)
                        rgb = cv2.cvtColor(sq, cv2.COLOR_BGR2RGB)
                        self._cached_photo = (path, _rgb_to_maix_image(rgb))
                if self._cached_photo[1] is not None:
                    canvas.draw_image(cx - 120, cy - 120, self._cached_photo[1])
                    canvas.draw_circle(cx, cy, r, color=make_color(accent), thickness=4)

            draw_rounded_rect(canvas, 376, 66, 250, 326, 16, fill=THEME["surface"], border=THEME["border"], border_thickness=1)
            _t(canvas, 394, 86, "电子吧唧 · 痛屏相册", accent, scale=0.84)
            _t(canvas, 394, 126, f"当前：{_clip1(item['title'], 12.0)}", THEME["text"], scale=0.76)
            _t(canvas, 394, 162, f"素材总数：{len(self.gallery.list_items())} 张", THEME["muted"], scale=0.70)
            _t(canvas, 394, 196, f"自动轮播：{'每5秒切换' if self.gallery.auto_slide else '已锁定当前'}", THEME["ok"] if self.gallery.auto_slide else THEME["warn"], scale=0.70)
            _t(canvas, 394, 244, "手机传本命图上屏：", THEME["text"], scale=0.70)
            _t(canvas, 394, 274, f"{self.lan_ip}:{self.web_port}", (56, 189, 248), scale=0.70)
            _t(canvas, 394, 306, "支持任意 JPG / PNG 痛图", THEME["muted"], scale=0.64)
            _t(canvas, 394, 334, "存松果 50GB 随身不掉画质", THEME["muted"], scale=0.64)

        self._btn_rects = layout_bottom_bar(
            [("首页", "hub"), ("下一张", "next"), ("轮播开关", "badge_auto"), ("扫码传图", "mode:qrcard"), ("退出", "quit")],
            width=SCREEN_WIDTH, height=SCREEN_HEIGHT, bar_height=56, margin=10, gap=6,
        )

    def _render_mouthpiece(self, canvas) -> None:
        head, sub, col = self.mouthpiece.current
        if canvas is not None and HAS_MAIX:
            draw_rounded_rect(canvas, 20, 62, 600, 332, 22, fill=(16, 20, 30), border=col, border_thickness=3)
            draw_pill(canvas, 44, 84, 152, 30, "电子嘴替 · ON AIR", fill=THEME["surface_alt"], border=col, fg=col, dot_rgb=col, scale=0.66)
            _t(canvas, 480, 90, f"{self.mouthpiece.index + 1}/{len(self.mouthpiece.cards)}", THEME["muted"], scale=0.74)
            # 超大高冲击宣言主标题
            _t(canvas, 56, 156, _clip1(head, 12.0), col, scale=2.15)
            canvas.draw_line(56, 250, 584, 250, color=make_color(THEME["border"]), thickness=2)
            _t(canvas, 56, 274, _clip1(sub, 24.0), THEME["text"], scale=0.92)
            _t(canvas, 56, 344, f"轻点屏幕 / 摇一摇换词 · 手机改字 {self.lan_ip}:{self.web_port}", THEME["muted"], scale=0.64)

        self._btn_rects = layout_bottom_bar(
            [("首页", "hub"), ("下一句", "next"), ("摇一摇随机", "rand_mouth"), ("扫码自定义", "mode:qrcard"), ("退出", "quit")],
            width=SCREEN_WIDTH, height=SCREEN_HEIGHT, bar_height=56, margin=10, gap=6,
        )

    def _render_clock(self, canvas, now: float) -> None:
        style = CLOCK_STYLES[self.clock_style_idx]
        lt = time.localtime()
        hh, mm, ss = lt.tm_hour, lt.tm_min, lt.tm_sec
        date_str = f"{lt.tm_year}-{lt.tm_mon:02d}-{lt.tm_mday:02d}"
        cx, cy, r = 200, 228, 152
        accent = MODE_MAP["clock"].color
        if canvas is not None and HAS_MAIX:
            _draw_bubble_shell(canvas, cx, cy, r, accent)
            if style == "analog":
                for i in range(12):
                    ang = math.radians(i * 30 - 90)
                    r1 = r - 24 if i % 3 == 0 else r - 18
                    canvas.draw_line(
                        int(cx + math.cos(ang) * r1), int(cy + math.sin(ang) * r1),
                        int(cx + math.cos(ang) * (r - 8)), int(cy + math.sin(ang) * (r - 8)),
                        color=make_color(THEME["text"] if i % 3 == 0 else THEME["muted"]),
                        thickness=3 if i % 3 == 0 else 1,
                    )
                for ang_deg, length, col, thk in (
                    ((hh % 12 + mm / 60.0) * 30 - 90, 74, THEME["text"], 5),
                    ((mm + ss / 60.0) * 6 - 90, 108, accent, 3),
                    (ss * 6 - 90, 124, (244, 114, 182), 2),
                ):
                    a = math.radians(ang_deg)
                    canvas.draw_line(cx, cy, int(cx + math.cos(a) * length), int(cy + math.sin(a) * length), color=make_color(col), thickness=thk)
                canvas.draw_circle(cx, cy, 7, color=make_color(accent), thickness=-1)
            elif style == "flip":
                draw_rounded_rect(canvas, cx - 108, cy - 54, 98, 108, 12, fill=(24, 30, 44), border=accent, border_thickness=2)
                draw_rounded_rect(canvas, cx + 10, cy - 54, 98, 108, 12, fill=(24, 30, 44), border=accent, border_thickness=2)
                _t(canvas, cx - 90, cy - 28, f"{hh:02d}", THEME["text"], scale=2.1)
                _t(canvas, cx + 28, cy - 28, f"{mm:02d}", THEME["text"], scale=2.1)
                canvas.draw_line(cx - 106, cy, cx + 106, cy, color=make_color(THEME["bg"]), thickness=2)
                _t(canvas, cx - 22, cy + 72, f":{ss:02d}", accent, scale=0.95)
            elif style == "cyber":
                canvas.draw_circle(cx, cy, r - 24, color=make_color((232, 121, 249)), thickness=2)
                ang = math.radians(ss * 6 - 90)
                canvas.draw_circle(int(cx + math.cos(ang) * (r - 24)), int(cy + math.sin(ang) * (r - 24)), 8, color=make_color((34, 211, 238)), thickness=-1)
                _t(canvas, cx - 92, cy - 32, f"{hh:02d}:{mm:02d}", (34, 211, 238), scale=1.95)
                _t(canvas, cx - 44, cy + 44, f"SEC {ss:02d}", (232, 121, 249), scale=0.92)
            else:
                _t(canvas, cx - 96, cy - 34, f"{hh:02d}:{mm:02d}", THEME["text"], scale=2.05)
                _t(canvas, cx - 54, cy + 44, date_str, THEME["muted"], scale=0.76)

            draw_rounded_rect(canvas, 376, 66, 250, 326, 16, fill=THEME["surface"], border=THEME["border"], border_thickness=1)
            _t(canvas, 394, 86, "百变主题表盘", accent, scale=0.88)
            _t(canvas, 394, 128, f"当前：{CLOCK_STYLE_ZH[style]}", THEME["text"], scale=0.80)
            _t(canvas, 394, 168, f"日期：{date_str}", THEME["muted"], scale=0.74)
            _t(canvas, 394, 204, f"时间：{hh:02d}:{mm:02d}:{ss:02d}", (52, 211, 153), scale=0.84)
            _t(canvas, 394, 256, "支持 4 套经典表盘：", THEME["text"], scale=0.68)
            _t(canvas, 394, 286, "机械精密 / 复古翻页", THEME["muted"], scale=0.66)
            _t(canvas, 394, 314, "赛博光环 / 极简数字", THEME["muted"], scale=0.66)

        self._btn_rects = layout_bottom_bar(
            [("首页", "hub"), ("切换表盘", "next"), ("番茄钟", "mode:pomodoro"), ("冥想灯", "mode:metronome"), ("退出", "quit")],
            width=SCREEN_WIDTH, height=SCREEN_HEIGHT, bar_height=56, margin=10, gap=6,
        )

    def _render_danmaku(self, canvas) -> None:
        if canvas is not None and HAS_MAIX:
            canvas.draw_rect(10, 56, 620, 344, color=make_color((6, 8, 12)), thickness=-1)
            draw_rounded_rect(canvas, 10, 56, 620, 344, 16, fill=None, border=self.danmaku.color, border_thickness=2)
            _t(canvas, int(self.danmaku.offset_x), 174, self.danmaku.text, self.danmaku.color, scale=2.4)
            _t(canvas, 24, 366, f"手持霓虹灯牌 · 手机实时改词：{self.lan_ip}:{self.web_port}", THEME["muted"], scale=0.64)

        self._btn_rects = layout_bottom_bar(
            [("首页", "hub"), ("换应援词", "next"), ("扫码改弹幕", "mode:qrcard"), ("电子嘴替", "mode:mouthpiece"), ("退出", "quit")],
            width=SCREEN_WIDTH, height=SCREEN_HEIGHT, bar_height=56, margin=10, gap=6,
        )

    def _render_qrcard(self, canvas) -> None:
        card = self.qr_wall.current
        mat = self._get_qr_matrix(card["payload"])
        if canvas is not None and HAS_MAIX:
            # 左侧柔象牙纸白二维码托盘（防眩光且秒解，去刺眼亮绿粗边）
            box_x, box_y, box_s = 36, 72, 296
            inner = draw_qr_plate(canvas, box_x, box_y, box_s, box_s, radius=10, pad=12, border=THEME["border"])
            n = len(mat)
            quiet = 12
            cell = max(2, (inner.w - quiet * 2) // max(1, n))
            draw_size = cell * n
            ox = inner.x + (inner.w - draw_size) // 2
            oy = inner.y + (inner.h - draw_size) // 2
            black = make_color(THEME["bg"])
            for r_i, row in enumerate(mat):
                py = oy + r_i * cell
                for c_i, val in enumerate(row):
                    if val:
                        canvas.draw_rect(ox + c_i * cell, py, cell, cell, color=black, thickness=-1)

            draw_panel(canvas, 356, 72, 266, 296, radius=10, accent_bar=BUBBLE_ACCENT)
            _t(canvas, 376, 94, f"{self.qr_wall.index + 1:02d} / {len(self.qr_wall.cards):02d}", THEME["muted"], scale=0.72)
            _t(canvas, 376, 130, _clip1(card["title"], 16.0), THEME["text"], scale=0.88)
            _t(canvas, 376, 168, _clip1(card["subtitle"], 24.0), THEME["muted"], scale=0.64)
            canvas.draw_line(376, 204, 602, 204, color=make_color(THEME["border_soft"]), thickness=1)
            for idx, ln in enumerate(wrap_text(card["payload"], max_cols=28.0, max_lines=3)):
                _t(canvas, 376, 222 + idx * 22, ln, THEME["text"], scale=0.60)
            _t(canvas, 376, 326, "手机扫码直达泡泡工坊", BUBBLE_ACCENT, scale=0.68)

        self._btn_rects = layout_bottom_bar(
            [("首页", "hub"), ("切换名片码", "next"), ("痛屏吧唧", "mode:badge"), ("电子嘴替", "mode:mouthpiece"), ("退出", "quit")],
            width=SCREEN_WIDTH, height=SCREEN_HEIGHT, bar_height=56, margin=10, gap=6,
        )

    def _render_teleprompter(self, canvas) -> None:
        accent = MODE_MAP["teleprompter"].color
        if canvas is not None and HAS_MAIX:
            draw_rounded_rect(canvas, 16, 56, 608, 340, 16, fill=(8, 12, 18), border=accent, border_thickness=2)
            # 顶部读稿状态条与语音能量槽
            mode_txt = "语音跟读(停顿即停)" if self.prompter.voice_follow else "匀速自动滚动"
            state_txt = "已暂停" if self.prompter.paused else ("跟读中" if self.prompter.is_speaking or not self.prompter.voice_follow else "等待开口…")
            draw_pill(canvas, 28, 66, 196, 26, mode_txt, fill=THEME["surface_alt"], border=accent, fg=accent, scale=0.60)
            draw_pill(canvas, 232, 66, 114, 26, state_txt, fill=THEME["surface_alt"], border=THEME["ok"] if not self.prompter.paused else THEME["warn"], fg=THEME["text"], scale=0.60)
            draw_progress_bar(canvas, 360, 74, 246, 10, self.prompter.last_voice_level, fill_rgb=(52, 211, 153))

            # 中央高对比读行高亮带
            canvas.draw_rect(22, 182, 596, 46, color=make_color((22, 34, 52)), thickness=-1)
            canvas.draw_line(22, 182, 30, 205, color=make_color(accent), thickness=3)
            canvas.draw_line(30, 205, 22, 228, color=make_color(accent), thickness=3)

            base_y = 192.0 - self.prompter.scroll_px
            for i, line in enumerate(self.prompter.lines):
                ly = int(base_y + i * 44.0)
                if 102 <= ly <= 356:
                    dist = abs(ly - 192)
                    col = THEME["text"] if dist < 24 else (THEME["muted"] if dist < 80 else (72, 86, 108))
                    _t(canvas, 44, ly, line, col, scale=1.08 if dist < 24 else 0.92)

        self._btn_rects = layout_bottom_bar(
            [("首页", "hub"), ("跟读/匀速", "prompter_mode"), ("暂停/继续", "prompter_pause"), ("加速", "prompter_faster"), ("从头", "prompter_reset"), ("退出", "quit")],
            width=SCREEN_WIDTH, height=SCREEN_HEIGHT, bar_height=56, margin=10, gap=6,
        )

    def _render_translator(self, canvas) -> None:
        src, dst = self.translator.current
        accent = MODE_MAP["translator"].color
        lang_tag = "中 → 英 (EN)" if self.translator.target_lang == "en" else "中 → 日 (JA)"
        if canvas is not None and HAS_MAIX:
            draw_rounded_rect(canvas, 18, 60, 604, 152, 16, fill=THEME["surface"], border=THEME["border"], border_thickness=1)
            draw_pill(canvas, 34, 74, 138, 26, "原文 · 离线可用", fill=THEME["surface_alt"], border=THEME["muted"], fg=THEME["muted"], scale=0.60)
            for idx, ln in enumerate(wrap_text(src, max_cols=20.0, max_lines=2)):
                _t(canvas, 36, 114 + idx * 40, ln, THEME["text"], scale=1.08)

            draw_rounded_rect(canvas, 18, 224, 604, 172, 16, fill=(14, 28, 34), border=accent, border_thickness=2)
            draw_pill(canvas, 34, 238, 150, 26, lang_tag, fill=THEME["surface_alt"], border=accent, fg=accent, scale=0.62)
            for idx, ln in enumerate(wrap_text(dst, max_cols=28.0, max_lines=3)):
                _t(canvas, 36, 278 + idx * 36, ln, (153, 246, 228), scale=0.96)

        self._btn_rects = layout_bottom_bar(
            [("首页", "hub"), ("下一句", "next"), ("切英/日语", "trans_lang"), ("扫码推译文", "mode:qrcard"), ("退出", "quit")],
            width=SCREEN_WIDTH, height=SCREEN_HEIGHT, bar_height=56, margin=10, gap=6,
        )

    def _render_deskmonitor(self, canvas, now: float) -> None:
        tel = self.telemetry.sample(now)
        accent = MODE_MAP["deskmonitor"].color
        pc_live = self.desk.is_pc_fresh(now)
        if canvas is not None and HAS_MAIX:
            # 左侧松果本机状态 + 右侧 PC 推送状态
            cards = [
                ("松果 CPU 温度", f"{tel.cpu_temp_c:.1f}°C" if tel.cpu_temp_c is not None else "--°C", min(1.0, (tel.cpu_temp_c or 40.0) / 90.0), (56, 189, 248)),
                ("松果可用内存", f"{tel.mem_avail_mb} / {tel.mem_total_mb} MB", min(1.0, tel.mem_avail_mb / max(1, tel.mem_total_mb)), (52, 211, 153)),
                (
                    f"PC CPU ({self.desk.pc.host_name[:8]})" if pc_live else "PC 指标(:8789可推送)",
                    f"{self.desk.pc.cpu_pct:.0f}% · GPU {self.desk.pc.gpu_temp_c:.0f}°C" if pc_live else "等待 POST /api/pc_stats",
                    self.desk.pc.cpu_pct / 100.0 if pc_live else 0.35,
                    (167, 139, 250),
                ),
                (
                    "USB 宏与快捷状态",
                    f"{self.desk.last_action} · {'闭麦' if self.desk.mic_muted else '开麦'}",
                    1.0 if self.desk.mic_muted else 0.5,
                    (245, 158, 11),
                ),
            ]
            for idx, (k, v, ratio, col) in enumerate(cards):
                r_i, c_i = divmod(idx, 2)
                x = 18 + c_i * 308
                y = 62 + r_i * 158
                draw_rounded_rect(canvas, x, y, 296, 144, 14, fill=THEME["surface"], border=THEME["border"], border_thickness=1)
                _t(canvas, x + 16, y + 18, _clip1(k, 17.0), THEME["muted"], scale=0.68)
                _t(canvas, x + 16, y + 54, _clip1(v, 16.0), col, scale=0.90)
                draw_progress_bar(canvas, x + 16, y + 106, 264, 10, ratio, fill_rgb=col)

        self._btn_rects = layout_bottom_bar(
            [("首页", "hub"), ("一键闭麦", "mute_mic"), ("截屏", "screenshot"), ("锁屏", "lock_screen"), ("老板键", "boss_key"), ("退出", "quit")],
            width=SCREEN_WIDTH, height=SCREEN_HEIGHT, bar_height=56, margin=10, gap=6,
        )

    def _render_ticker(self, canvas) -> None:
        it = self.ticker.current
        col = self.ticker.trend_color(it.change_pct)
        sign = "+" if it.change_pct >= 0 else ""
        if canvas is not None and HAS_MAIX:
            draw_rounded_rect(canvas, 18, 60, 412, 336, 16, fill=THEME["surface"], border=col, border_thickness=2)
            _t(canvas, 36, 78, f"{it.symbol} · {it.name}", THEME["text"], scale=0.92)
            _t(canvas, 36, 116, f"{it.price:.2f}", col, scale=1.85)
            draw_pill(canvas, 274, 128, 134, 34, f"{sign}{it.change_pct:.2f}%", fill=THEME["surface_alt"], border=col, fg=col, scale=0.78)

            # 分时折线图区域 (36, 186, 376, 188)
            gx, gy, gw, gh = 36, 192, 376, 180
            canvas.draw_rect(gx, gy, gw, gh, color=make_color((12, 16, 24)), thickness=-1)
            canvas.draw_line(gx, gy + gh // 2, gx + gw, gy + gh // 2, color=make_color(THEME["border"]), thickness=1)
            hist = it.history or [it.price, it.price]
            lo, hi = min(hist), max(hist)
            span = max(0.01, hi - lo)
            pts: List[Tuple[int, int]] = []
            for idx, val in enumerate(hist):
                px = gx + int(idx * gw / max(1, len(hist) - 1))
                py = gy + gh - 14 - int(((val - lo) / span) * (gh - 28))
                pts.append((px, py))
            for a, b in zip(pts, pts[1:]):
                canvas.draw_line(a[0], a[1], b[0], b[1], color=make_color(col), thickness=3)
            if pts:
                canvas.draw_circle(pts[-1][0], pts[-1][1], 5, color=make_color(col), thickness=-1)

            # 右侧自选列表
            draw_rounded_rect(canvas, 442, 60, 180, 336, 16, fill=THEME["surface"], border=THEME["border"], border_thickness=1)
            _t(canvas, 456, 76, "自选行情", THEME["muted"], scale=0.72)
            for idx, q in enumerate(self.ticker.items[:4]):
                qy = 114 + idx * 66
                qc = self.ticker.trend_color(q.change_pct)
                active = idx == self.ticker.index
                draw_rounded_rect(canvas, 452, qy, 160, 56, 10, fill=THEME["surface_alt"] if active else (14, 19, 28), border=qc if active else THEME["border_soft"], border_thickness=1)
                _t(canvas, 462, qy + 8, q.symbol[:8], THEME["text"], scale=0.70)
                _t(canvas, 462, qy + 32, f"{q.price:.1f} ({'+' if q.change_pct >= 0 else ''}{q.change_pct:.1f}%)", qc, scale=0.58)

        self._btn_rects = layout_bottom_bar(
            [("首页", "hub"), ("切标的", "next"), ("红绿切换", "ticker_color"), ("扫码推行情", "mode:qrcard"), ("退出", "quit")],
            width=SCREEN_WIDTH, height=SCREEN_HEIGHT, bar_height=56, margin=10, gap=6,
        )

    def _render_pomodoro(self, canvas) -> None:
        cx, cy, r = 200, 228, 152
        accent = MODE_MAP["pomodoro"].color
        mm = int(self.pomo.remaining_sec) // 60
        ss = int(self.pomo.remaining_sec) % 60
        if canvas is not None and HAS_MAIX:
            _draw_bubble_shell(canvas, cx, cy, r, accent)
            # 发光进度刻度环（36 段）
            lit = int(self.pomo.progress * 36)
            for i in range(36):
                ang = math.radians(i * 10 - 90)
                col = accent if i <= lit else (42, 52, 70)
                canvas.draw_line(
                    int(cx + math.cos(ang) * (r - 22)), int(cy + math.sin(ang) * (r - 22)),
                    int(cx + math.cos(ang) * (r - 10)), int(cy + math.sin(ang) * (r - 10)),
                    color=make_color(col), thickness=3,
                )
            _t(canvas, cx - 94, cy - 36, f"{mm:02d}:{ss:02d}", THEME["text"], scale=2.05)
            _t(canvas, cx - 54, cy + 44, "专注计时中" if self.pomo.running else "点击开始", accent, scale=0.78)

            draw_rounded_rect(canvas, 376, 66, 250, 326, 16, fill=THEME["surface"], border=THEME["border"], border_thickness=1)
            _t(canvas, 394, 88, "番茄专注钟", accent, scale=0.88)
            _t(canvas, 394, 134, f"当前档位：{self.pomo.label}", THEME["text"], scale=0.76)
            _t(canvas, 394, 174, f"已完成番茄：{self.pomo.completed} 个", (52, 211, 153), scale=0.78)
            draw_progress_bar(canvas, 394, 216, 212, 12, self.pomo.progress, fill_rgb=accent)
            _t(canvas, 394, 260, "结束自动触发 B25 柔光", THEME["muted"], scale=0.66)
            _t(canvas, 394, 290, "无声不打扰周围同学/同事", THEME["muted"], scale=0.66)

        self._btn_rects = layout_bottom_bar(
            [("首页", "hub"), ("暂停" if self.pomo.running else "开始专注", "pomo_toggle"), ("换档位", "pomo_preset"), ("重置", "pomo_reset"), ("退出", "quit")],
            width=SCREEN_WIDTH, height=SCREEN_HEIGHT, bar_height=56, margin=10, gap=6,
        )

    def _render_metronome(self, canvas, info: Dict[str, Any]) -> None:
        cx, cy, r = 200, 228, 152
        accent = MODE_MAP["metronome"].color
        lvl = float(info["level"])
        if canvas is not None and HAS_MAIX:
            _draw_bubble_shell(canvas, cx, cy, r, accent)
            if info["submode"] == "breath":
                inner_r = int(34 + lvl * 98)
                canvas.draw_circle(cx, cy, inner_r, color=make_color((52, 34, 84)), thickness=-1)
                canvas.draw_circle(cx, cy, inner_r, color=make_color(accent), thickness=3)
                _t(canvas, cx - 50, cy - 22, info["phase"], THEME["text"], scale=1.08)
                _t(canvas, cx - 26, cy + 24, f"{info['remaining']:.1f}s", (196, 181, 253), scale=0.88)
            else:
                beat = int(info["beat_in_bar"])
                for i in range(4):
                    bx = cx - 84 + i * 56
                    lit = (i + 1) == beat
                    col = (244, 114, 182) if (i == 0 and lit) else (accent if lit else (46, 56, 76))
                    canvas.draw_circle(bx, cy - 18, 20 if lit else 14, color=make_color(col), thickness=-1)
                _t(canvas, cx - 64, cy + 36, f"{self.breath.bpm} BPM", THEME["text"], scale=1.18)

            draw_rounded_rect(canvas, 376, 66, 250, 326, 16, fill=THEME["surface"], border=THEME["border"], border_thickness=1)
            _t(canvas, 394, 88, "4-7-8 呼吸 & 节拍器", accent, scale=0.84)
            _t(canvas, 394, 132, f"当前：{'物理呼吸引导' if info['submode'] == 'breath' else '音乐节拍器'}", THEME["text"], scale=0.74)
            _t(canvas, 394, 170, f"B25 补光联动：{int(lvl * 100)}%", (52, 211, 153), scale=0.72)
            draw_progress_bar(canvas, 394, 202, 212, 10, lvl, fill_rgb=accent)
            _t(canvas, 394, 242, "• 4秒深吸 → 7秒屏息 → 8秒呼", THEME["muted"], scale=0.62)
            _t(canvas, 394, 272, "• B25 真机补光灯同步起伏", THEME["muted"], scale=0.62)
            _t(canvas, 394, 302, f"• 节拍档位：{self.breath.bpm} BPM", THEME["muted"], scale=0.62)

        self._btn_rects = layout_bottom_bar(
            [("首页", "hub"), ("切呼吸/节拍", "breath_sub"), ("BPM -8", "bpm_minus"), ("BPM +8", "bpm_plus"), ("退出", "quit")],
            width=SCREEN_WIDTH, height=SCREEN_HEIGHT, bar_height=56, margin=10, gap=6,
        )

    def _render_camera_fx(self, canvas, now: float) -> None:
        rgb_small = self._capture_camera_rgb(now)
        tag = ""
        if self.mode == "cam_thermal":
            fx_rgb, info = fx_thermal(rgb_small)
            self._last_thermal_info = info
            tag = f"热成像 · 中心 {info['center_idx']}°C · 峰值 {info['hot_idx']}°C"
        elif self.mode == "cam_matrix":
            fx_rgb = fx_matrix(rgb_small, tick=now)
            tag = "MATRIX 绿磷实时字符流"
        else:
            sub = CYBER_SUBMODES[self.cyber_sub_idx]
            if sub == "edge":
                fx_rgb = fx_cyber_edge(rgb_small)
            elif sub == "pixel":
                fx_rgb = fx_pixel_gb(rgb_small)
            else:
                fx_rgb = fx_fisheye(rgb_small)
            tag = f"实时滤镜 · {CYBER_SUBMODE_ZH[sub]}"
        self._last_rgb_fx = fx_rgb

        if canvas is not None and HAS_MAIX:
            vx, vy, vw, vh = 14, 52, 612, 348
            scaled = cv2.resize(fx_rgb, (vw, vh), interpolation=cv2.INTER_LINEAR)
            mimg = _rgb_to_maix_image(scaled)
            if mimg is not None:
                canvas.draw_image(vx, vy, mimg)
            # 贴边 4px 暗底内框干净裁剪四角（修复白三角漏边，砍掉刺眼橙粗框）
            bg_c = make_color(THEME["bg"])
            canvas.draw_rect(vx, vy, vw, 4, color=bg_c, thickness=-1)
            canvas.draw_rect(vx, vy + vh - 4, vw, 4, color=bg_c, thickness=-1)
            canvas.draw_rect(vx, vy, 4, vh, color=bg_c, thickness=-1)
            canvas.draw_rect(vx + vw - 4, vy, 4, vh, color=bg_c, thickness=-1)
            canvas.draw_rect(vx + 4, vy + 4, vw - 8, vh - 8, color=make_color(THEME["border"]), thickness=1)
            draw_pill(canvas, vx + 14, vy + 12, 296, 26, tag, fill=THEME["surface"], border=None, fg=THEME["text"], dot_rgb=BUBBLE_ACCENT, scale=0.62, radius=6)
            if self.mode == "cam_thermal" and self._last_thermal_info:
                hx, hy = self._last_thermal_info["hot_xy"]
                sx = max(vx + 22, min(vx + vw - 36, vx + int(hx * vw / 320)))
                sy = max(vy + 22, min(vy + vh - 22, vy + int(hy * vh / 240)))
                canvas.draw_circle(sx, sy, 12, color=make_color(THEME["bg"]), thickness=3)
                canvas.draw_circle(sx, sy, 11, color=make_color((248, 224, 120)), thickness=1)
                canvas.draw_line(sx - 16, sy, sx + 16, sy, color=make_color((248, 224, 120)), thickness=1)
                canvas.draw_line(sx, sy - 16, sx, sy + 16, color=make_color((248, 224, 120)), thickness=1)
                # 右侧 8px 宽纵向伪彩温标尺
                bar_x, bar_y, bar_h = vx + vw - 22, vy + 52, vh - 104
                canvas.draw_rect(bar_x - 2, bar_y - 2, 12, bar_h + 4, color=make_color(THEME["bg"]), thickness=-1)
                for seg in range(16):
                    frac = 1.0 - seg / 15.0
                    val = int(frac * 255)
                    lut_r = min(255, int(val * 1.45))
                    lut_g = int(max(0, (val - 90) * 1.5))
                    lut_b = int(max(0, (140 - val) * 1.15))
                    sy0 = bar_y + int(seg * bar_h / 16)
                    sh0 = max(2, int(bar_h / 16) + 1)
                    canvas.draw_rect(bar_x, sy0, 8, sh0, color=make_color((lut_r, lut_g, lut_b)), thickness=-1)
                # 中心精密十字准星
                cx, cy = vx + vw // 2, vy + vh // 2
                canvas.draw_line(cx - 12, cy, cx + 12, cy, color=make_color(THEME["text"]), thickness=1)
                canvas.draw_line(cx, cy - 12, cx, cy + 12, color=make_color(THEME["text"]), thickness=1)

        if self.mode == "cam_cyber":
            self._btn_rects = layout_bottom_bar(
                [("首页", "hub"), ("换滤镜", "next"), ("拍照留档", "snap"), ("热成像", "mode:cam_thermal"), ("矩阵流", "mode:cam_matrix"), ("退出", "quit")],
                width=SCREEN_WIDTH, height=SCREEN_HEIGHT, bar_height=56, margin=10, gap=6,
            )
        else:
            self._btn_rects = layout_bottom_bar(
                [("首页", "hub"), ("拍照留档", "snap"), ("热成像", "mode:cam_thermal"), ("矩阵流", "mode:cam_matrix"), ("赛博/鱼眼", "mode:cam_cyber"), ("退出", "quit")],
                width=SCREEN_WIDTH, height=SCREEN_HEIGHT, bar_height=56, margin=10, gap=6,
            )

    def _render_hud_horizon(self, canvas, roll_deg: float, pitch_deg: float, acc_g: float) -> None:
        cx, cy, r = 200, 228, 152
        hud_green = (58, 196, 136)
        if canvas is not None and HAS_MAIX:
            _draw_bubble_shell(canvas, cx, cy, r, hud_green)
            # 外圈 12 方向精密短刻度线
            for i in range(12):
                ang = math.radians(i * 30 - 90)
                r0 = r - 18 if i % 3 == 0 else r - 12
                canvas.draw_line(
                    int(cx + math.cos(ang) * r0), int(cy + math.sin(ang) * r0),
                    int(cx + math.cos(ang) * (r - 6)), int(cy + math.sin(ang) * (r - 6)),
                    color=make_color(THEME["muted"] if i % 3 else hud_green),
                    thickness=2 if i % 3 == 0 else 1,
                )
            rad = math.radians(-roll_deg)
            cos_r, sin_r = math.cos(rad), math.sin(rad)
            p_off = max(-80.0, min(80.0, pitch_deg * 2.4))
            for deg_step in (-20, -10, 0, 10, 20):
                half = 108 if deg_step == 0 else (52 if abs(deg_step) == 10 else 34)
                dy = p_off - deg_step * 2.4
                x1 = int(cx - half * cos_r - dy * sin_r)
                y1 = int(cy - half * sin_r + dy * cos_r)
                x2 = int(cx + half * cos_r - dy * sin_r)
                y2 = int(cy + half * sin_r + dy * cos_r)
                canvas.draw_line(x1, y1, x2, y2, color=make_color(hud_green), thickness=2 if deg_step == 0 else 1)
            canvas.draw_line(cx - 24, cy, cx - 8, cy, color=make_color(THEME["warn"]), thickness=2)
            canvas.draw_line(cx + 8, cy, cx + 24, cy, color=make_color(THEME["warn"]), thickness=2)
            canvas.draw_circle(cx, cy, 3, color=make_color(THEME["warn"]), thickness=-1)

            draw_panel(canvas, 376, 66, 250, 326, radius=10, accent_bar=hud_green)
            _t(canvas, 396, 88, "姿态地平仪 · 6 轴", THEME["text"], scale=0.84)
            canvas.draw_line(396, 120, 606, 120, color=make_color(THEME["border_soft"]), thickness=1)
            for idx, (lbl, val, col) in enumerate((
                ("横滚 ROLL", f"{roll_deg:+6.1f}°", THEME["text"]),
                ("俯仰 PITCH", f"{pitch_deg:+6.1f}°", THEME["text"]),
                ("过载 G 值", f"{acc_g:5.2f} G", THEME["warn"]),
            )):
                ry = 140 + idx * 42
                _t(canvas, 396, ry, lbl, THEME["muted"], scale=0.72)
                _t(canvas, 514, ry, val, col, scale=0.78)
            level_ok = abs(roll_deg) < 2.5 and abs(pitch_deg) < 5.0
            canvas.draw_line(396, 272, 606, 272, color=make_color(THEME["border_soft"]), thickness=1)
            st_col = hud_green if level_ok else THEME["warn"]
            canvas.draw_rect(396, 294, 3, 14, color=make_color(st_col), thickness=-1)
            _t(canvas, 408, 292, "机身水平已锁定" if level_ok else "倾角实时追踪中", st_col, scale=0.70)
            _t(canvas, 396, 330, "LSM6DSOW 直驱零延迟", THEME["muted"], scale=0.62)

        self._btn_rects = layout_bottom_bar(
            [("首页", "hub"), ("热成像", "mode:cam_thermal"), ("体感打砖", "mode:game_breakout"), ("陨石躲避", "mode:game_dodge"), ("退出", "quit")],
            width=SCREEN_WIDTH, height=SCREEN_HEIGHT, bar_height=56, margin=10, gap=6,
        )

    def _render_music_viz(self, canvas, dt: float, now: float) -> None:
        accent = MODE_MAP["music_viz"].color
        if canvas is not None and HAS_MAIX:
            draw_rounded_rect(canvas, 16, 58, 608, 338, 16, fill=(10, 12, 20), border=accent, border_thickness=2)
            _t(canvas, 34, 74, "赛博音乐律动频谱 · USB HID 媒体遥控", accent, scale=0.78)
            draw_pill(canvas, 492, 70, 114, 28, "律动中" if self._music_playing else "已暂停", fill=THEME["surface_alt"], border=accent, fg=THEME["text"], scale=0.64)
            n = 24
            bw = 18
            gap = 6
            start_x = 34
            base_y = 374
            max_h = 244
            for i in range(n):
                if self._music_playing:
                    target = 0.16 + 0.78 * abs(math.sin(now * (3.2 + (i % 5) * 0.65) + i * 0.42) * math.cos(now * 1.4 - i * 0.25))
                else:
                    target = 0.08
                self._music_peaks[i] = max(target, self._music_peaks[i] - dt * 0.55)
                h = int(target * max_h)
                ph = int(self._music_peaks[i] * max_h)
                bx = start_x + i * (bw + gap)
                col = (int(56 + (i / n) * 185), int(189 - (i / n) * 70), 248)
                canvas.draw_rect(bx, base_y - h, bw, h, color=make_color(col), thickness=-1)
                canvas.draw_rect(bx, base_y - ph - 4, bw, 4, color=make_color((250, 232, 255)), thickness=-1)

        self._btn_rects = layout_bottom_bar(
            [("首页", "hub"), ("上一曲", "media_prev"), ("播放/暂停", "media_play"), ("下一曲", "media_next"), ("闭麦", "mute_mic"), ("退出", "quit")],
            width=SCREEN_WIDTH, height=SCREEN_HEIGHT, bar_height=56, margin=10, gap=6,
        )

    def _render_muyu(self, canvas) -> None:
        cx, cy, r = 200, 228, 152
        accent = THEME["warn"]
        if canvas is not None and HAS_MAIX:
            _draw_bubble_shell(canvas, cx, cy, r, accent)
            # 敲击时外扩的双层声波涟漪
            if self.muyu.scale_bounce > 0.04:
                rip_r1 = int(84 + (1.0 - self.muyu.scale_bounce) * 34)
                rip_r2 = rip_r1 + 16
                canvas.draw_circle(cx, cy + 12, rip_r1, color=make_color(soft_border(accent, 0.55)), thickness=1)
                if rip_r2 < r - 8:
                    canvas.draw_circle(cx, cy + 12, rip_r2, color=make_color(soft_border(accent, 0.25)), thickness=1)
            sc = 1.0 - self.muyu.scale_bounce * 0.10
            mr = int(68 * sc)
            # 沉稳木鱼剪影
            canvas.draw_circle(cx, cy + 14, mr, color=make_color((58, 42, 24)), thickness=-1)
            canvas.draw_circle(cx, cy + 14, mr, color=make_color(accent), thickness=2)
            canvas.draw_line(cx - mr + 16, cy + 14, cx + mr - 16, cy + 14, color=make_color(THEME["bg"]), thickness=6)
            canvas.draw_circle(cx + mr - 24, cy + 14, 7, color=make_color(THEME["bg"]), thickness=-1)
            stick_dy = int(self.muyu.scale_bounce * 24)
            canvas.draw_line(cx + 22, cy - 82 + stick_dy, cx + 82, cy - 112 + stick_dy, color=make_color(accent), thickness=4)
            canvas.draw_circle(cx + 16, cy - 78 + stick_dy, 10, color=make_color(THEME["text"]), thickness=-1)
            for f in self.muyu.floats:
                _t(canvas, int(cx + f.x - 42), int(cy + f.y), f.text, THEME["warn"] if f.crit else THEME["text"], scale=0.90 if f.crit else 0.76)

            draw_panel(canvas, 376, 66, 250, 326, radius=10, accent_bar=accent)
            _t(canvas, 396, 86, "电子木鱼仪表", THEME["text"], scale=0.84)
            # 精密等宽 4 位数字仪表盘（水平居中）
            draw_rounded_rect(canvas, 396, 126, 210, 74, 8, fill=THEME["inset"], border=THEME["border_soft"], border_thickness=1)
            from pinecore.ui import _measure_text as _ui_measure
            merit_txt = f"{self.muyu.merit:04d}"
            mw, mh = _ui_measure(merit_txt, 1.95)
            _t(canvas, 396 + max(8, (210 - mw) // 2), 126 + max(8, (74 - mh) // 2), merit_txt, accent, scale=1.95)
            _t(canvas, 396, 212, f"累计功德 · 连击 {self.muyu.combo}x", THEME["muted"], scale=0.70)
            canvas.draw_line(396, 246, 606, 246, color=make_color(THEME["border_soft"]), thickness=1)
            _t(canvas, 396, 264, "每 5 连击触发金光暴击", THEME["text"], scale=0.66)
            _t(canvas, 396, 294, "点屏 / 按[Fn] / 轻摇敲击", THEME["muted"], scale=0.62)
            _t(canvas, 396, 322, f"自动挂机：{'开启中' if self.muyu.auto_tap else '已关闭'}", THEME["ok"] if self.muyu.auto_tap else THEME["muted"], scale=0.62)

        self._btn_rects = layout_bottom_bar(
            [("首页", "hub"), ("敲木鱼 +1", "muyu_hit"), ("自动挂机", "muyu_auto"), ("吃啥转盘", "mode:food_wheel"), ("退出", "quit")],
            width=SCREEN_WIDTH, height=SCREEN_HEIGHT, bar_height=56, margin=10, gap=6,
        )

    def _render_food_wheel(self, canvas) -> None:
        cx, cy, r = 200, 228, 152
        accent = BUBBLE_ACCENT
        opts = self.wheel.options
        n = len(opts)
        if canvas is not None and HAS_MAIX:
            _draw_bubble_shell(canvas, cx, cy, r, accent)
            step = 360.0 / n
            for i, name in enumerate(opts):
                a_sep = math.radians(self.wheel.angle_deg + i * step - 90)
                a_mid = math.radians(self.wheel.angle_deg + (i + 0.5) * step - 90)
                is_sel = name == self.wheel.selected
                col = WHEEL_PALETTE[i % len(WHEEL_PALETTE)]
                canvas.draw_line(cx, cy, int(cx + math.cos(a_sep) * (r - 8)), int(cy + math.sin(a_sep) * (r - 8)), color=make_color(THEME["border_soft"]), thickness=1)
                lx = int(cx + math.cos(a_mid) * (r - 64))
                ly = int(cy + math.sin(a_mid) * (r - 64))
                # 选中项用 76×22px 圆角暗紫胶囊完整包裹四字，消除首尾探出圆边
                if is_sel:
                    draw_rounded_rect(canvas, lx - 38, ly - 11, 76, 22, 6, fill=soft_surface(accent, 0.30))
                canvas.draw_circle(int(cx + math.cos(a_mid) * (r - 18)), int(cy + math.sin(a_mid) * (r - 18)), 6 if is_sel else 4, color=make_color(accent if is_sel else col), thickness=-1)
                from pinecore.ui import _measure_text as _ui_measure
                w_lbl = name[:4]
                w_sc = 0.62 if is_sel else 0.58
                wlw, wlh = _ui_measure(w_lbl, w_sc)
                _t(canvas, lx - wlw // 2, ly - wlh // 2 + 1, w_lbl, THEME["text"] if is_sel else THEME["muted"], scale=w_sc)
            canvas.draw_circle(cx, cy, 18, color=make_color(THEME["surface_alt"]), thickness=-1)
            canvas.draw_circle(cx, cy, 18, color=make_color(accent), thickness=2)
            canvas.draw_line(cx - 10, cy - r - 6, cx + 10, cy - r - 6, color=make_color(THEME["warn"]), thickness=3)
            canvas.draw_line(cx - 10, cy - r - 6, cx, cy - r + 12, color=make_color(THEME["warn"]), thickness=3)
            canvas.draw_line(cx + 10, cy - r - 6, cx, cy - r + 12, color=make_color(THEME["warn"]), thickness=3)

            draw_panel(canvas, 376, 66, 250, 326, radius=10, accent_bar=accent)
            _t(canvas, 396, 86, "今天吃什么 · 摇签盘", THEME["text"], scale=0.82)
            _t(canvas, 396, 132, "天选结果", THEME["muted"], scale=0.66)
            _t(canvas, 396, 166, _clip1(self.wheel.selected, 8.0), THEME["text"], scale=1.35)
            canvas.draw_line(396, 228, 606, 228, color=make_color(THEME["border_soft"]), thickness=1)
            st_col = accent if self.wheel.spinning else THEME["ok"]
            canvas.draw_rect(396, 252, 3, 14, color=make_color(st_col), thickness=-1)
            _t(canvas, 408, 250, "高速旋转中…" if self.wheel.spinning else "已定音", st_col, scale=0.72)
            _t(canvas, 396, 290, "点屏 / 按[Fn] / 轻摇开转", THEME["muted"], scale=0.62)
            _t(canvas, 396, 318, f"工坊改菜单：{self.lan_ip}:{self.web_port}", THEME["muted"], scale=0.60)

        self._btn_rects = layout_bottom_bar(
            [("首页", "hub"), ("开转!", "wheel_spin"), ("扫码改菜单", "mode:qrcard"), ("电子木鱼", "mode:muyu"), ("退出", "quit")],
            width=SCREEN_WIDTH, height=SCREEN_HEIGHT, bar_height=56, margin=10, gap=6,
        )

    # ---- 五款离线小游戏绘制 ----

    def _draw_game_frame(self, canvas, title: str, score: int, best: int, over: bool, accent: Tuple[int, int, int], hint: str) -> Tuple[int, int]:
        ox, oy = 30, 56
        if canvas is not None and HAS_MAIX:
            draw_rounded_rect(canvas, ox, oy, 580, 338, 14, fill=(10, 14, 22), border=accent, border_thickness=2)
            _t(canvas, ox + 14, oy + 8, f"{title} · 得分 {score} · 最高 {best}", accent, scale=0.68)
            _t(canvas, ox + 360, oy + 10, _clip1(hint, 16.0), THEME["muted"], scale=0.58)
            if over:
                draw_rounded_rect(canvas, ox + 150, oy + 122, 280, 96, 14, fill=(28, 16, 22), border=THEME["danger"], border_thickness=2)
                _t(canvas, ox + 206, oy + 140, "GAME OVER", THEME["danger"], scale=1.12)
                _t(canvas, ox + 196, oy + 184, "点屏幕或重来再战!", THEME["text"], scale=0.70)
        return ox, oy

    def _render_flappy(self, canvas) -> None:
        g = self.g_flappy
        ox, oy = self._draw_game_frame(canvas, "像素飞鸟", g.score, g.best_score, False, MODE_MAP["game_flappy"].color, "点屏/[Fn]拍翅")
        if canvas is not None and HAS_MAIX:
            for p in g.pipes:
                px = int(ox + p.x)
                top_h = max(0, int(p.gap_y - p.gap_h * 0.5))
                bot_y = int(oy + p.gap_y + p.gap_h * 0.5)
                bot_h = max(0, oy + 334 - bot_y)
                if ox < px < ox + 536:
                    if top_h > 32:
                        canvas.draw_rect(px, oy + 32, 44, top_h - 32, color=make_color((34, 197, 94)), thickness=-1)
                    if bot_h > 0:
                        canvas.draw_rect(px, bot_y, 44, bot_h, color=make_color((34, 197, 94)), thickness=-1)
            bx, by = int(ox + g.bird_x), int(oy + g.bird_y)
            canvas.draw_circle(bx, by, 13, color=make_color((250, 204, 21)), thickness=-1)
            canvas.draw_circle(bx + 5, by - 4, 3, color=make_color((15, 20, 30)), thickness=-1)
            if g.game_over:
                self._draw_game_frame(canvas, "像素飞鸟", g.score, g.best_score, True, MODE_MAP["game_flappy"].color, "点屏重开")
        self._btn_rects = layout_bottom_bar(
            [("首页", "hub"), ("拍翅膀!", "flappy_flap"), ("重开", "game_reset"), ("贪吃蛇", "mode:game_snake"), ("退出", "quit")],
            width=SCREEN_WIDTH, height=SCREEN_HEIGHT, bar_height=56, margin=10, gap=6,
        )

    def _render_snake(self, canvas) -> None:
        g = self.g_snake
        ox, oy = self._draw_game_frame(canvas, "体感贪吃蛇", g.score, g.best_score, False, MODE_MAP["game_snake"].color, "滑屏或倾斜机身")
        if canvas is not None and HAS_MAIX:
            cw, ch = 22, 20
            gx, gy = ox + 26, oy + 38
            fx, fy = g.food
            canvas.draw_circle(gx + fx * cw + cw // 2, gy + fy * ch + ch // 2, 8, color=make_color((244, 63, 94)), thickness=-1)
            for idx, (sx, sy) in enumerate(g.body):
                col = (74, 222, 128) if idx == 0 else (34, 197, 94)
                canvas.draw_rect(gx + sx * cw + 2, gy + sy * ch + 2, cw - 4, ch - 4, color=make_color(col), thickness=-1)
            if g.game_over:
                self._draw_game_frame(canvas, "体感贪吃蛇", g.score, g.best_score, True, MODE_MAP["game_snake"].color, "点重开")
        self._btn_rects = layout_bottom_bar(
            [("首页", "hub"), ("←", "dir:left"), ("↑", "dir:up"), ("↓", "dir:down"), ("→", "dir:right"), ("重开", "game_reset"), ("退出", "quit")],
            width=SCREEN_WIDTH, height=SCREEN_HEIGHT, bar_height=56, margin=8, gap=5,
        )

    def _render_breakout(self, canvas) -> None:
        g = self.g_breakout
        ox, oy = self._draw_game_frame(canvas, "体感打砖块", g.score, g.best_score, False, MODE_MAP["game_breakout"].color, "点屏或倾斜接球")
        if canvas is not None and HAS_MAIX:
            row_cols = ((244, 63, 94), (251, 146, 60), (234, 179, 8), (56, 189, 248))
            for b in g.bricks:
                if b.alive:
                    canvas.draw_rect(int(ox + b.x), int(oy + b.y + 18), int(b.w), int(b.h), color=make_color(row_cols[b.row % 4]), thickness=-1)
            canvas.draw_rect(int(ox + g.paddle_x), int(oy + g.paddle_y), int(g.paddle_w), 12, color=make_color((232, 121, 249)), thickness=-1)
            canvas.draw_circle(int(ox + g.ball_x), int(oy + g.ball_y), 7, color=make_color((255, 255, 255)), thickness=-1)
            if g.game_over or g.won:
                self._draw_game_frame(canvas, "通关!" if g.won else "体感打砖块", g.score, g.best_score, True, MODE_MAP["game_breakout"].color, "点重开")
        self._btn_rects = layout_bottom_bar(
            [("首页", "hub"), ("重开", "game_reset"), ("陨石躲避", "mode:game_dodge"), ("迷你2048", "mode:game_2048"), ("退出", "quit")],
            width=SCREEN_WIDTH, height=SCREEN_HEIGHT, bar_height=56, margin=10, gap=6,
        )

    def _render_dodge(self, canvas) -> None:
        g = self.g_dodge
        ox, oy = self._draw_game_frame(canvas, "陨石极速闪避", g.score, g.best_score, False, MODE_MAP["game_dodge"].color, "倾斜机身左右躲避")
        if canvas is not None and HAS_MAIX:
            for m in g.meteors:
                if m.y > 26:
                    canvas.draw_circle(int(ox + m.x), int(oy + m.y), int(m.r), color=make_color((249, 115, 22)), thickness=-1)
                    canvas.draw_circle(int(ox + m.x - 3), int(oy + m.y - 3), max(2, int(m.r * 0.4)), color=make_color((254, 215, 170)), thickness=-1)
            sx, sy = int(ox + g.ship_x), int(oy + g.ship_y)
            canvas.draw_line(sx, sy - 16, sx - 14, sy + 12, color=make_color((56, 189, 248)), thickness=3)
            canvas.draw_line(sx, sy - 16, sx + 14, sy + 12, color=make_color((56, 189, 248)), thickness=3)
            canvas.draw_line(sx - 14, sy + 12, sx + 14, sy + 12, color=make_color((56, 189, 248)), thickness=3)
            if g.game_over:
                self._draw_game_frame(canvas, "陨石极速闪避", g.score, g.best_score, True, MODE_MAP["game_dodge"].color, "点重开")
        self._btn_rects = layout_bottom_bar(
            [("首页", "hub"), ("左移", "dir:left"), ("右移", "dir:right"), ("重开", "game_reset"), ("迷你2048", "mode:game_2048"), ("退出", "quit")],
            width=SCREEN_WIDTH, height=SCREEN_HEIGHT, bar_height=56, margin=10, gap=6,
        )

    def _render_2048(self, canvas) -> None:
        g = self.g_2048
        ox, oy = self._draw_game_frame(canvas, "迷你 2048", g.score, g.best_score, False, MODE_MAP["game_2048"].color, "滑屏或方向键合并")
        if canvas is not None and HAS_MAIX:
            cell = 66
            gap = 8
            bx = ox + (580 - (cell * 4 + gap * 3)) // 2
            by = oy + 40
            pal = {
                0: (24, 30, 44),
                2: (56, 70, 96),
                4: (72, 92, 128),
                8: (245, 158, 11),
                16: (249, 115, 22),
                32: (239, 68, 68),
                64: (236, 72, 153),
                128: (168, 85, 247),
                256: (56, 189, 248),
                512: (34, 197, 94),
            }
            for r_i in range(4):
                for c_i in range(4):
                    v = g.grid[r_i][c_i]
                    x = bx + c_i * (cell + gap)
                    y = by + r_i * (cell + gap)
                    col = pal.get(v, (234, 179, 8))
                    draw_rounded_rect(canvas, x, y, cell, cell, 10, fill=col, border=THEME["border_soft"], border_thickness=1)
                    if v:
                        s = str(v)
                        _t(canvas, x + (18 if len(s) <= 2 else 8), y + 20, s, THEME["text"], scale=1.0 if len(s) <= 2 else 0.78)
            if g.game_over:
                self._draw_game_frame(canvas, "迷你 2048", g.score, g.best_score, True, MODE_MAP["game_2048"].color, "点重开")
        self._btn_rects = layout_bottom_bar(
            [("首页", "hub"), ("←", "dir:left"), ("↑", "dir:up"), ("↓", "dir:down"), ("→", "dir:right"), ("重开", "game_reset"), ("退出", "quit")],
            width=SCREEN_WIDTH, height=SCREEN_HEIGHT, bar_height=56, margin=8, gap=5,
        )

    # ------------------------------------------------------------------
    # 主运行循环（含安全 BusyLock、Web 工坊、IMU 与快照）
    # ------------------------------------------------------------------

    def run(self, *, smoke_sec: float = 0.0, snapshot_path: Optional[str] = None) -> Dict[str, Any]:
        busy = BusyLock() if (HAS_MAIX and not self.dry_run) else None
        if busy is not None:
            busy.acquire()

        disp = None
        ts_dev = None
        canvas = None
        frames = 0
        start_ts = time.monotonic()
        last_ts = start_ts
        saved_snapshot = False

        try:
            if HAS_MAIX and not self.dry_run:
                from maix import app, display, image as maix_image, touchscreen

                load_board_font()
                disp = display.Display()
                ts_dev = touchscreen.TouchScreen()
                canvas = maix_image.Image(SCREEN_WIDTH, SCREEN_HEIGHT, maix_image.Format.FMT_RGB888)
                self.imu.open()
                self.light.open()
                self.side_key.open()

            if self.enable_web:
                self._web = PineBubbleServer(
                    on_status=self.get_status_dict,
                    on_command=self.handle_web_command,
                    port=self.web_port,
                )
                self.web_port = self._web.start()
                self.qr_wall.cards[0]["payload"] = f"http://{self.lan_ip}:{self.web_port}/"

            while self._running:
                now = time.monotonic()
                dt = max(0.001, min(0.15, now - last_ts))
                last_ts = now

                if HAS_MAIX and not self.dry_run:
                    from maix import app

                    if app.need_exit():
                        break

                spec = MODE_MAP.get(self.mode)
                self._ensure_camera(bool(spec and spec.needs_camera))

                # 读取 IMU（姿态 + 摇一摇）
                roll_deg, pitch_deg, acc_g = 0.0, 0.0, 1.0
                if HAS_MAIX and not self.dry_run:
                    try:
                        sample = self.imu.read()
                        roll_deg, pitch_deg = sample.roll_deg, sample.pitch_deg
                        acc_g = math.sqrt(sum(v * v for v in sample.acc))
                        if self.shake.update(sample.acc, sample.gyro, now):
                            self.on_shake(now=now)
                    except Exception:
                        pass
                else:
                    # 无硬件/演示态轻柔微摆便于展示 HUD 生命力
                    roll_deg = math.sin(now * 1.1) * 8.0
                    pitch_deg = math.cos(now * 0.9) * 4.5

                # 读取侧键 Fn
                if HAS_MAIX and not self.dry_run:
                    if self.side_key.is_fn_press(self.side_key.poll()):
                        self.on_fn_press(now=now)

                # 读取电容触屏
                if ts_dev is not None:
                    tx, ty, pressed = ts_dev.read()
                    ev = self.gesture.update(tx, ty, bool(pressed), now=now)
                    if ev is not None:
                        self.handle_touch_event(ev, now=now)
                    elif pressed and self.mode == "game_breakout":
                        self.g_breakout.move_paddle_to(tx - 30.0)

                with self._lock:
                    self.render(canvas, dt=dt, now=now, roll_deg=roll_deg, pitch_deg=pitch_deg, acc_g=acc_g)

                if disp is not None and canvas is not None:
                    disp.show(canvas)

                self.fps_meter.tick(now)
                frames += 1

                if snapshot_path and not saved_snapshot and (now - start_ts) >= max(0.8, smoke_sec * 0.55):
                    if canvas is not None and HAS_MAIX:
                        canvas.save(snapshot_path)
                    saved_snapshot = True

                if smoke_sec > 0.0 and (now - start_ts) >= smoke_sec:
                    break
                if not HAS_MAIX or self.dry_run:
                    time.sleep(0.03)
        finally:
            self._persist_state(force=True)
            if self._web is not None:
                self._web.stop()
            self._ensure_camera(False)
            self.light.off()
            self.side_key.close()
            if busy is not None:
                busy.release()

        elapsed = max(0.001, time.monotonic() - start_ts)
        return {
            "mode": self.mode,
            "frames": frames,
            "fps": round(frames / elapsed, 2),
            "web_port": self.web_port,
            "snapshot": snapshot_path if saved_snapshot else None,
        }


def parse_args(argv: Optional[List[str]] = None) -> argparse.Namespace:
    p = argparse.ArgumentParser(description="PineBubble · 24 合一潮玩 AI 泡泡伴侣")
    p.add_argument("--mode", default="hub", help="启动模式（hub 或任意 24 种玩法 ID）")
    p.add_argument("--port", type=int, default=8789, help="伴侣工坊端口（默认 8789）")
    p.add_argument("--no-web", action="store_true", help="关闭 :8789 网页工坊")
    p.add_argument("--smoke", type=float, default=0.0, help="烟雾测试秒数（0 表示常驻）")
    p.add_argument("--snapshot", default="", help="保存一帧 640x480 截图路径")
    p.add_argument("--dry-run", action="store_true", help="离线/PC 模拟模式")
    return p.parse_args(argv)


def main(argv: Optional[List[str]] = None) -> int:
    args = parse_args(argv)
    app = PineBubbleApp(
        initial_mode=args.mode,
        enable_web=not args.no_web,
        web_port=args.port,
        dry_run=args.dry_run,
    )
    res = app.run(smoke_sec=args.smoke, snapshot_path=args.snapshot or None)
    print(f"[PineBubble] exit ok: mode={res['mode']} frames={res['frames']} fps={res['fps']} port={res['web_port']}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
