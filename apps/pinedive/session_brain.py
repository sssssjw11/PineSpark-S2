"""PineDive 核心 Brain 状态机（深度复刻 Freefall 四运行模式、墨迹层与三重物理急停）。

运行模式硬约束：
1. `DRY_RUN`：模拟规划并绘制墨迹涟漪，绝不向手机发送任何点击/键入。
2. `GUIDE`：**只画不点**（硬拒绝一切操控类动词，仅执行 `point/circle/arrow/highlight/clear/say/done`）。
3. `BACKGROUND`：默认无障碍模式，按 `#N` 元素安全执行；遇高危动作强制挂起等待人工确认。
4. `DRIVE`：接管模式，必须显式授予 `allow_drive=True` 才能切入。

急停防线：`DoubleTapStopDetector`（1 秒内连按 `Esc×2` 或 `[Fn]×2`）+ `ShakeDetector`（猛甩松果机身）+ 网页/API `STOP`。
"""

from __future__ import annotations

import threading
import time
from dataclasses import dataclass, field, replace
from enum import Enum
from typing import Any, Callable, Dict, List, Optional, Sequence, Tuple

import cv2
import numpy as np

from pinecore.hardware import ShakeDetector

if __package__:
    from .action_dsl import (
        CONTROL_VERBS,
        DiveAction,
        INK_VERBS,
        InkAnnotation,
        StreamingActionParser,
        redact_action_for_log,
    )
    from .decider_planner import BigPlanner, DEMO_TASKS, FastDecider
    from .phone_bridge import PhoneBridge, PhoneObservation, UiElement
    from .privacy_shield import apply_privacy_blackout, detect_sensitive_regions
else:  # pragma: no cover - MaixApp 独立脚本启动路径
    from action_dsl import (  # type: ignore
        CONTROL_VERBS,
        DiveAction,
        INK_VERBS,
        InkAnnotation,
        StreamingActionParser,
        redact_action_for_log,
    )
    from decider_planner import BigPlanner, DEMO_TASKS, FastDecider  # type: ignore
    from phone_bridge import PhoneBridge, PhoneObservation, UiElement  # type: ignore
    from privacy_shield import apply_privacy_blackout, detect_sensitive_regions  # type: ignore


class DiveMode(str, Enum):
    DRY_RUN = "dry_run"
    GUIDE = "guide"
    BACKGROUND = "background"
    DRIVE = "drive"

    @property
    def label(self) -> str:
        return {
            DiveMode.DRY_RUN: "DRY演练",
            DiveMode.GUIDE: "GUIDE引导",
            DiveMode.BACKGROUND: "BG无障碍",
            DiveMode.DRIVE: "DRIVE接管",
        }[self]


class DiveState(str, Enum):
    IDLE = "idle"
    OBSERVING = "observing"
    PLANNING = "planning"
    GUIDING = "guiding"
    ACTING = "acting"
    AWAITING_CONFIRM = "awaiting_confirm"
    DONE = "done"
    STOPPED = "stopped"
    ERROR = "error"


class DoubleTapStopDetector:
    """复刻 Freefall `Esc × 2`（1 秒窗）快速急停检测器。"""

    def __init__(self, window_sec: float = 1.0) -> None:
        self.window_sec = max(0.2, float(window_sec))
        self._last_tap: float = -1e9

    def tap(self, now: Optional[float] = None) -> bool:
        ts = time.monotonic() if now is None else float(now)
        if 0.0 <= (ts - self._last_tap) <= self.window_sec:
            self._last_tap = -1e9
            return True
        self._last_tap = ts
        return False

    def reset(self) -> None:
        self._last_tap = -1e9


@dataclass(frozen=True)
class DiveSnapshot:
    """供 640×480 HUD、`:8786` 伴侣页与 `:18786` MCP HTTP 共享的不可变快照。"""

    mode: DiveMode
    state: DiveState
    allow_drive: bool
    title: str
    utterance: str
    say_text: str
    status_message: str
    scene: str
    source: str
    privacy_redactions: int
    element_count: int
    frame_changed: bool
    ink_items: Tuple[InkAnnotation, ...]
    action_log: Tuple[Tuple[str, str, str], ...]   # (verb_tag, risk, text)
    pending_action: Optional[DiveAction]
    rejected_count: int
    audit_events: Tuple[str, ...] = field(default_factory=tuple)


class SessionBrain:
    """线程安全的 PineDive 运行时大脑（对标 `freefall serve`）。"""

    def __init__(
        self,
        bridge: PhoneBridge,
        *,
        decider: Optional[FastDecider] = None,
        planner: Optional[BigPlanner] = None,
        initial_mode: DiveMode = DiveMode.GUIDE,
        allow_drive: bool = False,
        dry_run: bool = False,
        mask_keyboard: bool = False,
        fill_light_fn: Optional[Callable[[], Any]] = None,
        shake_detector: Optional[ShakeDetector] = None,
    ) -> None:
        self.bridge = bridge
        self.decider = decider or FastDecider()
        self.planner = planner or BigPlanner(None)
        self.dry_run = bool(dry_run)
        self.mask_keyboard = bool(mask_keyboard)
        self._fill_light_fn = fill_light_fn
        self._shake = shake_detector or ShakeDetector()
        self.double_tap = DoubleTapStopDetector(1.0)
        self._lock = threading.RLock()

        self._allow_drive = bool(allow_drive)
        self._mode = initial_mode
        if self._mode == DiveMode.DRIVE and not self._allow_drive:
            self._mode = DiveMode.BACKGROUND

        self._state = DiveState.IDLE
        self._title = "PineDive 就绪 · 手机版 Skydive"
        self._utterance = ""
        self._say_text = "默认 GUIDE 引导模式（只画不点，零误触）"
        self._status_message = "切剧本或按「看屏规划」体验 Freefall 流式闭环"
        self._scene = "settings"
        self._source = "demo_phone"
        self._privacy_redactions = 0
        self._elements: Tuple[UiElement, ...] = ()
        self._masked_bgr: Optional[np.ndarray] = None
        self._masked_jpeg: Optional[bytes] = None
        self._prev_gray: Optional[np.ndarray] = None
        self._frame_changed = True
        self._ink: List[InkAnnotation] = []
        self._action_log: List[Tuple[str, str, str]] = []
        self._pending_action: Optional[DiveAction] = None
        self._pending_tail: List[DiveAction] = []
        self._rejected_count = 0
        self._stop_flag = threading.Event()
        self._audit_events: List[str] = []

        # 初始化一帧默认手机观测，确保首帧即有高清屏幕与控件
        self.observe(scene_hint="settings")

    def _audit(self, msg: str) -> None:
        ts = time.strftime("%H:%M:%S")
        self._audit_events.append(f"{ts} {msg}")
        if len(self._audit_events) > 24:
            self._audit_events = self._audit_events[-24:]

    def _record_log(self, verb: str, risk: str, text: str) -> None:
        self._action_log.append((verb.upper(), risk, text[:34]))
        if len(self._action_log) > 8:
            self._action_log = self._action_log[-8:]

    @property
    def mode(self) -> DiveMode:
        with self._lock:
            return self._mode

    @property
    def state(self) -> DiveState:
        with self._lock:
            return self._state

    @property
    def allow_drive(self) -> bool:
        with self._lock:
            return self._allow_drive

    def set_allow_drive(self, allowed: bool) -> bool:
        with self._lock:
            self._allow_drive = bool(allowed)
            if not self._allow_drive and self._mode == DiveMode.DRIVE:
                self._mode = DiveMode.BACKGROUND
            self._audit(f"ALLOW_DRIVE={self._allow_drive}")
            return self._allow_drive

    def set_mode(self, mode: DiveMode | str) -> Dict[str, Any]:
        target = mode if isinstance(mode, DiveMode) else DiveMode(str(mode).strip().lower())
        with self._lock:
            if target == DiveMode.DRIVE and not self._allow_drive:
                self._status_message = "需先解锁 Allow Drive 才可进入接管模式"
                return {"ok": False, "error": "drive_mode_locked", "message": self._status_message}
            self._mode = target
            self._status_message = f"已切至 {target.label}"
            self._audit(f"MODE={target.value}")
            return {"ok": True, "mode": target.value, "label": target.label}

    def clear_ink(self) -> None:
        with self._lock:
            self._ink.clear()
            self._status_message = "已清除屏幕点击穿透墨迹"

    def get_masked_frame_bgr(self) -> Optional[np.ndarray]:
        with self._lock:
            return None if self._masked_bgr is None else self._masked_bgr.copy()

    def get_masked_jpeg(self) -> Optional[bytes]:
        with self._lock:
            return self._masked_jpeg

    def observe(self, *, scene_hint: Optional[str] = None) -> PhoneObservation:
        """抓屏 + 隐私涂黑（`Privacy Blackout`）+ 64×36 差分帧检测。"""
        obs = self.bridge.capture_observation(scene_hint=scene_hint)
        h, w = obs.bgr_image.shape[:2]
        regions = detect_sensitive_regions(
            obs.elements,
            w,
            h,
            current_package=obs.current_package,
            mask_keyboard_zone=self.mask_keyboard,
        )
        masked_res = apply_privacy_blackout(obs.bgr_image, regions)
        changed, gray64 = self.decider.is_frame_changed(self._prev_gray, masked_res.masked_image)

        ok_enc, enc_buf = cv2.imencode(".jpg", masked_res.masked_image, [int(cv2.IMWRITE_JPEG_QUALITY), 82])
        jpeg_bytes = enc_buf.tobytes() if ok_enc else None

        with self._lock:
            self._elements = obs.elements
            self._masked_bgr = masked_res.masked_image
            self._masked_jpeg = jpeg_bytes
            self._prev_gray = gray64
            self._frame_changed = changed
            self._privacy_redactions = masked_res.redaction_count
            self._source = obs.source
            self._scene = scene_hint or self.bridge.synth.scene
        return obs

    def _resolve_norm_xy(self, action: DiveAction, elements: Sequence[UiElement]) -> Tuple[int, int]:
        if action.target_element is not None:
            el = self.bridge.resolve_element(action.target_element, elements)
            if el is not None:
                return el.center_norm
        return (action.norm_x if action.norm_x is not None else 500, action.norm_y if action.norm_y is not None else 500)

    def _apply_ink_action(self, action: DiveAction, elements: Sequence[UiElement]) -> None:
        if action.verb == "clear":
            self._ink.clear()
            return
        if action.verb == "point":
            cx, cy = self._resolve_norm_xy(action, elements)
            lbl = action.args[2] if len(action.args) >= 3 else (action.args[1] if action.target_element is not None and len(action.args) >= 2 else "")
            self._ink.append(InkAnnotation(kind="point", x1=cx, y1=cy, radius=38, label=lbl[:12], color="yellow"))
        elif action.verb == "circle":
            cx, cy = self._resolve_norm_xy(action, elements)
            rad = int(action.args[2]) if len(action.args) >= 3 else 56
            self._ink.append(InkAnnotation(kind="circle", x1=cx, y1=cy, radius=rad, color="yellow"))
        elif action.verb == "arrow":
            x1, y1, x2, y2 = (int(action.args[0]), int(action.args[1]), int(action.args[2]), int(action.args[3]))
            self._ink.append(InkAnnotation(kind="arrow", x1=x1, y1=y1, x2=x2, y2=y2, color="yellow"))
        elif action.verb == "highlight":
            x, y, w, h = (int(action.args[0]), int(action.args[1]), int(action.args[2]), int(action.args[3]))
            self._ink.append(InkAnnotation(kind="highlight", x1=x, y1=y, x2=x + w, y2=y + h, color="cyan"))

    def _is_pw_target(self, action: DiveAction, elements: Sequence[UiElement]) -> bool:
        if action.target_element is None:
            return False
        el = self.bridge.resolve_element(action.target_element, elements)
        return bool(el and el.is_password)

    def _run_action_list(self, actions: Sequence[DiveAction], elements: Sequence[UiElement], *, bypass_confirm: bool = False) -> Dict[str, Any]:
        done_count = 0
        for idx, raw_act in enumerate(actions):
            if self._stop_flag.is_set():
                return {"ok": False, "stopped": True, "message": "执行中途已急停"}

            risk, reason = self.decider.assess_action_risk(raw_act, elements)
            act = replace(raw_act, risk_level=risk, requires_confirm=(risk == "confirm"))
            safe_log = redact_action_for_log(act, is_password_target=self._is_pw_target(act, elements))

            with self._lock:
                cur_mode = self._mode

            # 1. Guide 模式：硬拒绝一切非引导操控动词（100% 复刻 Freefall）
            if cur_mode == DiveMode.GUIDE and act.verb in CONTROL_VERBS:
                with self._lock:
                    self._rejected_count += 1
                    self._record_log(act.verb, "blocked", f"引导禁点: {act.display_zh}")
                    self._audit(f"GUIDE_BLOCK {act.verb}")
                continue

            # 2. 墨迹 / 元信息动词：全模式安全执行
            if act.verb in INK_VERBS:
                with self._lock:
                    self._apply_ink_action(act, elements)
                    self._record_log(act.verb, "safe", act.display_zh)
                done_count += 1
                continue

            if act.verb == "say":
                with self._lock:
                    self._say_text = act.args[0][:42]
                    self._record_log("say", "safe", act.args[0])
                done_count += 1
                continue

            if act.verb == "done":
                summary = act.args[0] if act.args else "任务完成"
                with self._lock:
                    self._state = DiveState.DONE
                    self._status_message = summary[:48]
                    self._record_log("done", "safe", summary)
                done_count += 1
                continue

            if act.verb in ("wait", "inspect", "task", "note"):
                with self._lock:
                    self._record_log(act.verb, "safe", act.display_zh)
                done_count += 1
                continue

            # 3. 高危动作不可绕过强确认拦截
            if risk == "confirm" and not bypass_confirm:
                with self._lock:
                    self._pending_action = act
                    self._pending_tail = list(actions[idx + 1 :])
                    self._state = DiveState.AWAITING_CONFIRM
                    self._status_message = f"高危动作需确认 ({reason})"
                    self._record_log(act.verb, "confirm", f"[需确认] {act.display_zh}")
                    self._audit(f"CONFIRM_GATE {safe_log}")
                return {
                    "ok": False,
                    "awaiting_confirmation": True,
                    "reason": reason,
                    "pending": act.display_zh,
                }

            # 4. Dry-run 模式：仅画落点涟漪，绝不发真实输入
            allow_real = (cur_mode in (DiveMode.BACKGROUND, DiveMode.DRIVE)) and (not self.dry_run)
            if not allow_real:
                nx, ny = self._resolve_norm_xy(act, elements)
                with self._lock:
                    self._ink.append(InkAnnotation(kind="ripple", x1=nx, y1=ny, radius=34, color="orange"))
                    self._record_log(act.verb, "safe", f"[演练] {act.display_zh}")
                done_count += 1
                continue

            # 5. 实执行（Background / Drive）
            res = self.bridge.execute_action(act, elements, allow_real_input=True)
            nx, ny = self._resolve_norm_xy(act, elements)
            with self._lock:
                self._ink.append(InkAnnotation(kind="ripple", x1=nx, y1=ny, radius=30, color="cyan"))
                self._record_log(act.verb, "safe", str(res.get("message") or act.display_zh))
                self._audit(f"EXEC {safe_log}")
            done_count += 1
            bypass_confirm = False  # 确认仅放行当步高危，后续步骤仍重新安检

        with self._lock:
            if self._state not in (DiveState.AWAITING_CONFIRM, DiveState.STOPPED):
                self._state = DiveState.GUIDING if self._mode == DiveMode.GUIDE else DiveState.DONE
        return {"ok": True, "executed": done_count}

    def run_utterance(
        self,
        utterance: str = "",
        *,
        demo_key: Optional[str] = None,
        force_demo: bool = False,
    ) -> Dict[str, Any]:
        """执行完整 Freefall 闭环：问话判定 → 抓屏隐私涂黑 → 流式逐行规划 → 风险门控 → 墨迹/执行。"""
        spec = DEMO_TASKS.get(demo_key or "")
        eff_utter = (utterance or (spec.utterance if spec else "教我怎么关掉自动续费")).strip()
        ok_addr, addr_reason = self.decider.is_addressed_to_agent(eff_utter)
        if not ok_addr:
            with self._lock:
                self._status_message = f"忽略非指令输入 ({addr_reason})"
            return {"ok": False, "ignored": True, "reason": addr_reason}

        with self._lock:
            self._stop_flag.clear()
            self._ink.clear()
            self._action_log.clear()
            self._pending_action = None
            self._pending_tail = []
            self._rejected_count = 0
            self._utterance = eff_utter
            self._title = spec.title if spec else f"任务：{eff_utter[:18]}"
            self._state = DiveState.OBSERVING
            self._status_message = "正在截屏并执行隐私涂黑…"

        obs = self.observe(scene_hint=spec.scene if spec else None)
        with self._lock:
            self._state = DiveState.PLANNING
            cur_mode = self._mode
            masked_jpg = self._masked_jpeg

        parser = StreamingActionParser()
        queued: List[DiveAction] = []
        for chunk in self.planner.stream_plan(
            masked_jpg,
            eff_utter,
            obs.elements,
            cur_mode.value,
            demo_key=demo_key,
            force_demo=force_demo,
        ):
            queued.extend(parser.feed(chunk))
        queued.extend(parser.flush())

        if parser.rejected_lines:
            with self._lock:
                self._rejected_count += len(parser.rejected_lines)
                self._audit(f"DSL_REJECT={len(parser.rejected_lines)}")

        return self._run_action_list(queued, obs.elements)

    def confirm(self, *, approved: bool) -> Dict[str, Any]:
        with self._lock:
            pending = self._pending_action
            tail = list(self._pending_tail)
            elements = self._elements
            if pending is None:
                return {"ok": False, "error": "no_pending_action"}
            self._pending_action = None
            self._pending_tail = []
            if approved is not True:
                self._state = DiveState.STOPPED
                self._status_message = "已拒绝高危动作"
                self._record_log(pending.verb, "blocked", f"已拒: {pending.display_zh}")
                self._audit("CONFIRM_DENIED")
                return {"ok": True, "denied": True, "message": self._status_message}
            self._state = DiveState.ACTING
        return self._run_action_list([pending] + tail, elements, bypass_confirm=True)

    def emergency_stop(self, *, reason: str = "user_stop") -> Dict[str, Any]:
        """三重急停终点：立刻中断执行、清除挂起队列、双通道回桌面并短闪 B25。"""
        self._stop_flag.set()
        channels = self.bridge.emergency_stop()
        if self._fill_light_fn is not None:
            try:
                self._fill_light_fn()
            except Exception:
                pass
        with self._lock:
            self._pending_action = None
            self._pending_tail = []
            self._state = DiveState.STOPPED
            self._status_message = f"已急停 ({reason} → {'+'.join(channels)})"
            self._audit(f"STOP {reason}")
        return {"ok": True, "stopped": True, "reason": reason, "channels": channels, "message": self._status_message}

    def feed_imu(self, acc: Tuple[float, float, float], gyro: Tuple[float, float, float], ts: float) -> bool:
        if self._shake.update(acc, gyro, ts):
            self.emergency_stop(reason="imu_shake")
            return True
        return False

    def snapshot(self) -> DiveSnapshot:
        with self._lock:
            return DiveSnapshot(
                mode=self._mode,
                state=self._state,
                allow_drive=self._allow_drive,
                title=self._title,
                utterance=self._utterance,
                say_text=self._say_text,
                status_message=self._status_message,
                scene=self._scene,
                source=self._source,
                privacy_redactions=self._privacy_redactions,
                element_count=len(self._elements),
                frame_changed=self._frame_changed,
                ink_items=tuple(self._ink),
                action_log=tuple(self._action_log),
                pending_action=self._pending_action,
                rejected_count=self._rejected_count,
                audit_events=tuple(self._audit_events),
            )
