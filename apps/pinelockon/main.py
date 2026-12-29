"""PineLockOn 主程序（640×480 任意物体一指锁定万能哨兵 + MixFormerV2 + `:8788` 监控台）。

硬件与设计要点：
- 真机实跑 `nn.MixFormerV2('/root/models/mixformer_v2.mud')`（`53.0 ms / ~18 FPS`，无需类别训练）；
- 轻触屏幕任意位置即可一指锁定新目标；按侧键 `[Fn]` 一键锁定画面居中目标；
- 四维异常检测（围栏越界 / 防移动位移 / 溢锅膨胀 / 连续丢锁）触发 `B25` 爆闪 + 米家安全灯光警示 + `:8788` 留证；
- 严格零板端 Pillow，全部原生 MaixPy 矢量绘制 + `SourceHanSansCN-Regular.otf`。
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

_APP_DIR = Path(__file__).resolve().parent
_CANDIDATE_ROOT = _APP_DIR.parent.parent
if str(_CANDIDATE_ROOT) not in sys.path and (_CANDIDATE_ROOT / "pinecore").is_dir():
    sys.path.insert(0, str(_CANDIDATE_ROOT))
if str(_APP_DIR) not in sys.path:
    sys.path.insert(0, str(_APP_DIR))

from pinecore.config import MODEL_PATHS, load_config  # noqa: E402
from pinecore.hardware import BusyLock, FillLight, HAS_MAIX, SideKeyWatcher  # noqa: E402
from pinecore.mijia_bridge import MijiaBridge  # noqa: E402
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
    from .lockon_server import PineLockOnServer, detect_lan_ip
    from .sentinel_engine import ALERT_ZH, BBox, LockOnSentinel, PRESET_PROFILES, SentinelStatus
else:  # pragma: no cover - MaixApp 独立脚本启动路径
    from lockon_server import PineLockOnServer, detect_lan_ip  # type: ignore
    from sentinel_engine import ALERT_ZH, BBox, LockOnSentinel, PRESET_PROFILES, SentinelStatus  # type: ignore


LOCK_ACCENT = APP_ACCENTS["pinelockon"]
PRESET_ORDER = ("boil_watch", "desk_guard", "pet_fence", "print_watch")
VIEW_Y = 44
VIEW_H = 312
FOOT_RECT = Rect(10, 362, 620, 50)


def _safe_text(canvas, x: int, y: int, text: str, rgb: Tuple[int, int, int], *, scale: float = 0.72) -> None:
    if canvas is None or not HAS_MAIX:
        return
    clean = str(text or "")
    if clean:
        canvas.draw_string(int(x), int(y), clean, color=make_color(rgb), scale=scale)


def _first_line(text: str, max_cols: float) -> str:
    lines = wrap_text(text, max_cols=max_cols, max_lines=1)
    return lines[0] if lines else ""


def build_bottom_buttons(mijia_link: bool) -> List[Rect]:
    return layout_bottom_bar(
        [
            ("锁中央", "arm_center"),
            ("换预设", "next_preset"),
            ("米家开" if mijia_link else "米家关", "toggle_mijia"),
            ("复位", "ack"),
            ("撤防", "disarm"),
            ("退出", "quit"),
        ],
        width=SCREEN_WIDTH,
        height=SCREEN_HEIGHT,
        bar_height=56,
        margin=10,
        gap=6,
    )


class PineLockOnApp:
    """PineLockOn 追踪主循环与 `:8788` 哨兵控制台胶水控制器。"""

    def __init__(
        self,
        *,
        preset: str = "boil_watch",
        demo_alert: bool = False,
        enable_web: bool = True,
        web_port: int = 8788,
        dry_run: bool = False,
    ) -> None:
        self.cfg = load_config()
        self.demo_alert = bool(demo_alert)
        self.enable_web = bool(enable_web)
        self.web_port = int(web_port)
        self.dry_run = bool(dry_run)

        self.sentinel = LockOnSentinel(preset=preset, frame_w=640, frame_h=480, confirm_frames=2, cooldown_sec=4.0)
        self.mijia = MijiaBridge.from_config(self.cfg, auto_load_session=not self.dry_run)
        self.mijia_link: bool = True
        self.feedback = TouchFeedback(0.18)
        self.toast = ToastBanner(2.5)
        self.fps_meter = FpsMeter()
        self.telemetry = BoardTelemetry(interval_sec=2.0)
        self.gesture = TouchGestureTracker(swipe_px=64.0, long_press_sec=0.65, debounce_sec=0.14)
        self.light = FillLight()
        self.side_key = SideKeyWatcher()

        self._tracker = None
        self._pending_arm_bbox: Optional[BBox] = None
        self._latest_jpg: Optional[bytes] = None
        self._jpg_lock = threading.Lock()
        self._server: Optional[PineLockOnServer] = None
        self.web_url: str = f"http://{detect_lan_ip()}:{self.web_port}"
        self._last_status: SentinelStatus = self.sentinel.update(None, 0.0, now=0.0)
        self._msg: str = "轻触画面任意物体或按 [Fn] 一指锁定"
        self._running = True

        if self.demo_alert:
            self.sentinel.arm((245, 165, 150, 140), now=0.0)

    def _load_tracker(self) -> None:
        if not HAS_MAIX or self.dry_run:
            return
        from maix import nn  # type: ignore

        try:
            self._tracker = nn.MixFormerV2(model=MODEL_PATHS["mixformer_v2"])
        except Exception:
            self._tracker = None

    def _release_tracker(self) -> None:
        self._tracker = None
        gc.collect()

    def _strobe_light_async(self) -> None:
        if self.dry_run:
            return

        def _w() -> None:
            try:
                for _ in range(2):
                    self.light.pulse(duty=90.0, duration_sec=0.09)
                    time.sleep(0.06)
            except Exception:
                pass

        threading.Thread(target=_w, daemon=True, name="pinelockon-b25").start()

    def arm_at(self, frame_x: int, frame_y: int, box_w: int = 112, box_h: int = 112, *, cam_img=None) -> None:
        bx = max(0, min(640 - box_w, int(frame_x) - box_w // 2))
        by = max(0, min(480 - box_h, int(frame_y) - box_h // 2))
        bbox: BBox = (bx, by, box_w, box_h)
        self.sentinel.arm(bbox, now=time.monotonic())
        if cam_img is not None and self._tracker is not None:
            try:
                self._tracker.init(cam_img, bx, by, box_w, box_h)
            except Exception:
                self._pending_arm_bbox = bbox
        else:
            self._pending_arm_bbox = bbox
        self._msg = f"已锁定目标 ({bx},{by}) · 「{PRESET_PROFILES[self.sentinel.preset]['label']}」布防中"
        self.toast.show("目标已锁定", "ok")

    def _handle_web_action(self, act: str, data: Dict[str, Any]) -> Dict[str, Any]:
        if act == "preset":
            p = str(data.get("preset") or "")
            if p not in PRESET_PROFILES:
                return {"ok": False, "message": "未知预设"}
            self.sentinel.set_preset(p)
            self._msg = f"已切换预设：{PRESET_PROFILES[p]['label']}"
            return {"ok": True, "message": self._msg}
        if act == "arm":
            self._pending_arm_bbox = (264, 184, 112, 112)
            self.sentinel.arm(self._pending_arm_bbox, now=time.monotonic())
            return {"ok": True, "message": "已下发锁定居中指令"}
        if act == "disarm":
            self.sentinel.disarm()
            self._msg = "已撤防"
            return {"ok": True, "message": "已撤防"}
        if act == "ack":
            self.sentinel.acknowledge()
            self._msg = "已静音复位"
            return {"ok": True, "message": "告警已复位"}
        if act == "mijia_toggle":
            self.mijia_link = not self.mijia_link
            return {"ok": True, "mijia_link": self.mijia_link, "message": f"米家警示联动已{'开启' if self.mijia_link else '关闭'}"}
        return {"ok": False, "message": "unsupported"}

    def _state_dict(self) -> Dict[str, Any]:
        st = self._last_status
        return {
            "state": st.state,
            "preset": st.preset,
            "preset_label": st.preset_label,
            "bbox": list(st.bbox) if st.bbox else None,
            "fence": list(st.fence),
            "score": round(st.score, 2),
            "displacement_px": round(st.displacement_px, 1),
            "area_ratio": round(st.area_ratio, 2),
            "lost_streak": st.lost_streak,
            "mijia_link": self.mijia_link,
            "alerts": [a.to_dict() for a in self.sentinel.alerts],
        }

    def handle_action(self, action: str, *, cam_img=None) -> None:
        self.feedback.trigger(action)
        if action == "quit":
            self._running = False
        elif action == "arm_center":
            self.arm_at(320, 240, 112, 112, cam_img=cam_img)
        elif action == "next_preset":
            idx = PRESET_ORDER.index(self.sentinel.preset)
            nxt = PRESET_ORDER[(idx + 1) % len(PRESET_ORDER)]
            self.sentinel.set_preset(nxt)
            self._msg = f"预设：{PRESET_PROFILES[nxt]['label']} · {PRESET_PROFILES[nxt]['desc']}"
            self.toast.show(f"切换：{PRESET_PROFILES[nxt]['label']}", "info")
        elif action == "toggle_mijia":
            self.mijia_link = not self.mijia_link
            self.toast.show(f"米家警示联动：{'开' if self.mijia_link else '关'}", "ok" if self.mijia_link else "info")
        elif action == "ack":
            self.sentinel.acknowledge()
            self._msg = "告警已静音复位，继续布防监控"
            self.toast.show("已静音复位", "ok")
        elif action == "disarm":
            self.sentinel.disarm()
            self._msg = "已撤防 · 轻触画面任意位置重新锁定"
            self.toast.show("已撤防", "info")

    def _on_new_alert(self, msg: str) -> None:
        self._msg = f"⚠ {msg}"
        self.toast.show(msg, "danger")
        self._strobe_light_async()
        if self.mijia_link:
            def _mj() -> None:
                try:
                    self.mijia.apply_mood_preset("alert", source="pinelockon")
                except Exception:
                    pass
            threading.Thread(target=_mj, daemon=True, name="pinelockon-mijia").start()

    def _step_tracking(self, cam_img, now: float, elapsed: float) -> SentinelStatus:
        if self.demo_alert:
            # 演示模式：模拟溢锅面积暴涨或越出电子围栏的真实变化曲线
            if self.sentinel.preset == "boil_watch":
                grow = min(1.62, 1.0 + elapsed * 0.65)
                nw = round(150 * math.sqrt(grow))
                nh = round(140 * math.sqrt(grow))
                bbox: BBox = (320 - nw // 2, 235 - nh // 2, nw, nh)
            else:
                shift = min(185, round(elapsed * 190))
                bbox = (245 + shift, 165, 145, 135)
            st = self.sentinel.update(bbox, 0.94, now=now)
            if st.new_alert is not None:
                self._on_new_alert(st.new_alert.message)
            return st

        if self._pending_arm_bbox is not None and cam_img is not None and self._tracker is not None:
            bx, by, bw, bh = self._pending_arm_bbox
            self._pending_arm_bbox = None
            try:
                self._tracker.init(cam_img, bx, by, bw, bh)
            except Exception:
                pass

        if not self.sentinel.armed:
            return self.sentinel.update(None, 0.0, now=now)

        if self._tracker is None or cam_img is None:
            return self.sentinel.update(self.sentinel.last_bbox, 0.85, now=now)

        try:
            res = self._tracker.track(cam_img, threshold=0.2)
            bbox = (int(res.x), int(res.y), int(res.w), int(res.h))
            score = float(getattr(res, "score", 0.0))
        except Exception:
            bbox = None
            score = 0.0

        st = self.sentinel.update(bbox, score, now=now)
        if st.new_alert is not None:
            self._on_new_alert(st.new_alert.message)
        return st

    def render(self, canvas, cam_img, buttons: List[Rect], *, fps: float = 0.0) -> None:
        if canvas is None or not HAS_MAIX:
            return
        st = self._last_status
        is_alert = st.state == "alert"
        state_col = THEME["danger"] if is_alert else (LOCK_ACCENT if st.state == "tracking" else THEME["muted"])
        state_txt = "告警触发!" if is_alert else ("追踪中" if st.state == "tracking" else "待锁定")

        canvas.draw_rect(0, 0, SCREEN_WIDTH, SCREEN_HEIGHT, color=make_color(THEME["bg"]), thickness=-1)
        draw_top_bar(
            canvas,
            "PineLockOn",
            accent=LOCK_ACCENT,
            pills=[
                {"text": state_txt, "dot_rgb": state_col, "scale": 0.64},
                {"text": st.preset_label, "dot_rgb": THEME["border"], "scale": 0.64},
            ],
            fn_hint="[Fn]锁定",
            telemetry=self.telemetry.temp_badge(),
            fps=fps,
        )

        # 实景视野区域
        if cam_img is not None and HAS_MAIX:
            try:
                view_img = cam_img.resize(SCREEN_WIDTH, VIEW_H)
                canvas.draw_image(0, VIEW_Y, view_img)
            except Exception:
                canvas.draw_rect(0, VIEW_Y, SCREEN_WIDTH, VIEW_H, color=make_color(THEME["inset"]), thickness=-1)
        else:
            canvas.draw_rect(0, VIEW_Y, SCREEN_WIDTH, VIEW_H, color=make_color(THEME["inset"]), thickness=-1)

        # 映射 640×480 坐标 -> (640, VIEW_H) 视野框（去双写红胶囊，改右上角无框微字）
        sy = VIEW_H / 480.0
        fx, fy, fw, fh = st.fence
        fence_col = THEME["danger"] if is_alert else THEME["ok"]
        draw_rounded_rect(canvas, fx, VIEW_Y + round(fy * sy), fw, round(fh * sy), 8, border=fence_col, border_thickness=1 if not is_alert else 2)
        _safe_text(canvas, fx + fw - 66, VIEW_Y + round(fy * sy) + 6, "围栏警戒" if is_alert else "电子围栏", fence_col, scale=0.58)

        # 目标运动轨迹：3 段亮度衰减雷达余晖（旧暗灰黄 -> 新亮琥珀 + 末端小圆点）
        trail_pts = list(self.sentinel.trail)
        n_tr = max(1, len(trail_pts) - 1)
        for i in range(1, len(trail_pts)):
            p0 = trail_pts[i - 1]
            p1 = trail_pts[i]
            frac = i / n_tr
            t_col = THEME["border"] if frac < 0.34 else (soft_border(LOCK_ACCENT, 0.58) if frac < 0.7 else LOCK_ACCENT)
            canvas.draw_line(
                p0[0],
                VIEW_Y + round(p0[1] * sy),
                p1[0],
                VIEW_Y + round(p1[1] * sy),
                color=make_color(t_col),
                thickness=1 if frac < 0.5 else 2,
            )
        if trail_pts:
            lp = trail_pts[-1]
            canvas.draw_circle(lp[0], VIEW_Y + round(lp[1] * sy), 3, color=make_color(LOCK_ACCENT), thickness=-1)

        # 目标锁定框
        if st.bbox is not None:
            bx, by, bw, bh = st.bbox
            ry = VIEW_Y + round(by * sy)
            rh = max(18, round(bh * sy))
            box_col = THEME["danger"] if is_alert else LOCK_ACCENT
            draw_viewfinder_corners(canvas, bx, ry, bw, rh, color=box_col, length=18, thickness=2)
            cx = bx + bw // 2
            cy = ry + rh // 2
            canvas.draw_circle(cx, cy, 3, color=make_color(box_col), thickness=-1)
            badge_lbl = f"膨胀 {st.area_ratio:.2f}×" if st.area_ratio >= 1.25 else f"偏移 {st.displacement_px:.0f}px"
            pill_x = max(fx + 6, min(fx + fw - 102, bx))
            draw_pill(
                canvas,
                pill_x,
                max(VIEW_Y + 4, ry - 24),
                96,
                20,
                badge_lbl,
                fill=THEME["surface"],
                border=None,
                fg=box_col,
                dot_rgb=box_col,
                scale=0.56,
                radius=5,
            )
        else:
            draw_viewfinder_corners(canvas, 250, VIEW_Y + 92, 140, 128, color=THEME["muted"], length=20, thickness=1)
            _safe_text(canvas, 240, VIEW_Y + 148, "点任意位置锁定目标", THEME["text"], scale=0.66)

        # 底部状态与监控台信息条（清晰区分告警触发值与实时遥测值）
        draw_panel(canvas, FOOT_RECT.x, FOOT_RECT.y, FOOT_RECT.w, FOOT_RECT.h, radius=10, accent_bar=state_col if is_alert else LOCK_ACCENT)
        if st.active_alert:
            alert_txt = f"触发：{st.active_alert.message}"
        else:
            alert_txt = self._msg
        _safe_text(canvas, FOOT_RECT.x + 18, FOOT_RECT.y + 8, _first_line(alert_txt, 46.0), THEME["danger"] if is_alert else THEME["text"], scale=0.66)
        _safe_text(
            canvas,
            FOOT_RECT.x + 18,
            FOOT_RECT.y + 28,
            f"实时面积 {st.area_ratio:.2f}× · 实时偏移 {st.displacement_px:.0f}px · 监控台 {self.web_url}",
            THEME["muted"],
            scale=0.58,
        )

        # 底栏 6 键：退出强锁 exit；米家开降级低噪激活态；仅锁中央担任主 CTA
        canvas.draw_rect(0, 418, SCREEN_WIDTH, SCREEN_HEIGHT - 418, color=make_color(THEME["surface"]), thickness=-1)
        canvas.draw_line(0, 418, SCREEN_WIDTH, 418, color=make_color(THEME["border_soft"]), thickness=1)
        for rect in buttons:
            if rect.action == "quit":
                var = "exit"
                b_acc = LOCK_ACCENT
            elif rect.action == "arm_center":
                var = "primary" if st.state != "tracking" else "active"
                b_acc = LOCK_ACCENT
            elif rect.action == "toggle_mijia":
                var = "secondary"
                b_acc = THEME["ok"] if self.mijia_link else THEME["muted"]
            else:
                var = "secondary"
                b_acc = LOCK_ACCENT
            draw_button(canvas, rect, accent=b_acc, variant=var, pressed=self.feedback.is_pressed(rect.action), scale=0.68)

        # 画面内仅保留非告警态轻提示 Toast，告警态不叠双红胶囊
        if not is_alert:
            draw_toast(canvas, self.toast, y=50)

    def run_dry(self, smoke_sec: float = 0.05) -> int:
        self.sentinel.set_preset("boil_watch")
        self.sentinel.arm((240, 160, 120, 120), now=0.0)
        self.sentinel.update((200, 120, 200, 200), 0.9, now=0.5)
        st = self.sentinel.update((200, 120, 200, 200), 0.9, now=1.0)
        assert st.state == "alert", "溢锅膨胀告警未触发"
        if smoke_sec > 0:
            time.sleep(min(0.2, smoke_sec))
        return 0

    def run_board(self, *, smoke_sec: float = 0.0, screenshot_path: str = "") -> int:
        from maix import app, camera, display, image, touchscreen  # type: ignore

        load_board_font(path=self.cfg.font_path)
        self._load_tracker()
        if self.enable_web:
            self._server = PineLockOnServer(
                get_state_fn=self._state_dict,
                get_jpeg_fn=lambda: self._latest_jpg,
                on_action_fn=self._handle_web_action,
                port=self.web_port,
            )
            self.web_url = self._server.start()

        with BusyLock(self.cfg.busy_lock_path):
            cam = camera.Camera(640, 480, fps=30)
            disp = display.Display()
            ts = touchscreen.TouchScreen()
            self.light.open()
            self.side_key.open()

            t0 = time.monotonic()
            saved = False
            last_fps = 0.0
            last_jpg_ts = -1e9
            # 非演示模式下启动后自动锁定居中框方便开箱即看追踪效果
            auto_armed = False
            try:
                while self._running and not app.need_exit():
                    now = time.monotonic()
                    elapsed = now - t0
                    cam_img = cam.read()
                    if not auto_armed and not self.demo_alert:
                        self.arm_at(320, 240, 120, 120, cam_img=cam_img)
                        auto_armed = True

                    self._last_status = self._step_tracking(cam_img, now, elapsed)

                    if self.side_key.is_fn_press(self.side_key.poll()):
                        self.arm_at(320, 240, 120, 120, cam_img=cam_img)

                    buttons = build_bottom_buttons(self.mijia_link)
                    px, py, pressed = ts.read()
                    ev = self.gesture.update(px, py, bool(pressed), now=now)
                    if ev is not None and ev.kind == "tap":
                        hit = hit_test(buttons, ev.x, ev.y)
                        if hit is not None and hit.action:
                            self.handle_action(hit.action, cam_img=cam_img)
                        elif VIEW_Y <= ev.y < VIEW_Y + VIEW_H:
                            frame_y = round((ev.y - VIEW_Y) * (480.0 / VIEW_H))
                            self.arm_at(round(ev.x), frame_y, 112, 112, cam_img=cam_img)

                    canvas = image.Image(SCREEN_WIDTH, SCREEN_HEIGHT, image.Format.FMT_RGB888)
                    fps = self.fps_meter.tick(now)
                    last_fps = fps
                    self.render(canvas, cam_img, buttons, fps=fps)
                    disp.show(canvas)

                    if self.enable_web and (now - last_jpg_ts) >= 0.45:
                        last_jpg_ts = now
                        try:
                            jb = canvas.to_jpeg(quality=72).to_bytes()
                            with self._jpg_lock:
                                self._latest_jpg = bytes(jb)
                        except Exception:
                            pass

                    if screenshot_path and not saved and elapsed >= min(1.8, max(0.7, smoke_sec * 0.7 if smoke_sec > 0 else 1.4)):
                        Path(screenshot_path).parent.mkdir(parents=True, exist_ok=True)
                        canvas.save(screenshot_path)
                        saved = True

                    if smoke_sec > 0 and elapsed >= smoke_sec:
                        break
            finally:
                self.light.off()
                self.side_key.close()
                if self._server is not None:
                    self._server.stop()
                self._release_tracker()
                try:
                    cam.close()
                except Exception:
                    pass
                print(
                    f"PINELOCKON_DONE preset={self.sentinel.preset} demo={self.demo_alert} "
                    f"fps={last_fps:.1f} state={self._last_status.state} alerts={len(self.sentinel.alerts)}"
                )
        return 0


def parse_args(argv: Optional[List[str]] = None) -> argparse.Namespace:
    parser = argparse.ArgumentParser(description="PineLockOn · 任意物体一指锁定万能哨兵")
    parser.add_argument("--preset", choices=PRESET_ORDER, default="boil_watch")
    parser.add_argument("--demo-alert", action="store_true", help="演示溢锅/越界告警触发效果")
    parser.add_argument("--dry-run", action="store_true", help="PC 无硬件冒烟测试")
    parser.add_argument("--smoke-sec", type=float, default=0.0, help="运行指定秒数后退出")
    parser.add_argument("--screenshot", default="", help="保存 HUD 截图路径")
    parser.add_argument("--no-web", action="store_true", help="不启动 :8788 监控台")
    parser.add_argument("--port", type=int, default=8788, help="监控台监听端口")
    return parser.parse_args(argv)


def main(argv: Optional[List[str]] = None) -> int:
    args = parse_args(argv)
    inst = PineLockOnApp(
        preset=args.preset,
        demo_alert=args.demo_alert,
        enable_web=(not args.no_web and not args.dry_run),
        web_port=args.port,
        dry_run=args.dry_run,
    )
    if args.dry_run or not HAS_MAIX:
        return inst.run_dry(smoke_sec=args.smoke_sec or 0.05)
    return inst.run_board(smoke_sec=args.smoke_sec, screenshot_path=args.screenshot)


if __name__ == "__main__":
    sys.exit(main())
