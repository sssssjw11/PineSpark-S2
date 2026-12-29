"""PineMood 主程序（640×480 100% 端侧离线情绪氛围导演 + 米家安全灯光联动）。

硬红线：
- 严禁导入 `MapClient`，零云端人脸上传；
- 严禁使用 Pillow，全部原生 MaixPy 矢量绘制 + `SourceHanSansCN-Regular.otf`；
- `face_emotion.mud` 严格输入 **`64×64 FMT_GRAYSCALE`**，`yolov8n_face.mud` 输入 `640×480 RGB888`。
"""

from __future__ import annotations

import argparse
import gc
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
    draw_progress_bar,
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
    from .emotion_engine import (
        DemoEmotionGenerator,
        EMOTION_COLORS,
        EMOTION_LABELS,
        EMOTION_ZH,
        MOOD_PRESETS,
        MoodSnapshot,
        MoodStateMachine,
        parse_classifier_result,
    )
else:  # pragma: no cover - MaixApp 独立脚本启动路径
    from emotion_engine import (  # type: ignore
        DemoEmotionGenerator,
        EMOTION_COLORS,
        EMOTION_LABELS,
        EMOTION_ZH,
        MOOD_PRESETS,
        MoodSnapshot,
        MoodStateMachine,
        parse_classifier_result,
    )


MOOD_ACCENT = APP_ACCENTS["pinemood"]
CAM_BOX = Rect(10, 52, 314, 294)
SIDE_BOX = Rect(334, 52, 296, 294)
FOOT_BOX = Rect(10, 354, 620, 54)


def _safe_text(canvas, x: int, y: int, text: str, rgb: Tuple[int, int, int], *, scale: float = 0.72) -> None:
    if canvas is None or not HAS_MAIX:
        return
    clean = str(text or "")
    if clean:
        canvas.draw_string(int(x), int(y), clean, color=make_color(rgb), scale=scale)


def _first_line(text: str, max_cols: float) -> str:
    lines = wrap_text(text, max_cols=max_cols, max_lines=1)
    return lines[0] if lines else ""


def build_bottom_buttons(auto_mode: bool) -> List[Rect]:
    return layout_bottom_bar(
        [
            ("自动中" if auto_mode else "建议中", "toggle_auto"),
            ("舒缓", "preset:relax"),
            ("派对", "preset:party"),
            ("护眼", "preset:focus"),
            ("助眠", "preset:sleep"),
            ("退出", "quit"),
        ],
        width=SCREEN_WIDTH,
        height=SCREEN_HEIGHT,
        bar_height=56,
        margin=10,
        gap=6,
    )


class PineMoodApp:
    """PineMood 端侧离线微表情氛围导演主控制器。"""

    def __init__(
        self,
        *,
        auto_mode: bool = False,
        demo_mood: str = "",
        dry_run: bool = False,
    ) -> None:
        self.cfg = load_config()
        self.auto_mode = bool(auto_mode)
        self.demo_mood = demo_mood.strip().lower() if demo_mood else ""
        self.dry_run = bool(dry_run)

        self.mijia = MijiaBridge.from_config(self.cfg, auto_load_session=not self.dry_run)
        self.fsm = MoodStateMachine(ema_alpha=0.35, hold_sec=2.5, cooldown_sec=12.0)
        self.demo_gen = DemoEmotionGenerator(self.demo_mood or "party")
        self.feedback = TouchFeedback(0.18)
        self.toast = ToastBanner(2.4)
        self.fps_meter = FpsMeter()
        self.telemetry = BoardTelemetry(interval_sec=2.0)
        self.gesture = TouchGestureTracker(swipe_px=64.0, long_press_sec=0.65, debounce_sec=0.14)
        self.light = FillLight()
        self.side_key = SideKeyWatcher()

        self._face_det = None
        self._emo_clf = None
        self._last_face_box: Optional[Tuple[int, int, int, int]] = None
        self._last_snap: MoodSnapshot = self.fsm.update(self.demo_gen.sample(0.0), 0.0, face_detected=bool(self.demo_mood))
        self._status: str = "100% 端侧 NPU 离线推理 · 人脸图像绝不上传云端"
        self._running = True
        self._touch_regions: List[Rect] = []
        self._apply_count = 0

    def _pulse_light_async(self, duty: float) -> None:
        if self.dry_run or duty <= 0.0:
            return

        def _w() -> None:
            try:
                self.light.pulse(duty=duty, duration_sec=0.18)
            except Exception:
                pass

        threading.Thread(target=_w, daemon=True, name="pinemood-b25").start()

    def apply_mood(self, mood_key: str, *, now: Optional[float] = None) -> bool:
        if mood_key not in MOOD_PRESETS:
            return False
        cur = time.monotonic() if now is None else float(now)
        res = self.mijia.apply_mood_preset(mood_key, source="pinemood")
        self.fsm.mark_applied(mood_key, cur)
        self._apply_count += 1
        preset = MOOD_PRESETS[mood_key]
        self._pulse_light_async(float(preset["b25_duty"]))
        self._status = res.message
        self.toast.show(res.message, "ok" if res.ok else "warn")
        return res.ok

    def handle_action(self, action: str, *, now: Optional[float] = None) -> None:
        self.feedback.trigger(action)
        if action == "quit":
            self._running = False
        elif action == "toggle_auto":
            self.auto_mode = not self.auto_mode
            txt = "已切至自动氛围导演（防抖2.5s/冷却12s）" if self.auto_mode else "已切至建议模式（确认后联动米家）"
            self._status = txt
            self.toast.show("自动导演已开启" if self.auto_mode else "已切回建议模式", "info")
        elif action == "apply_rec":
            self.apply_mood(self._last_snap.recommended_mood, now=now)
        elif action.startswith("preset:"):
            self.apply_mood(action[7:], now=now)

    def _load_models(self) -> None:
        if not HAS_MAIX or self.dry_run:
            return
        from maix import nn  # type: ignore

        try:
            self._face_det = nn.YOLOv8(model=MODEL_PATHS["yolov8n_face"])
        except Exception:
            self._face_det = None
        try:
            self._emo_clf = nn.Classifier(model=MODEL_PATHS["face_emotion"])
        except Exception:
            self._emo_clf = None

    def _release_models(self) -> None:
        self._face_det = None
        self._emo_clf = None
        gc.collect()

    def _infer_emotion(self, cam_img, now: float) -> MoodSnapshot:
        if self.demo_mood:
            self._last_face_box = (176, 98, 170, 210)
            return self.fsm.update(self.demo_gen.sample(now), now, face_detected=True)

        if self._face_det is None or self._emo_clf is None or cam_img is None:
            self._last_face_box = None
            return self.fsm.update({}, now, face_detected=False)

        from maix import image  # type: ignore

        try:
            objs = self._face_det.detect(cam_img, conf_th=0.45, iou_th=0.45)
        except Exception:
            objs = []

        if not objs:
            self._last_face_box = None
            return self.fsm.update({}, now, face_detected=False)

        # 取面积最大人脸框
        best = max(objs, key=lambda o: o.w * o.h)
        bx, by, bw, bh = max(0, int(best.x)), max(0, int(best.y)), max(8, int(best.w)), max(8, int(best.h))
        self._last_face_box = (bx, by, bw, bh)
        try:
            crop = cam_img.crop(bx, by, min(bw, cam_img.width() - bx), min(bh, cam_img.height() - by))
            small = crop.resize(self._emo_clf.input_width(), self._emo_clf.input_height())
            # 关键真机实测签名：face_emotion.mud 必须输入 64×64 FMT_GRAYSCALE！
            gray = small.to_format(image.Format.FMT_GRAYSCALE)
            raw_res = self._emo_clf.classify(gray)
            scores = parse_classifier_result(raw_res, list(getattr(self._emo_clf, "labels", EMOTION_LABELS)))
            return self.fsm.update(scores, now, face_detected=True)
        except Exception:
            return self.fsm.update({}, now, face_detected=False)

    def render(self, canvas, cam_img, buttons: List[Rect], *, fps: float = 0.0) -> None:
        if canvas is None or not HAS_MAIX:
            return
        snap = self._last_snap
        dom_col = EMOTION_COLORS.get(snap.dominant, MOOD_ACCENT)
        rec_preset = MOOD_PRESETS.get(snap.recommended_mood, MOOD_PRESETS["focus"])
        rec_col = rec_preset["color"]  # type: ignore[assignment]

        canvas.draw_rect(0, 0, SCREEN_WIDTH, SCREEN_HEIGHT, color=make_color(THEME["bg"]), thickness=-1)
        draw_top_bar(
            canvas,
            "PineMood",
            accent=MOOD_ACCENT,
            pills=[
                {"text": "端侧离线", "dot_rgb": THEME["ok"], "scale": 0.62},
                {"text": "自动导演" if self.auto_mode else "建议模式", "dot_rgb": MOOD_ACCENT if self.auto_mode else THEME["border"], "scale": 0.62},
            ],
            fn_hint="[Fn]套用",
            telemetry=self.telemetry.temp_badge(),
            fps=fps,
        )

        # 左区：实景取景（回归 border_soft，去亮彩全框噪音）
        draw_panel(canvas, CAM_BOX.x, CAM_BOX.y, CAM_BOX.w, CAM_BOX.h, radius=10, elevated=False)
        if cam_img is not None and HAS_MAIX:
            try:
                view_img = cam_img.resize(CAM_BOX.w - 8, CAM_BOX.h - 52)
                canvas.draw_image(CAM_BOX.x + 4, CAM_BOX.y + 4, view_img)
            except Exception:
                pass
        else:
            canvas.draw_rect(CAM_BOX.x + 4, CAM_BOX.y + 4, CAM_BOX.w - 8, CAM_BOX.h - 52, color=make_color(THEME["inset"]), thickness=-1)

        if self._last_face_box is not None and snap.face_detected:
            fx, fy, fw, fh = self._last_face_box
            sx = (CAM_BOX.w - 8) / 640.0
            sy = (CAM_BOX.h - 52) / 480.0
            rx = CAM_BOX.x + 4 + round(fx * sx)
            ry = CAM_BOX.y + 4 + round(fy * sy)
            rw = max(44, min(CAM_BOX.w - 16, round(fw * sx)))
            rh = max(48, min(CAM_BOX.h - 60, round(fh * sy)))
            draw_viewfinder_corners(canvas, rx, ry, rw, rh, color=dom_col, length=16, thickness=2)
            draw_pill(
                canvas,
                rx,
                max(CAM_BOX.y + 8, ry - 24),
                96,
                20,
                f"{snap.dominant_zh} {round(snap.confidence * 100)}%",
                fill=THEME["surface"],
                border=None,
                fg=THEME["text"],
                dot_rgb=dom_col,
                scale=0.56,
                radius=5,
            )
        else:
            draw_viewfinder_corners(canvas, CAM_BOX.x + 76, CAM_BOX.y + 48, 162, 146, color=THEME["border"], length=18, thickness=1)
            # 深暗半实心无框胶囊背板确保高对比度 >7:1
            draw_pill(canvas, CAM_BOX.x + 92, CAM_BOX.y + 108, 130, 26, "等待人脸入镜…", fill=THEME["bg"], border=None, fg=THEME["text"], scale=0.66, radius=6)

        # 左区底部情绪主标签条
        _safe_text(canvas, CAM_BOX.x + 14, CAM_BOX.y2 - 36, f"当前情绪 · {snap.dominant_zh}", THEME["text"], scale=0.78)
        canvas.draw_rect(CAM_BOX.x2 - 86, CAM_BOX.y2 - 31, 2, 10, color=make_color(THEME["ok"]), thickness=-1)
        _safe_text(canvas, CAM_BOX.x2 - 78, CAM_BOX.y2 - 34, "零上传人脸", THEME["muted"], scale=0.58)

        # 右区：仅 Top 1 主导情绪点亮主题色，其余 6 条沉降灰蓝轨道；拆嵌套小框改 1px 分割线
        draw_panel(canvas, SIDE_BOX.x, SIDE_BOX.y, SIDE_BOX.w, SIDE_BOX.h, radius=10, accent_bar=MOOD_ACCENT)
        _safe_text(canvas, SIDE_BOX.x + 16, SIDE_BOX.y + 10, "7 类微表情实时能量", THEME["text"], scale=0.72)
        for i, lbl in enumerate(EMOTION_LABELS):
            ey = SIDE_BOX.y + 38 + i * 22
            val = float(snap.scores.get(lbl, 0.0))
            is_dom = lbl == snap.dominant
            bar_col = MOOD_ACCENT if is_dom else THEME["surface_hi"]
            _safe_text(canvas, SIDE_BOX.x + 16, ey + 1, EMOTION_ZH[lbl], THEME["text"] if is_dom else THEME["muted"], scale=0.60)
            draw_progress_bar(canvas, SIDE_BOX.x + 64, ey + 5, 172, 8, val, track_rgb=THEME["inset"], fill_rgb=bar_col)
            _safe_text(canvas, SIDE_BOX.x + 244, ey + 1, f"{round(val * 100):2d}%", THEME["text"] if is_dom else THEME["border"], scale=0.56)

        cd_txt = f"冷却 {snap.cooldown_left:.0f}s" if snap.cooldown_left > 0.1 else "就绪可切"
        _safe_text(canvas, SIDE_BOX.x + 16, SIDE_BOX.y + 196, f"稳定确认进度 · {cd_txt}", THEME["muted"], scale=0.58)
        draw_progress_bar(canvas, SIDE_BOX.x + 16, SIDE_BOX.y + 216, SIDE_BOX.w - 32, 6, snap.hold_progress, track_rgb=THEME["inset"], fill_rgb=MOOD_ACCENT)

        # 拆除嵌套边框：一条 1px 暗灰分割线 + 裸露式推荐区 + 全屏唯一主 CTA「立即套用」
        canvas.draw_line(SIDE_BOX.x + 16, SIDE_BOX.y + 234, SIDE_BOX.x2 - 16, SIDE_BOX.y + 234, color=make_color(THEME["border_soft"]), thickness=1)
        _safe_text(canvas, SIDE_BOX.x + 16, SIDE_BOX.y + 244, f"推荐：{snap.recommended_label}", THEME["text"], scale=0.74)
        _safe_text(canvas, SIDE_BOX.x + 16, SIDE_BOX.y + 266, _first_line(str(rec_preset["desc"]), 24.0), THEME["muted"], scale=0.56)
        r_apply = Rect(SIDE_BOX.x2 - 92, SIDE_BOX.y + 246, 78, 34, "立即套用", "apply_rec")
        draw_button(canvas, r_apply, accent=MOOD_ACCENT, variant="primary", pressed=self.feedback.is_pressed("apply_rec"), scale=0.62)
        self._touch_regions = [r_apply]

        # 底部状态条
        draw_panel(canvas, FOOT_BOX.x, FOOT_BOX.y, FOOT_BOX.w, FOOT_BOX.h, radius=9)
        active_lbl = str(MOOD_PRESETS.get(self.fsm.active_mood, MOOD_PRESETS["focus"])["label"])
        _safe_text(canvas, FOOT_BOX.x + 16, FOOT_BOX.y + 8, f"当前氛围：{active_lbl}  ·  联动次数：{self._apply_count}  ·  仅操作米家安全设备", THEME["text"], scale=0.64)
        _safe_text(canvas, FOOT_BOX.x + 16, FOOT_BOX.y + 29, _first_line(self._status, 52.0), THEME["muted"], scale=0.58)

        # 底栏 6 键：退出强锁 exit，取消重复粉色主 CTA（右侧「立即套用」独占焦点）
        canvas.draw_rect(0, 418, SCREEN_WIDTH, SCREEN_HEIGHT - 418, color=make_color(THEME["surface"]), thickness=-1)
        canvas.draw_line(0, 418, SCREEN_WIDTH, 418, color=make_color(THEME["border_soft"]), thickness=1)
        for rect in buttons:
            if rect.action == "quit":
                var = "exit"
            elif rect.action == "toggle_auto":
                var = "active" if self.auto_mode else "secondary"
            else:
                var = "secondary"
            draw_button(canvas, rect, accent=MOOD_ACCENT, variant=var, pressed=self.feedback.is_pressed(rect.action), scale=0.70)

        draw_toast(canvas, self.toast, y=50)

    def run_dry(self, smoke_sec: float = 0.1) -> int:
        t0 = time.monotonic()
        self.demo_mood = self.demo_mood or "party"
        self.demo_gen = DemoEmotionGenerator(self.demo_mood)
        for step in range(8):
            now = t0 + step * 0.5
            self._last_snap = self.fsm.update(self.demo_gen.sample(now), now, face_detected=True)
            if self._last_snap.should_auto_apply:
                self.apply_mood(self._last_snap.recommended_mood, now=now)
        self.handle_action("preset:relax", now=t0 + 10.0)
        if smoke_sec > 0:
            time.sleep(min(0.2, smoke_sec))
        return 0

    def run_board(self, *, smoke_sec: float = 0.0, screenshot_path: str = "") -> int:
        from maix import app, camera, display, image, touchscreen  # type: ignore

        load_board_font(path=self.cfg.font_path)
        self._load_models()
        with BusyLock(self.cfg.busy_lock_path):
            cam = camera.Camera(640, 480, fps=30)
            disp = display.Display()
            ts = touchscreen.TouchScreen()
            self.light.open()
            self.side_key.open()

            t0 = time.monotonic()
            saved = False
            last_fps = 0.0
            try:
                while self._running and not app.need_exit():
                    now = time.monotonic()
                    cam_img = cam.read()
                    self._last_snap = self._infer_emotion(cam_img, now)
                    if self.auto_mode and self._last_snap.should_auto_apply:
                        self.apply_mood(self._last_snap.recommended_mood, now=now)

                    if self.side_key.is_fn_press(self.side_key.poll()):
                        self.apply_mood(self._last_snap.recommended_mood, now=now)

                    buttons = build_bottom_buttons(self.auto_mode)
                    px, py, pressed = ts.read()
                    ev = self.gesture.update(px, py, bool(pressed), now=now)
                    if ev is not None and ev.kind == "tap":
                        hit = hit_test(self._touch_regions + buttons, ev.x, ev.y)
                        if hit is not None and hit.action:
                            self.handle_action(hit.action, now=now)

                    canvas = image.Image(SCREEN_WIDTH, SCREEN_HEIGHT, image.Format.FMT_RGB888)
                    fps = self.fps_meter.tick(now)
                    last_fps = fps
                    self.render(canvas, cam_img, buttons, fps=fps)
                    disp.show(canvas)

                    if screenshot_path and not saved and (now - t0) >= min(1.5, max(0.5, smoke_sec * 0.6 if smoke_sec > 0 else 1.2)):
                        Path(screenshot_path).parent.mkdir(parents=True, exist_ok=True)
                        canvas.save(screenshot_path)
                        saved = True

                    if smoke_sec > 0 and (now - t0) >= smoke_sec:
                        break
            finally:
                self.light.off()
                self.side_key.close()
                self._release_models()
                try:
                    cam.close()
                except Exception:
                    pass
                print(
                    f"PINEMOOD_DONE auto={self.auto_mode} demo={self.demo_mood or 'live'} "
                    f"fps={last_fps:.1f} mood={self._last_snap.dominant} applies={self._apply_count}"
                )
        return 0


def parse_args(argv: Optional[List[str]] = None) -> argparse.Namespace:
    parser = argparse.ArgumentParser(description="PineMood · 端侧离线情绪氛围导演")
    parser.add_argument("--auto", action="store_true", help="启动即开启自动氛围导演")
    parser.add_argument("--demo-mood", choices=("", "relax", "party", "focus", "sleep"), default="")
    parser.add_argument("--dry-run", action="store_true", help="PC 无硬件冒烟测试")
    parser.add_argument("--smoke-sec", type=float, default=0.0, help="运行指定秒数后退出")
    parser.add_argument("--screenshot", default="", help="保存 HUD 截图路径")
    return parser.parse_args(argv)


def main(argv: Optional[List[str]] = None) -> int:
    args = parse_args(argv)
    inst = PineMoodApp(auto_mode=args.auto, demo_mood=args.demo_mood, dry_run=args.dry_run)
    if args.dry_run or not HAS_MAIX:
        return inst.run_dry(smoke_sec=args.smoke_sec or 0.05)
    return inst.run_board(smoke_sec=args.smoke_sec, screenshot_path=args.screenshot)


if __name__ == "__main__":
    sys.exit(main())
