"""PineHome 主程序（640×480 米家空间视觉遥控器 + 扫码绑定 + `:8787` 伴侣页）。

设计原则：
1. 严格零板端 Pillow，全部圆角卡片、胶囊、进度条、二维码均采用 MaixPy 原生几何 API + `SourceHanSansCN-Regular.otf`；
2. 零硬编码密码/Token，支持手机米家 App 扫码登录（`pinecore.mijia_bridge`）与零门槛「演示全屋」；
3. 统一高危安全护栏（门锁/断路器/燃气/安防强拦截，插座/离家全关需显式二次确认）；
4. 侧键 `[Fn]` 触发实景指物识别，机身甩机（`LSM6DSOW`）触发用户绑定的安全快捷场景并短闪 `B25`。
"""

from __future__ import annotations

import argparse
import sys
import threading
import time
from enum import Enum
from pathlib import Path
from typing import Any, Dict, List, Optional, Tuple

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

from pinecore.config import load_config  # noqa: E402
from pinecore.hardware import (  # noqa: E402
    BusyLock,
    FillLight,
    HAS_MAIX,
    ImuTracker,
    ShakeDetector,
    SideKeyWatcher,
)
from pinecore.map_client import MapClient  # noqa: E402
from pinecore.mijia_bridge import (  # noqa: E402
    MijiaActionResult,
    MijiaBridge,
    MijiaDevice,
    MijiaScene,
)
from pinecore.qr_matrix import encode_qr_matrix  # noqa: E402
from pinecore.telemetry import BoardTelemetry  # noqa: E402
from pinecore.ui import (  # noqa: E402
    APP_ACCENTS,
    ConfirmCountdown,
    FpsMeter,
    Rect,
    SCREEN_HEIGHT,
    SCREEN_WIDTH,
    THEME,
    ToastBanner,
    TouchFeedback,
    TouchGestureTracker,
    draw_button,
    draw_confirm_banner,
    draw_pill,
    draw_panel,
    draw_progress_bar,
    draw_qr_plate,
    draw_rounded_rect,
    draw_toast,
    draw_top_bar,
    draw_viewfinder_corners,
    hit_test,
    layout_bottom_bar,
    load_board_font,
    make_color,
    soft_border,
    soft_surface,
    wrap_text,
)

if __package__:
    from .home_server import PineHomeServer, detect_lan_ip
    from .vision_matcher import DeviceMatchResult, VisionDeviceMatcher
else:  # pragma: no cover - MaixApp 独立脚本启动路径
    from home_server import PineHomeServer, detect_lan_ip  # type: ignore
    from vision_matcher import DeviceMatchResult, VisionDeviceMatcher  # type: ignore


HOME_ACCENT = APP_ACCENTS["pinehome"]
VIEW_H = 286
DEMO_QR_TEXT = "https://home.mi.com/demo/pinespark-s2-bind"


class HomeMode(str, Enum):
    POINT = "point"
    ROOMS = "rooms"
    SCENES = "scenes"
    PAIR = "pair"

    @property
    def label(self) -> str:
        return {
            HomeMode.POINT: "指物控",
            HomeMode.ROOMS: "设备台",
            HomeMode.SCENES: "一键场",
            HomeMode.PAIR: "扫码绑",
        }[self]


def _safe_text(canvas, x: int, y: int, text: str, rgb: Tuple[int, int, int], *, scale: float = 0.78) -> None:
    if canvas is None or not HAS_MAIX:
        return
    clean = str(text or "")
    if clean:
        canvas.draw_string(int(x), int(y), clean, color=make_color(rgb), scale=scale)


def _first_line(text: str, max_cols: float) -> str:
    lines = wrap_text(text, max_cols=max_cols, max_lines=1)
    return lines[0] if lines else ""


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
        return cv2.imdecode(np.frombuffer(jpg, dtype=np.uint8), cv2.IMREAD_COLOR)
    except Exception:
        return None


def _draw_qr_matrix(canvas, x: int, y: int, side: int, matrix: Optional[List[List[bool]]]) -> None:
    """用水平游程矩形在柔象牙纸白托盘上高速绘制高清带静区二维码（纯原生 MaixPy，零 Pillow）。"""
    if canvas is None or not HAS_MAIX:
        return
    inner = draw_qr_plate(canvas, x, y, side, side, radius=10, pad=10, border=THEME["border"])
    if not matrix:
        _safe_text(canvas, x + 78, y + side // 2 - 10, "二维码准备中", THEME["muted"], scale=0.72)
        return
    n = len(matrix)
    # 至少预留约 4 个模块静区（280px 柔纸卡下 V7/V8 稳定秒解且防眩光）
    min_quiet = 12
    mod_px = max(2, min(8, (inner.w - 2 * min_quiet) // n))
    qr_px = mod_px * n
    ox = inner.x + (inner.w - qr_px) // 2
    oy = inner.y + (inner.h - qr_px) // 2
    black = make_color(THEME["bg"])
    for r, row in enumerate(matrix):
        y0 = oy + r * mod_px
        c = 0
        while c < n:
            if row[c]:
                st = c
                while c < n and row[c]:
                    c += 1
                canvas.draw_rect(ox + st * mod_px, y0, (c - st) * mod_px, mod_px, color=black, thickness=-1)
            else:
                c += 1


def build_bottom_buttons(mode: HomeMode) -> List[Rect]:
    primary_label = "识别" if mode == HomeMode.POINT else "刷新"
    primary_action = "primary_act"
    return layout_bottom_bar(
        [
            ("指物", "mode_point"),
            ("设备", "mode_rooms"),
            ("场景", "mode_scenes"),
            ("扫码", "mode_pair"),
            (primary_label, primary_action),
            ("退出", "quit"),
        ],
        width=SCREEN_WIDTH,
        height=SCREEN_HEIGHT,
        bar_height=56,
        margin=10,
        gap=6,
    )


def _risk_color(level: str) -> Tuple[int, int, int]:
    if level == "blocked":
        return THEME["danger"]
    if level == "confirm":
        return THEME["warn"]
    return HOME_ACCENT


def _risk_label(level: str, power_on: bool = False) -> str:
    if level == "blocked":
        return "高危锁"
    if level == "confirm":
        return "需确认"
    return "已开启" if power_on else "已关闭"


def _device_metric_text(dev: MijiaDevice) -> Tuple[str, float]:
    if dev.category == "light" and dev.brightness is not None:
        return (f"亮度 {dev.brightness}%", max(0.0, min(1.0, dev.brightness / 100.0)))
    if dev.category == "ac" and dev.temperature is not None:
        ratio = (dev.temperature - 16.0) / 14.0
        return (f"温度 {dev.temperature:g}°C", max(0.0, min(1.0, ratio)))
    if dev.category == "fan" and dev.fan_level is not None:
        return (f"风速 {dev.fan_level}/4 档", max(0.0, min(1.0, dev.fan_level / 4.0)))
    if dev.category == "curtain":
        return ("窗帘已拉开" if dev.curtain_open else "窗帘已闭合", 1.0 if dev.curtain_open else 0.08)
    return ("在线待命" if dev.online else "离线", 1.0 if dev.power_on else 0.0)


def _point_aux_labels(dev: MijiaDevice) -> Tuple[str, str]:
    if dev.category == "light":
        return ("暗-", "亮+")
    if dev.category == "ac":
        return ("-1°", "+1°")
    if dev.category == "fan":
        return ("弱风", "强风")
    if dev.category == "curtain":
        return ("闭合", "拉开")
    return ("", "")


class PineHomeApp:
    """PineHome 状态机与 640×480 原生触控渲染主控制器。"""

    def __init__(
        self,
        *,
        initial_mode: HomeMode = HomeMode.POINT,
        dry_run: bool = False,
        demo_qr: bool = False,
        enable_web: bool = True,
        web_port: int = 8787,
    ) -> None:
        self.cfg = load_config()
        self.mode = initial_mode
        self.dry_run = bool(dry_run)
        self.demo_qr = bool(demo_qr)
        self.enable_web = bool(enable_web)
        self.web_port = int(web_port)

        self.bridge = MijiaBridge.from_config(self.cfg, auto_load_session=not self.dry_run)
        self.map_client = MapClient(self.cfg, timeout_sec=14.0) if (self.cfg.has_map_key and not self.dry_run) else None
        self.matcher = VisionDeviceMatcher(self.map_client)

        self.feedback = TouchFeedback(0.18)
        self.toast = ToastBanner(2.6)
        self.fps_meter = FpsMeter()
        self.telemetry = BoardTelemetry(interval_sec=2.0)
        self.gesture = TouchGestureTracker(swipe_px=64.0, long_press_sec=0.65, debounce_sec=0.14)
        self.confirm_cd = ConfirmCountdown(10.0)
        self.light = FillLight()
        self.side_key = SideKeyWatcher()
        self.shake = ShakeDetector(acc_delta_threshold_g=1.25, gyro_threshold_rad=6.5, min_peaks=2, cooldown_sec=1.8)
        self.imu: Optional[ImuTracker] = None

        self.server: Optional[PineHomeServer] = None
        self.web_url: str = f"http://{detect_lan_ip()}:{self.web_port}"

        self.selected_room: str = "全部"
        self.room_page: int = 0
        self.qr_view: str = "mijia"   # "mijia" | "web"
        self._qr_matrix_cache: Dict[str, List[List[bool]]] = {}
        self.last_match: Optional[DeviceMatchResult] = None
        self.pending_confirm: Optional[Dict[str, str]] = None   # {"kind": "device"|"scene", "id": ..., "name": ..., "action": ..., "reason": ...}
        self._status: str = "就绪 · 对准家电按 [Fn] 指物识别"
        self._running = True
        self._match_lock = threading.Lock()
        self._touch_regions: List[Rect] = []
        self._poll_stop = threading.Event()

        # 初始化默认指向首个安全设备
        first_dev = next((d for d in self.bridge.devices if d.risk_level == "safe"), None)
        if first_dev is None and self.bridge.devices:
            first_dev = self.bridge.devices[0]
        if first_dev is not None:
            self.last_match = DeviceMatchResult(
                matched_did=first_dev.did,
                device_name=first_dev.name,
                room_name=first_dev.room_name,
                category=first_dev.category,
                confidence=0.86,
                reason=f"已定位：{first_dev.room_name}{first_dev.name}",
                suggested_action="toggle",
                source="offline",
                risk_level=first_dev.risk_level,
            )

    def _get_qr_matrix(self, text: str, ecc: str = "M") -> Optional[List[List[bool]]]:
        if not text:
            return None
        key = f"{ecc}:{text}"
        if key not in self._qr_matrix_cache:
            try:
                self._qr_matrix_cache[key] = encode_qr_matrix(text, ecc=ecc)
            except ValueError:
                try:
                    self._qr_matrix_cache[key] = encode_qr_matrix(text, ecc="L")
                except ValueError:
                    return None
        return self._qr_matrix_cache[key]

    def _pulse_light_async(self, duty: float = 65.0, duration: float = 0.08) -> None:
        if self.dry_run:
            return

        def _w() -> None:
            try:
                self.light.pulse(duty=duty, duration_sec=duration)
            except Exception:
                pass

        threading.Thread(target=_w, daemon=True, name="pinehome-b25").start()

    def _apply_result(self, res: MijiaActionResult, *, kind: str, target_id: str, action: str = "toggle", name: str = "") -> None:
        if res.ok:
            self.pending_confirm = None
            self.confirm_cd.clear()
            self._status = res.message
            self.toast.show(res.message, "ok")
            self._pulse_light_async(60.0, 0.07)
            return
        if res.needs_confirm or res.blocked:
            payload = {
                "kind": kind,
                "id": target_id,
                "name": name or target_id,
                "action": action,
                "reason": res.message,
                "risk": res.risk_level,
            }
            self.pending_confirm = payload
            self.confirm_cd.arm(payload)
            self._status = f"安全拦截：{res.message}"
            self.toast.show(res.message, "warn" if not res.blocked else "danger")
            return
        self._status = res.message
        self.toast.show(res.message, "danger")

    def ensure_mijia_qr(self, *, force: bool = False) -> None:
        """生成米家真实扫码登录二维码（`--demo-qr` 下使用离线安全占位 URL）。"""
        if self.demo_qr or self.dry_run:
            return
        if not force and self.bridge.last_ticket and self.bridge.last_ticket.status == "pending" and self.bridge.last_ticket.remaining_sec() > 20:
            return

        def _worker() -> None:
            try:
                tk = self.bridge.start_qr_login()
                self._status = "请打开手机米家 App 扫描左侧二维码"
                self._poll_stop.set()
                self._poll_stop = threading.Event()
                stop_evt = self._poll_stop
                while not stop_evt.is_set() and self._running and tk.status == "pending":
                    st = self.bridge.poll_qr_login(tk, timeout_sec=10.0)
                    if st == "success":
                        try:
                            self.bridge.sync_home(fetch_specs=False)
                        except Exception:
                            pass
                        self._status = tk.message
                        self.toast.show("米家绑定成功！", "ok")
                        self._pulse_light_async(85.0, 0.14)
                        return
                    if st in ("expired", "error"):
                        self._status = tk.message
                        self.toast.show(tk.message, "warn")
                        return
                    time.sleep(0.4)
            except Exception as exc:
                self._status = f"拉取米家二维码失败：{exc}"
                self.toast.show("二维码拉取失败，可切伴侣页重试", "warn")

        threading.Thread(target=_worker, daemon=True, name="pinehome-qr").start()

    def trigger_point_match(self, frame_bgr: Optional[np.ndarray]) -> None:
        if not self._match_lock.acquire(blocking=False):
            return

        def _worker() -> None:
            try:
                res = self.matcher.match_frame(
                    frame_bgr,
                    self.bridge.devices,
                    prefer_cloud=(self.map_client is not None and not self.dry_run),
                )
                if res is not None:
                    self.last_match = res
                    src_tag = "云端识物" if res.source == "vlm" else "离线指物"
                    self._status = f"{src_tag}：{res.room_name}{res.device_name}"
                    self.toast.show(f"已锁定 {res.device_name}", "ok")
            finally:
                self._match_lock.release()

        threading.Thread(target=_worker, daemon=True, name="pinehome-match").start()

    def _filtered_devices(self) -> List[MijiaDevice]:
        if self.selected_room == "全部":
            return list(self.bridge.devices)
        if self.selected_room == "安防":
            return [d for d in self.bridge.devices if d.risk_level != "safe"]
        return [d for d in self.bridge.devices if d.room_name == self.selected_room]

    def _adjust_device(self, dev: MijiaDevice, delta: int) -> None:
        if dev.category == "light":
            res = self.bridge.control_device(dev.did, "delta_brightness", 15 * delta, source="touch")
        elif dev.category == "ac":
            res = self.bridge.control_device(dev.did, "delta_temp", float(delta), source="touch")
        elif dev.category == "fan":
            lvl = max(1, min(4, (dev.fan_level or 2) + delta))
            res = self.bridge.control_device(dev.did, "set_fan_level", lvl, source="touch")
        elif dev.category == "curtain":
            res = self.bridge.control_device(dev.did, "curtain_open" if delta > 0 else "curtain_close", source="touch")
        else:
            return
        self._apply_result(res, kind="device", target_id=dev.did, action="adjust", name=dev.name)

    def _handle_swipe(self, kind: str) -> None:
        if self.mode == HomeMode.ROOMS and len(self._filtered_devices()) > 4:
            if kind == "swipe_left":
                self.handle_action("page_next")
            else:
                self.handle_action("page_prev")
            return
        order = (HomeMode.POINT, HomeMode.ROOMS, HomeMode.SCENES, HomeMode.PAIR)
        idx = order.index(self.mode)
        nxt = order[(idx + (1 if kind == "swipe_left" else -1)) % len(order)]
        self.mode = nxt
        self.pending_confirm = None
        self.confirm_cd.clear()
        if nxt == HomeMode.PAIR and self.qr_view == "mijia":
            self.ensure_mijia_qr(force=False)

    def handle_action(self, action: str, frame_bgr: Optional[np.ndarray] = None) -> None:
        self.feedback.trigger(action)
        if action == "quit":
            self._running = False
            return
        if action == "mode_point":
            self.mode = HomeMode.POINT
            self.pending_confirm = None
            return
        if action == "mode_rooms":
            self.mode = HomeMode.ROOMS
            self.pending_confirm = None
            return
        if action == "mode_scenes":
            self.mode = HomeMode.SCENES
            self.pending_confirm = None
            return
        if action == "mode_pair":
            self.mode = HomeMode.PAIR
            self.pending_confirm = None
            if self.qr_view == "mijia":
                self.ensure_mijia_qr(force=False)
            return
        if action == "primary_act":
            if self.mode == HomeMode.POINT:
                self.trigger_point_match(frame_bgr)
            elif self.mode == HomeMode.PAIR:
                self.ensure_mijia_qr(force=True)
                self.toast.show("已刷新登录码", "info")
            else:
                def _sync_w() -> None:
                    try:
                        devs, scs = self.bridge.sync_home(fetch_specs=False)
                        self._status = f"已同步 {len(devs)} 设备 / {len(scs)} 场景"
                        self.toast.show(self._status, "ok")
                    except Exception as exc:
                        self.toast.show(f"同步失败: {exc}", "warn")
                threading.Thread(target=_sync_w, daemon=True, name="pinehome-sync").start()
            return
        if action == "confirm_exec" and self.pending_confirm:
            pc = self.pending_confirm
            if pc["kind"] == "device":
                res = self.bridge.control_device(pc["id"], pc["action"], confirmed=True, source="touch_confirm")
                self._apply_result(res, kind="device", target_id=pc["id"], action=pc["action"], name=pc["name"])
            else:
                res = self.bridge.run_scene(pc["id"], confirmed=True, source="touch_confirm")
                self._apply_result(res, kind="scene", target_id=pc["id"], name=pc["name"])
            return
        if action == "confirm_cancel":
            self.pending_confirm = None
            self.confirm_cd.clear()
            self.toast.show("已取消高危操作", "info")
            return
        if action == "qr_toggle":
            self.qr_view = "web" if self.qr_view == "mijia" else "mijia"
            if self.qr_view == "mijia":
                self.ensure_mijia_qr(force=False)
            return
        if action == "qr_refresh":
            self.qr_view = "mijia"
            self.ensure_mijia_qr(force=True)
            return
        if action == "page_prev":
            self.room_page = max(0, self.room_page - 1)
            return
        if action == "page_next":
            max_p = max(0, (len(self._filtered_devices()) - 1) // 4)
            self.room_page = min(max_p, self.room_page + 1)
            return
        if action.startswith("room:"):
            self.selected_room = action[5:]
            self.room_page = 0
            return
        if action.startswith("pt_act:"):
            sub = action[7:]
            if not self.last_match:
                return
            dev = self.bridge.get_device(self.last_match.matched_did)
            if not dev:
                return
            if sub == "toggle":
                res = self.bridge.control_device(dev.did, "toggle", source="touch")
                self._apply_result(res, kind="device", target_id=dev.did, action="toggle", name=dev.name)
            elif sub == "minus":
                if dev.category == "light":
                    res = self.bridge.control_device(dev.did, "delta_brightness", -15, source="touch")
                elif dev.category == "ac":
                    res = self.bridge.control_device(dev.did, "delta_temp", -1.0, source="touch")
                elif dev.category == "fan":
                    lvl = max(1, (dev.fan_level or 2) - 1)
                    res = self.bridge.control_device(dev.did, "set_fan_level", lvl, source="touch")
                elif dev.category == "curtain":
                    res = self.bridge.control_device(dev.did, "curtain_close", source="touch")
                else:
                    return
                self._apply_result(res, kind="device", target_id=dev.did, action="adjust", name=dev.name)
            elif sub == "plus":
                if dev.category == "light":
                    res = self.bridge.control_device(dev.did, "delta_brightness", 15, source="touch")
                elif dev.category == "ac":
                    res = self.bridge.control_device(dev.did, "delta_temp", 1.0, source="touch")
                elif dev.category == "fan":
                    lvl = min(4, (dev.fan_level or 2) + 1)
                    res = self.bridge.control_device(dev.did, "set_fan_level", lvl, source="touch")
                elif dev.category == "curtain":
                    res = self.bridge.control_device(dev.did, "curtain_open", source="touch")
                else:
                    return
                self._apply_result(res, kind="device", target_id=dev.did, action="adjust", name=dev.name)
            return
        if action.startswith("dev_minus:"):
            did = action[10:]
            dev = self.bridge.get_device(did)
            if dev:
                self._adjust_device(dev, -1)
            return
        if action.startswith("dev_plus:"):
            did = action[9:]
            dev = self.bridge.get_device(did)
            if dev:
                self._adjust_device(dev, 1)
            return
        if action.startswith("dev_toggle:"):
            did = action[11:]
            dev = self.bridge.get_device(did)
            if dev:
                res = self.bridge.control_device(did, "toggle", source="touch")
                self._apply_result(res, kind="device", target_id=did, action="toggle", name=dev.name)
            return
        if action.startswith("sc_run:"):
            sid = action[7:]
            sc = self.bridge.get_scene(sid)
            if sc:
                res = self.bridge.run_scene(sid, source="touch")
                self._apply_result(res, kind="scene", target_id=sid, name=sc.name)
            return
        if action.startswith("sc_bind:"):
            sid = action[8:]
            res = self.bridge.set_shake_scene(sid)
            self.toast.show(res.message, "ok" if res.ok else "warn")
            self._status = res.message
            return

    def _draw_point_view(self, canvas, cam_img) -> List[Rect]:
        regions: List[Rect] = []
        if cam_img is not None and HAS_MAIX:
            try:
                view_img = cam_img.resize(SCREEN_WIDTH, VIEW_H)
                canvas.draw_image(0, 44, view_img)
            except Exception:
                canvas.draw_rect(0, 44, SCREEN_WIDTH, VIEW_H, color=make_color((14, 19, 28)), thickness=-1)
        else:
            canvas.draw_rect(0, 44, SCREEN_WIDTH, VIEW_H, color=make_color((14, 19, 28)), thickness=-1)

        # 居中指物 L 型光学瞄准框
        aim_w, aim_h = 166, 128
        ax = (SCREEN_WIDTH - aim_w) // 2
        ay = 44 + (VIEW_H - aim_h) // 2
        dev = self.bridge.get_device(self.last_match.matched_did) if self.last_match else None
        aim_col = _risk_color(dev.risk_level) if dev else HOME_ACCENT
        draw_viewfinder_corners(canvas, ax, ay, aim_w, aim_h, color=aim_col, length=22, thickness=3)
        canvas.draw_circle(SCREEN_WIDTH // 2, ay + aim_h // 2, 4, color=make_color(aim_col), thickness=2)

        # 右上角甩机提示胶囊（无亮外框柔底微标）
        shake_sc = self.bridge.get_scene(self.bridge.shake_scene_id)
        if shake_sc:
            draw_pill(
                canvas,
                SCREEN_WIDTH - 148,
                54,
                136,
                22,
                f"甩机 · {shake_sc.name}",
                fill=THEME["surface"],
                border=None,
                fg=THEME["text"],
                dot_rgb=HOME_ACCENT,
                scale=0.62,
                radius=6,
            )

        # 左上角提示胶囊
        draw_pill(
            canvas,
            12,
            54,
            166,
            22,
            "对准家电按 [Fn] 识别",
            fill=THEME["surface"],
            border=None,
            fg=THEME["muted"],
            scale=0.62,
            radius=6,
        )

        # 底部设备浮卡（严格留 8px 呼吸间隙，surface 暗板 + 顶部微光棱，去亮绿全框）
        card = Rect(10, 332, SCREEN_WIDTH - 20, 78)
        draw_panel(canvas, card.x, card.y, card.w, card.h, radius=10, accent_bar=aim_col, elevated=True, border=THEME["border"])
        if dev is not None:
            metric_txt, _ratio = _device_metric_text(dev)
            _safe_text(canvas, card.x + 18, card.y + 12, dev.name, THEME["text"], scale=0.86)
            draw_pill(
                canvas,
                card.x + 182,
                card.y + 11,
                72,
                22,
                _risk_label(dev.risk_level, dev.power_on),
                fill=soft_surface(aim_col, 0.14) if (dev.risk_level != "safe" or dev.power_on) else THEME["surface"],
                border=None,
                fg=aim_col if dev.risk_level != "safe" or dev.power_on else THEME["muted"],
                dot_rgb=aim_col if dev.power_on or dev.risk_level != "safe" else THEME["border"],
                scale=0.60,
                radius=6,
            )
            reason = self.last_match.reason if self.last_match else metric_txt
            detail_line = (
                f"{dev.room_name} · {metric_txt}"
                if reason.startswith("已定位：")
                else f"{dev.room_name} · {metric_txt} · {reason}"
            )
            _safe_text(
                canvas,
                card.x + 18,
                card.y + 44,
                _first_line(detail_line, 38.0),
                THEME["muted"],
                scale=0.65,
            )

            minus_lbl, plus_lbl = _point_aux_labels(dev)
            if minus_lbl and plus_lbl:
                r_m = Rect(card.x2 - 234, card.y + 17, 66, 44, minus_lbl, "pt_act:minus")
                r_p = Rect(card.x2 - 162, card.y + 17, 66, 44, plus_lbl, "pt_act:plus")
                draw_button(canvas, r_m, accent=HOME_ACCENT, variant="secondary", pressed=self.feedback.is_pressed(r_m.action), scale=0.72)
                draw_button(canvas, r_p, accent=HOME_ACCENT, variant="secondary", pressed=self.feedback.is_pressed(r_p.action), scale=0.72)
                regions.extend([r_m, r_p])

            tog_lbl = "关闭" if dev.power_on else "开启"
            r_t = Rect(card.x2 - 90, card.y + 17, 78, 44, tog_lbl, "pt_act:toggle")
            tog_var = "danger_outline" if dev.risk_level == "blocked" else ("secondary" if dev.power_on else "active")
            draw_button(canvas, r_t, accent=aim_col, variant=tog_var, pressed=self.feedback.is_pressed(r_t.action), scale=0.78)
            regions.append(r_t)
        else:
            _safe_text(canvas, card.x + 20, card.y + 28, "暂无设备，请点击「刷新」同步米家列表", THEME["muted"], scale=0.76)

        if self.pending_confirm:
            regions.extend(self._draw_confirm_strip(canvas, y=288))
        return regions

    def _draw_confirm_strip(self, canvas, *, y: int) -> List[Rect]:
        pc = self.pending_confirm
        if not pc:
            return []
        return draw_confirm_banner(
            canvas,
            y,
            pc["name"],
            pc["reason"],
            self.confirm_cd.remaining(),
            self.confirm_cd.duration_sec,
            risk=pc.get("risk", "confirm"),
            feedback=self.feedback,
        )

    def _draw_rooms_view(self, canvas) -> List[Rect]:
        regions: List[Rect] = []
        canvas.draw_rect(0, 44, SCREEN_WIDTH, 376, color=make_color(THEME["bg"]), thickness=-1)
        room_list = ["全部"] + self.bridge.rooms()[:3] + ["安防"]
        rx = 12
        for rm in room_list:
            rw = 74 if len(rm) <= 2 else 88
            rect = Rect(rx, 54, rw, 28, rm, f"room:{rm}")
            active = (rm == self.selected_room)
            pill_col = THEME["warn"] if rm == "安防" else HOME_ACCENT
            # 取消「安防」Tab 未选中时的突兀黄字，统一中性字阶，仅选中时柔和点亮
            draw_pill(
                canvas,
                rect.x,
                rect.y,
                rect.w,
                rect.h,
                rm,
                fill=soft_surface(pill_col, 0.18) if active else THEME["surface"],
                border=pill_col if active else None,
                fg=THEME["text"] if active else THEME["muted"],
                dot_rgb=pill_col if active else None,
                scale=0.68,
                radius=6,
            )
            regions.append(rect)
            rx += rw + 8

        devs = self._filtered_devices()
        total_pages = max(1, (len(devs) + 3) // 4)
        self.room_page = max(0, min(total_pages - 1, self.room_page))
        page_devs = devs[self.room_page * 4 : (self.room_page + 1) * 4]

        for idx, dev in enumerate(page_devs):
            col_i = idx % 2
            row_i = idx // 2
            cx = 12 + col_i * 314
            cy = 94 + row_i * 136
            card = Rect(cx, cy, 302, 124, dev.name, f"dev_toggle:{dev.did}")
            acc = _risk_color(dev.risk_level)
            is_lit = bool(dev.power_on or dev.risk_level != "safe")
            # 反转明暗隐喻：已开设备微亮 elevated + 左侧 3px 品牌竖标；已关沉入暗底 surface
            draw_panel(
                canvas,
                card.x,
                card.y,
                card.w,
                card.h,
                radius=10,
                accent_bar=acc if is_lit else None,
                elevated=bool(dev.power_on),
                border=soft_border(acc, 0.28) if dev.risk_level != "safe" else THEME["border_soft"],
            )
            _safe_text(canvas, card.x + 18, card.y + 13, _first_line(dev.name, 14.0), THEME["text"] if is_lit else THEME["muted"], scale=0.80)
            draw_pill(
                canvas,
                card.x2 - 80,
                card.y + 12,
                68,
                22,
                _risk_label(dev.risk_level, dev.power_on),
                fill=soft_surface(acc, 0.14) if is_lit else THEME["surface_alt"],
                border=None,
                fg=acc if is_lit else THEME["muted"],
                dot_rgb=acc if is_lit else THEME["border"],
                scale=0.58,
                radius=6,
            )
            metric_txt, ratio = _device_metric_text(dev)
            _safe_text(canvas, card.x + 18, card.y + 48, f"{dev.room_name} · {metric_txt}", THEME["muted"], scale=0.66)
            can_adjust = dev.risk_level == "safe" and dev.category in ("light", "ac", "fan", "curtain")
            bar_col = acc if dev.power_on else THEME["border"]
            if can_adjust:
                draw_progress_bar(canvas, card.x + 18, card.y + 74, 174, 6, ratio, fill_rgb=bar_col)
                rm_btn = Rect(card.x + 18, card.y + 88, 44, 26, "-", f"dev_minus:{dev.did}")
                rp_btn = Rect(card.x + 68, card.y + 88, 44, 26, "+", f"dev_plus:{dev.did}")
                draw_button(canvas, rm_btn, accent=HOME_ACCENT, variant="ghost", pressed=self.feedback.is_pressed(rm_btn.action), scale=0.72)
                draw_button(canvas, rp_btn, accent=HOME_ACCENT, variant="ghost", pressed=self.feedback.is_pressed(rp_btn.action), scale=0.72)
                regions.extend([rm_btn, rp_btn])
            else:
                draw_progress_bar(canvas, card.x + 18, card.y + 84, 174, 6, ratio, fill_rgb=bar_col)
            btn_lbl = "开锁确认" if dev.risk_level == "blocked" else ("关闭" if dev.power_on else "开启")
            btn_r = Rect(card.x2 - 92, card.y + 72, 78, 36, btn_lbl, f"dev_toggle:{dev.did}")
            # 已开用弱暗键「关闭」；已关用低调青绿描边「开启」；高危用克制砖红描边
            btn_var = "danger_outline" if dev.risk_level == "blocked" else ("secondary" if dev.power_on else "active")
            draw_button(canvas, btn_r, accent=acc, variant=btn_var, pressed=self.feedback.is_pressed(btn_r.action), scale=0.68)
            regions.append(btn_r)

        if self.pending_confirm:
            regions.extend(self._draw_confirm_strip(canvas, y=368))
        else:
            _safe_text(canvas, 16, 382, f"第 {self.room_page + 1}/{total_pages} 页 · 共 {len(devs)} 台设备 · 敏感/高危设备自动强确认", THEME["muted"], scale=0.64)
            if total_pages > 1:
                rp = Rect(SCREEN_WIDTH - 148, 374, 62, 34, "上页", "page_prev")
                rn = Rect(SCREEN_WIDTH - 78, 374, 66, 34, "下页", "page_next")
                draw_button(canvas, rp, accent=HOME_ACCENT, variant="ghost", scale=0.66)
                draw_button(canvas, rn, accent=HOME_ACCENT, variant="ghost", scale=0.66)
                regions.extend([rp, rn])
        return regions

    def _draw_scenes_view(self, canvas) -> List[Rect]:
        regions: List[Rect] = []
        canvas.draw_rect(0, 44, SCREEN_WIDTH, 376, color=make_color(THEME["bg"]), thickness=-1)
        _safe_text(canvas, 14, 54, "轻触「执行」运行场景 · 甩动松果机身触发已绑定的安全场景", THEME["muted"], scale=0.68)
        scenes = self.bridge.scenes[:4]
        for idx, sc in enumerate(scenes):
            col_i = idx % 2
            row_i = idx // 2
            cx = 12 + col_i * 314
            cy = 84 + row_i * 140
            is_bound = (self.bridge.shake_scene_id == sc.scene_id)
            acc = _risk_color(sc.risk_level)
            # 仅已绑甩机那张加左侧 3px 青绿竖标；取消全框霓虹绿/黄与 4 颗实心绿按钮内战
            draw_panel(
                canvas,
                cx,
                cy,
                302,
                128,
                radius=10,
                accent_bar=HOME_ACCENT if is_bound else (THEME["warn"] if sc.risk_level == "confirm" else None),
                elevated=is_bound,
                border=soft_border(HOME_ACCENT, 0.30) if is_bound else THEME["border_soft"],
            )
            _safe_text(canvas, cx + 18, cy + 16, sc.name, THEME["text"], scale=0.88)
            badge_txt = "甩机触发" if is_bound else ("需确认" if sc.risk_level == "confirm" else ("高危锁" if sc.risk_level == "blocked" else "安全直控"))
            badge_col = HOME_ACCENT if is_bound else (acc if sc.risk_level != "safe" else THEME["muted"])
            draw_pill(
                canvas,
                cx + 202,
                cy + 14,
                86,
                22,
                badge_txt,
                fill=soft_surface(badge_col, 0.14) if (is_bound or sc.risk_level != "safe") else THEME["surface_alt"],
                border=None,
                fg=badge_col,
                dot_rgb=badge_col if (is_bound or sc.risk_level != "safe") else None,
                scale=0.58,
                radius=6,
            )
            sub_txt = sc.risk_reason if sc.risk_reason else "点击立即执行联动动作"
            _safe_text(canvas, cx + 18, cy + 52, _first_line(sub_txt, 30.0), THEME["muted"], scale=0.64)

            r_run = Rect(cx + 18, cy + 80, 126, 36, "立即执行", f"sc_run:{sc.scene_id}")
            run_var = "danger_outline" if sc.risk_level == "blocked" else ("active" if is_bound else "secondary")
            draw_button(canvas, r_run, accent=acc, variant=run_var, pressed=self.feedback.is_pressed(r_run.action), scale=0.68)
            regions.append(r_run)
            if sc.risk_level == "safe":
                r_bind = Rect(cx + 154, cy + 80, 130, 36, "已绑甩机" if is_bound else "设为甩机", f"sc_bind:{sc.scene_id}")
                draw_button(canvas, r_bind, accent=HOME_ACCENT, variant="active" if is_bound else "ghost", pressed=self.feedback.is_pressed(r_bind.action), scale=0.66)
                regions.append(r_bind)

        if self.pending_confirm:
            regions.extend(self._draw_confirm_strip(canvas, y=368))
        else:
            _safe_text(canvas, 16, 382, _first_line(self._status, 48.0), THEME["muted"], scale=0.66)
        return regions

    def _draw_pair_view(self, canvas) -> List[Rect]:
        regions: List[Rect] = []
        canvas.draw_rect(0, 44, SCREEN_WIDTH, 376, color=make_color(THEME["bg"]), thickness=-1)

        tk = self.bridge.last_ticket
        if self.qr_view == "web":
            qr_text = self.web_url
            qr_label = f"浏览器扫码：{self.web_url}"
            qr_ecc = "M"
        elif self.demo_qr or self.dry_run:
            qr_text = DEMO_QR_TEXT
            qr_label = "演示码 · 实机自动拉小米活码"
            qr_ecc = "M"
        elif tk is not None and tk.login_url:
            qr_text = tk.login_url
            qr_label = f"米家 App 扫码（余 {tk.remaining_sec()}s）"
            qr_ecc = "L" if len(qr_text.encode("utf-8")) > 100 else "M"
        else:
            qr_text = self.web_url
            qr_label = f"伴侣页：{self.web_url}"
            qr_ecc = "M"

        # 左侧二维码卡片（暗板 + 柔象牙纸白托盘，去外圈荧光绿框）
        draw_panel(canvas, 12, 54, 296, 354, radius=10, elevated=False)
        mat = self._get_qr_matrix(qr_text, ecc=qr_ecc)
        _draw_qr_matrix(canvas, 20, 62, 280, mat)
        short_lbl = _first_line(qr_label, 28.0)
        pill_w = min(268, max(168, len(short_lbl) * 11 + 24))
        draw_pill(
            canvas,
            20 + (280 - pill_w) // 2,
            358,
            pill_w,
            28,
            short_lbl,
            fill=THEME["surface_alt"],
            border=None,
            fg=THEME["text"],
            dot_rgb=HOME_ACCENT,
            scale=0.58,
            radius=6,
        )

        # 右侧步骤与状态卡片
        rx, ry, rw, rh = 320, 54, 308, 354
        draw_panel(canvas, rx, ry, rw, rh, radius=10, accent_bar=HOME_ACCENT, elevated=False)
        _safe_text(canvas, rx + 18, ry + 18, "接入米家 · 零密码绑定", THEME["text"], scale=0.84)
        mode_txt = "真实米家已连接" if self.bridge.is_live else ("演示模式（可随时扫码）" if not tk else "等待手机米家 App 确认")
        _safe_text(canvas, rx + 18, ry + 52, mode_txt, THEME["ok"] if self.bridge.is_live else HOME_ACCENT, scale=0.72)

        steps = (
            ("01", "打开手机「米家 App」"),
            ("02", "点右上角「+」→ 扫一扫"),
            ("03", "对准左侧二维码确认登录"),
            ("04", "自动同步房间 / 设备 / 场景"),
        )
        for i, (num, line) in enumerate(steps):
            _safe_text(canvas, rx + 18, ry + 90 + i * 28, num, HOME_ACCENT, scale=0.66)
            _safe_text(canvas, rx + 44, ry + 90 + i * 28, line, THEME["muted"], scale=0.66)

        rem = tk.remaining_sec() if tk else 300
        tot = tk.timeout_sec if tk else 300
        _safe_text(canvas, rx + 18, ry + 208, f"二维码有效：{rem}s / {tot}s", THEME["muted"], scale=0.64)
        draw_progress_bar(canvas, rx + 18, ry + 232, rw - 36, 6, (rem / tot) if tot else 0.0, fill_rgb=HOME_ACCENT)

        _safe_text(canvas, rx + 18, ry + 254, _first_line(f"伴侣台：{self.web_url}", 38.0), THEME["text"], scale=0.62)
        _safe_text(canvas, rx + 18, ry + 278, "登录凭证仅本机加密保存", THEME["muted"], scale=0.60)

        r_tog = Rect(rx + 18, ry + 302, 132, 38, "看伴侣码" if self.qr_view == "mijia" else "看米家码", "qr_toggle")
        r_ref = Rect(rx + 158, ry + 302, 132, 38, "刷新登录码", "qr_refresh")
        draw_button(canvas, r_tog, accent=HOME_ACCENT, variant="secondary", pressed=self.feedback.is_pressed(r_tog.action), scale=0.68)
        draw_button(canvas, r_ref, accent=HOME_ACCENT, variant="primary", pressed=self.feedback.is_pressed(r_ref.action), scale=0.68)
        regions.extend([r_tog, r_ref])
        return regions

    def render(self, canvas, cam_img, buttons: List[Rect], *, fps: float = 0.0) -> None:
        if canvas is None or not HAS_MAIX:
            return
        mode_pill_txt = "真实米家" if self.bridge.is_live else "演示全屋"
        mode_pill_col = THEME["ok"] if self.bridge.is_live else HOME_ACCENT
        draw_top_bar(
            canvas,
            "PineHome",
            accent=HOME_ACCENT,
            pills=[
                {
                    "text": mode_pill_txt,
                    "fill": THEME["surface_alt"],
                    "border": mode_pill_col,
                    "fg": mode_pill_col,
                    "dot_rgb": mode_pill_col,
                    "scale": 0.64,
                },
                {
                    "text": f"{len(self.bridge.devices)}台",
                    "fill": THEME["bg"],
                    "border": THEME["border"],
                    "fg": THEME["muted"],
                    "scale": 0.62,
                },
            ],
            fn_hint="[Fn]指物",
            telemetry=self.telemetry.temp_badge(),
            fps=fps,
        )

        if self.mode == HomeMode.POINT:
            regions = self._draw_point_view(canvas, cam_img)
        elif self.mode == HomeMode.ROOMS:
            regions = self._draw_rooms_view(canvas)
        elif self.mode == HomeMode.SCENES:
            regions = self._draw_scenes_view(canvas)
        else:
            regions = self._draw_pair_view(canvas)
        self._touch_regions = regions

        # 底栏背景与 6 键触控条
        canvas.draw_rect(0, 418, SCREEN_WIDTH, SCREEN_HEIGHT - 418, color=make_color(THEME["surface"]), thickness=-1)
        canvas.draw_line(0, 418, SCREEN_WIDTH, 418, color=make_color(THEME["border_soft"]), thickness=1)
        active_map = {
            HomeMode.POINT: "mode_point",
            HomeMode.ROOMS: "mode_rooms",
            HomeMode.SCENES: "mode_scenes",
            HomeMode.PAIR: "mode_pair",
        }
        cur_act = active_map[self.mode]
        for rect in buttons:
            if rect.action == "quit":
                var = "exit"
            elif rect.action == cur_act:
                var = "active"
            elif rect.action == "primary_act":
                # 仅指物页的「识别」为底栏主 CTA；低频「刷新 / 伴侣码」降级 secondary
                var = "primary" if self.mode == HomeMode.POINT else "secondary"
            else:
                var = "secondary"
            draw_button(canvas, rect, accent=HOME_ACCENT, variant=var, pressed=self.feedback.is_pressed(rect.action), scale=0.72)

        draw_toast(canvas, self.toast, y=376 if self.mode == HomeMode.PAIR else 54)

    def run_dry(self, smoke_sec: float = 0.2) -> int:
        """PC 无硬件冒烟测试：走完指物/设备/安全拦截/场景/二维码编解码闭环。"""
        start = time.monotonic()
        self.handle_action("pt_act:toggle")
        self.handle_action("dev_toggle:demo_front_lock")
        assert self.pending_confirm is not None, "门锁高危拦截未触发"
        self.handle_action("confirm_cancel")
        self.handle_action("sc_run:demo_scene_movie")
        _ = self._get_qr_matrix(DEMO_QR_TEXT, ecc="M")
        while (time.monotonic() - start) < max(0.0, float(smoke_sec)):
            time.sleep(0.02)
        return 0

    def run_board(self, *, smoke_sec: float = 0.0, screenshot_path: str = "") -> int:
        from maix import app, camera, display, image, touchscreen  # type: ignore

        load_board_font(path=self.cfg.font_path)
        if self.enable_web:
            self.server = PineHomeServer(self.bridge, port=self.web_port)
            self.web_url = self.server.start()
        if self.mode == HomeMode.PAIR and not self.demo_qr:
            self.ensure_mijia_qr(force=False)

        with BusyLock(self.cfg.busy_lock_path):
            cam = camera.Camera(640, 480, fps=30)
            disp = display.Display()
            ts = touchscreen.TouchScreen()
            self.light.open()
            self.side_key.open()
            try:
                self.imu = ImuTracker(kp=2.0, ki=0.01)
                self.imu.open()
            except Exception:
                self.imu = None

            t0 = time.monotonic()
            saved = False
            last_touch_ts = 0.0
            last_fps = 0.0
            try:
                while self._running and not app.need_exit():
                    now = time.monotonic()
                    cam_img = cam.read()
                    frame_bgr = _maix_image_to_bgr(cam_img) if self.mode == HomeMode.POINT else None

                    # 侧键 [Fn] 触发指物识别
                    if self.side_key.is_fn_press(self.side_key.poll()):
                        self.trigger_point_match(frame_bgr)

                    # 甩机检测触发已绑定的安全场景
                    if self.imu is not None:
                        try:
                            s = self.imu.read()
                            if self.shake.update(s.acc, s.gyro, now) and self.bridge.shake_scene_id:
                                res = self.bridge.run_scene(self.bridge.shake_scene_id, source="shake")
                                self._apply_result(res, kind="scene", target_id=self.bridge.shake_scene_id)
                        except Exception:
                            pass

                    if self.confirm_cd.check_expired(now):
                        self.pending_confirm = None
                        self.toast.show("确认超时，已自动取消", "info")

                    buttons = build_bottom_buttons(self.mode)
                    px, py, pressed = ts.read()
                    ev = self.gesture.update(px, py, bool(pressed), now=now)
                    if ev is not None:
                        if ev.kind in ("swipe_left", "swipe_right"):
                            self._handle_swipe(ev.kind)
                        elif ev.kind == "tap":
                            hit = hit_test(self._touch_regions + buttons, ev.x, ev.y)
                            if hit is not None and hit.action:
                                self.handle_action(hit.action, frame_bgr=frame_bgr)

                    canvas = image.Image(SCREEN_WIDTH, SCREEN_HEIGHT, image.Format.FMT_RGB888)
                    fps = self.fps_meter.tick(now)
                    last_fps = fps
                    self.render(canvas, cam_img, buttons, fps=fps)
                    disp.show(canvas)

                    if screenshot_path and not saved and (now - t0) >= min(1.2, max(0.3, smoke_sec * 0.55 if smoke_sec > 0 else 0.9)):
                        # 若在真实 PAIR 模式则等待二维码异步拉取完成最多 1.5s
                        if self.mode == HomeMode.PAIR and not self.demo_qr and self.bridge.last_ticket is None:
                            if (now - t0) < 2.2:
                                continue
                        Path(screenshot_path).parent.mkdir(parents=True, exist_ok=True)
                        canvas.save(screenshot_path)
                        saved = True

                    if smoke_sec > 0 and (now - t0) >= smoke_sec:
                        break
            finally:
                self._poll_stop.set()
                self.light.off()
                self.side_key.close()
                if self.server is not None:
                    self.server.stop()
                try:
                    cam.close()
                except Exception:
                    pass
                print(
                    f"PINEHOME_DONE mode={self.mode.value} fps={last_fps:.1f} "
                    f"qr_live={self.bridge.last_ticket is not None} devices={len(self.bridge.devices)}"
                )
        return 0


def parse_args(argv: Optional[List[str]] = None) -> argparse.Namespace:
    parser = argparse.ArgumentParser(description="PineHome · 松果米家空间视觉遥控器")
    parser.add_argument("--mode", choices=("point", "rooms", "scenes", "pair"), default="point")
    parser.add_argument("--dry-run", action="store_true", help="PC 无硬件冒烟测试")
    parser.add_argument("--smoke-sec", type=float, default=0.0, help="运行指定秒数后自动退出")
    parser.add_argument("--screenshot", default="", help="保存首张稳态 HUD PNG 路径")
    parser.add_argument("--demo-qr", action="store_true", help="PAIR 模式使用安全演示二维码（不拉活票据）")
    parser.add_argument("--no-web", action="store_true", help="不启动 :8787 伴侣控制台")
    parser.add_argument("--port", type=int, default=8787, help="伴侣控制台监听端口")
    return parser.parse_args(argv)


def main(argv: Optional[List[str]] = None) -> int:
    args = parse_args(argv)
    app_inst = PineHomeApp(
        initial_mode=HomeMode(args.mode),
        dry_run=args.dry_run,
        demo_qr=args.demo_qr,
        enable_web=(not args.no_web and not args.dry_run),
        web_port=args.port,
    )
    if args.dry_run or not HAS_MAIX:
        return app_inst.run_dry(smoke_sec=args.smoke_sec or 0.05)
    return app_inst.run_board(smoke_sec=args.smoke_sec, screenshot_path=args.screenshot)


if __name__ == "__main__":
    sys.exit(main())
