"""PineDeck Pro 预览审单状态机、IME 防护与摇晃物理急停撤销。

安全铁律：
1. 模型输出必须停留在 `REVIEW` 态接受可视审单；未经侧面 `Func` 键或大绿确认按钮武装
   （进入 `ARMED`），绝不向主机写入任何按键或鼠标事件。
2. 注入期间持续检测 `ImuTracker` / `ShakeDetector` 摇晃峰值及 `abort_event`，
   一旦触发立刻中止后续帧并发送 `Esc` + `Ctrl+Z` 撤销。
3. 无 `/dev/hidg0` 连接或 `dry_run=True` 时，只预览/记录报告不盲打物理主机。
4. KVM 模式下所有 `blocked=True` 命令一律硬拦截跳过，绝不允许绕过。
"""

from __future__ import annotations

import os
import threading
import time
from dataclasses import dataclass, field
from enum import Enum
from pathlib import Path
from typing import Any, Callable, Dict, List, Optional, Tuple

if __package__:
    from .vision_extract import (
        DeckMode,
        KvmAuditReport,
        LumiTouchResult,
        TableExtractionResult,
        TouchTarget,
        audit_kvm_command,
        build_demo_result,
    )
else:  # pragma: no cover - MaixApp 独立脚本启动路径
    from vision_extract import (  # type: ignore
        DeckMode,
        KvmAuditReport,
        LumiTouchResult,
        TableExtractionResult,
        TouchTarget,
        audit_kvm_command,
        build_demo_result,
    )

try:
    from pinecore.hardware import ShakeDetector
    from pinecore.hid_bridge import (
        BTN_LEFT,
        BTN_NONE,
        BTN_RIGHT,
        HID_KEYBOARD_REPORT_LEN,
        HidBridge,
        HidFrame,
        KEY_ENTER,
        MOD_LSHIFT,
        MOD_NONE,
        RecordingTransport,
        build_ascii_injection_reports,
        build_key_tap_frames,
        build_unicode_injection_reports,
        encode_keyboard_report,
        encode_touchpad_report,
        is_pure_ascii_typable,
    )
except ImportError as exc:  # pragma: no cover
    raise RuntimeError("PineDeck 依赖 pinecore 底座，请确认部署包内包含 pinecore/") from exc


class DeckState(str, Enum):
    """审单与物理注入状态机。"""

    IDLE = "idle"
    SCANNING = "scanning"
    REVIEW = "review"
    ARMED = "armed"
    INJECTING = "injecting"
    DONE = "done"
    ABORTED = "aborted"
    ERROR = "error"


@dataclass
class ImeConfig:
    """Windows 中文输入法（IME）防护配置。"""

    auto_shift_before_ascii: bool = False
    auto_shift_before_unicode: bool = False
    warn_cn_ime: bool = True
    shift_settle_sec: float = 0.08
    press_enter_after_text: bool = False
    sanitize_formulas: bool = True

    def to_dict(self) -> Dict[str, Any]:
        return {
            "auto_shift_before_ascii": self.auto_shift_before_ascii,
            "auto_shift_before_unicode": self.auto_shift_before_unicode,
            "warn_cn_ime": self.warn_cn_ime,
            "shift_settle_sec": self.shift_settle_sec,
            "press_enter_after_text": self.press_enter_after_text,
            "sanitize_formulas": self.sanitize_formulas,
        }


def detect_injection_channel(text: str) -> Tuple[str, str]:
    """判定待注入文本的 HID 通道代码与中文显示标签。"""
    if not text:
        return ("noop", "空内容")
    if is_pure_ascii_typable(text):
        return ("ascii", "ASCII 直敲")
    return ("unicode_ps_b64", "剪贴板中文注入")


def default_usb_hid_probe() -> bool:
    """探测板端 USB HID 字符设备节点是否就绪。"""
    return Path("/dev/hidg0").exists()


def default_usb_udc_state(udc_root: str = "/sys/class/udc") -> str:
    """读取 Linux UDC 控制器连接状态（如 configured / not attached / unknown）。"""
    root = Path(udc_root)
    if not root.is_dir():
        return "unknown"
    try:
        entries = sorted(root.iterdir())
        for entry in entries:
            state_file = entry / "state"
            if state_file.is_file():
                state = state_file.read_text(encoding="utf-8", errors="replace").strip().lower()
                if state:
                    return state
    except OSError:
        return "unknown"
    return "unknown"


def default_usb_udc_attached() -> bool:
    """当且仅当板端 UDC 状态为 `configured` 时认为已与电脑完成 USB 枚举。"""
    return default_usb_udc_state() == "configured"


@dataclass
class ReviewSnapshot:
    """供 2.4 寸屏渲染与 O5 HTTP Tool Server 查询的只读状态快照。"""

    state: DeckState
    mode: DeckMode
    title: str
    summary_lines: List[str]
    channel_code: str
    channel_label: str
    ime_hint: str
    usb_connected: bool
    dry_run: bool
    armed: bool
    is_demo: bool
    status_message: str
    payload_preview: str = ""
    blocked_count: int = 0
    selected_target: Optional[TouchTarget] = None
    audit_events: List[Dict[str, Any]] = field(default_factory=list)
    usb_attached: bool = False


class ReviewGuard:
    """线程安全的预览审单与物理注入护栏。"""

    def __init__(
        self,
        *,
        hid_bridge: Optional[HidBridge] = None,
        shake_detector: Optional[ShakeDetector] = None,
        dry_run: bool = False,
        usb_probe_fn: Callable[[], bool] = default_usb_hid_probe,
        usb_attached_fn: Optional[Callable[[], bool]] = None,
        ime_config: Optional[ImeConfig] = None,
        sleep_fn: Callable[[float], None] = time.sleep,
        clock: Callable[[], float] = time.monotonic,
        touch_ref_width: int = 1920,
        touch_ref_height: int = 1080,
    ) -> None:
        self._lock = threading.RLock()
        self.dry_run = bool(dry_run)
        self._usb_probe_fn = usb_probe_fn
        # 若调用方自定义了 usb_probe_fn 但未指定 usb_attached_fn，则跟随 usb_probe_fn 保持单测兼容
        if usb_attached_fn is not None:
            self._usb_attached_fn: Callable[[], bool] = usb_attached_fn
        elif usb_probe_fn is default_usb_hid_probe:
            self._usb_attached_fn = default_usb_udc_attached
        else:
            self._usb_attached_fn = usb_probe_fn
        self._sleep_fn = sleep_fn
        self._clock = clock
        self.touch_ref_width = int(touch_ref_width)
        self.touch_ref_height = int(touch_ref_height)
        if hid_bridge is not None:
            self.hid = hid_bridge
        elif self.dry_run:
            self.hid = HidBridge(RecordingTransport(), dry_run=True)
        else:
            # 无 USB 时默认先使用抓包层防打开失败崩溃，真机 USB 就绪时调用方也可传入 Maix/DevHidg 桥接
            self.hid = HidBridge(RecordingTransport(), dry_run=True) if not self._safe_usb_ok() else HidBridge(dry_run=False)
        self.shake = shake_detector or ShakeDetector(acc_delta_threshold_g=1.15, gyro_threshold_rad=6.0, min_peaks=2)
        self.ime_config = ime_config or ImeConfig()
        self.abort_event = threading.Event()

        self._state = DeckState.IDLE
        self._mode = DeckMode.TABLE_OCR
        self._result: Any = None
        self._status_message = "待机：按扫描或点 Demo 样例"
        self._audit_events: List[Dict[str, Any]] = []
        self._active_inject_dry_run = self.dry_run
        self._last_inject_dry_run = self.dry_run
        self._undo_sent_this_inject = False

    def _safe_usb_ok(self) -> bool:
        try:
            return bool(self._usb_probe_fn())
        except Exception:
            return False

    def _safe_usb_attached(self) -> bool:
        try:
            return bool(self._usb_attached_fn())
        except Exception:
            return False

    def _log_event(self, event: str, detail: str = "") -> None:
        entry = {"ts": round(time.time(), 3), "event": event, "state": self._state.value, "detail": detail[:160]}
        self._audit_events.append(entry)
        if len(self._audit_events) > 40:
            self._audit_events = self._audit_events[-40:]

    @property
    def state(self) -> DeckState:
        with self._lock:
            return self._state

    @property
    def mode(self) -> DeckMode:
        with self._lock:
            return self._mode

    @property
    def result(self) -> Any:
        with self._lock:
            return self._result

    def set_mode(self, mode: DeckMode) -> DeckMode:
        with self._lock:
            self._mode = mode
            self._result = None
            self._state = DeckState.IDLE
            self.abort_event.clear()
            self._status_message = f"已切换至 {mode.label}"
            self._log_event("mode_change", mode.value)
            return self._mode

    def begin_scan(self, mode: Optional[DeckMode] = None) -> None:
        with self._lock:
            if mode is not None:
                self._mode = mode
            self.abort_event.clear()
            self._state = DeckState.SCANNING
            self._status_message = f"正在识别（{self._mode.label}）..."
            self._log_event("scan_start", self._mode.value)

    def submit_result(self, result: Any, mode: Optional[DeckMode] = None) -> ReviewSnapshot:
        """将模型输出送入 `REVIEW` 审单态（绝不自动武装或自动注入！）。"""
        with self._lock:
            if mode is not None:
                self._mode = mode
            self._result = result
            self._state = DeckState.REVIEW
            self.abort_event.clear()
            self.shake.reset()
            tag = " [DEMO]" if getattr(result, "is_demo", False) else ""
            self._status_message = f"待审单{tag}：请核对后按确认武装"
            self._log_event("review_enter", self._mode.value)
            return self.snapshot()

    def load_demo(self, mode: Optional[DeckMode] = None) -> ReviewSnapshot:
        target_mode = mode if mode is not None else self.mode
        return self.submit_result(build_demo_result(target_mode), mode=target_mode)

    def set_error(self, message: str) -> None:
        with self._lock:
            self._state = DeckState.ERROR
            self._status_message = message[:120]
            self._log_event("error", message)

    def edit_field(self, key_or_index: str | int, value: Any) -> Dict[str, Any]:
        """口头审单/接口编辑：修改表格字段、切换 KVM 命令启用状态或选定 Lumi 目标。

        任何修改若此前处于 `ARMED`，一律自动退回 `REVIEW`，强制改后重新确认！
        """
        with self._lock:
            if self._result is None:
                return {"ok": False, "error": "no_review_item"}
            was_armed = self._state == DeckState.ARMED

            if isinstance(self._result, TableExtractionResult):
                old_val, field_key = self._result.update_field(key_or_index, str(value))
                self._state = DeckState.REVIEW
                msg = f"已改字段 {field_key}: {old_val} -> {value}"
                if was_armed:
                    msg += "（已退回待审）"
                self._status_message = msg
                self._log_event("edit_field", msg)
                return {"ok": True, "field": field_key, "old_value": old_val, "new_value": str(value), "re_review": True}

            if isinstance(self._result, KvmAuditReport):
                if isinstance(key_or_index, bool):
                    return {"ok": False, "error": f"invalid_command_index:{key_or_index}"}
                idx = int(key_or_index) if isinstance(key_or_index, int) or str(key_or_index).isdigit() else -1
                if not (0 <= idx < len(self._result.commands)):
                    return {"ok": False, "error": f"invalid_command_index:{key_or_index}"}
                target = self._result.commands[idx]
                if isinstance(value, bool):
                    if target.blocked and value:
                        return {"ok": False, "error": "cannot_enable_blocked_command", "reason": target.block_reason}
                    from dataclasses import replace

                    self._result.commands[idx] = replace(target, enabled=value)
                    self._state = DeckState.REVIEW
                    self._status_message = f"命令#{idx + 1} 已{'启用' if value else '跳过'}（待重审）"
                    self._log_event("edit_kvm_toggle", f"idx={idx},enabled={value}")
                    return {"ok": True, "index": idx, "enabled": value, "re_review": True}
                # 修改命令文本时必须重新走安全审计！
                new_cmd = audit_kvm_command(str(value), target.reason)
                self._result.commands[idx] = new_cmd
                self._state = DeckState.REVIEW
                self._status_message = f"命令#{idx + 1} 已更新并重审（{new_cmd.risk}）"
                self._log_event("edit_kvm_cmd", f"idx={idx},risk={new_cmd.risk}")
                return {"ok": True, "index": idx, "risk": new_cmd.risk, "blocked": new_cmd.blocked, "re_review": True}

            if isinstance(self._result, LumiTouchResult):
                k_str = str(key_or_index).strip().lower()
                if k_str in ("selected_index", "index", "target"):
                    if isinstance(value, bool):
                        return {"ok": False, "error": f"invalid_target_index:{value}"}
                    idx = int(value)
                    if not (0 <= idx < len(self._result.targets)):
                        return {"ok": False, "error": f"invalid_target_index:{idx}"}
                    self._result.selected_index = idx
                    self._state = DeckState.REVIEW
                    self._status_message = f"已切换触控目标 #{idx + 1}"
                    self._log_event("edit_touch_select", f"idx={idx}")
                    return {"ok": True, "selected_index": idx, "re_review": True}
                return {"ok": False, "error": f"unsupported_touch_edit:{key_or_index}"}

            return {"ok": False, "error": "unsupported_result_type"}

    def arm(self) -> Dict[str, Any]:
        """用户按侧面 `Func` 键或点大绿确认按钮武装物理注入（对已武装态幂等）。"""
        with self._lock:
            if self._state == DeckState.ARMED and self._result is not None:
                usb_ok = self._safe_usb_ok()
                return {
                    "ok": True,
                    "state": self._state.value,
                    "already_armed": True,
                    "usb_connected": usb_ok,
                    "dry_run": self.dry_run,
                }
            if self._state not in (DeckState.REVIEW, DeckState.DONE):
                return {"ok": False, "error": f"cannot_arm_from_{self._state.value}"}
            if self._result is None:
                return {"ok": False, "error": "no_review_item"}
            self.abort_event.clear()
            self.shake.reset()
            self._state = DeckState.ARMED
            usb_ok = self._safe_usb_ok()
            if self.dry_run or not usb_ok:
                self._status_message = "已武装 [安全演练]：无USB/Dry-Run仅记录"
            else:
                self._status_message = "已武装！再次确认立即注入（摇晃急停）"
            self._log_event("armed", f"usb={usb_ok},dry={self.dry_run}")
            return {"ok": True, "state": self._state.value, "usb_connected": usb_ok, "dry_run": self.dry_run}

    def disarm(self) -> None:
        with self._lock:
            if self._state == DeckState.ARMED:
                self._state = DeckState.REVIEW
                self._status_message = "已解除武装，回到待审"
                self._log_event("disarmed", "")

    def toggle_auto_shift(self) -> bool:
        with self._lock:
            self.ime_config.auto_shift_before_ascii = not self.ime_config.auto_shift_before_ascii
            state_txt = "开" if self.ime_config.auto_shift_before_ascii else "关"
            self._status_message = f"IME Shift 切英文：{state_txt}"
            self._log_event("ime_toggle", f"auto_shift={self.ime_config.auto_shift_before_ascii}")
            return self.ime_config.auto_shift_before_ascii

    def feed_imu(self, acc: Tuple[float, float, float], gyro: Tuple[float, float, float], timestamp: Optional[float] = None) -> bool:
        """持续喂入 IMU 样本；若在武装/注入期间检测到甩机峰值立即触发急停撤销。"""
        ts = self._clock() if timestamp is None else float(timestamp)
        triggered = False
        should_undo = False
        in_dry_run = self.dry_run
        with self._lock:
            if self._state not in (DeckState.ARMED, DeckState.INJECTING):
                return False
            if self.shake.update(acc, gyro, ts):
                triggered = True
                in_dry_run = self._active_inject_dry_run
                should_undo = (self._state == DeckState.INJECTING) and (not in_dry_run)
                self.abort_event.set()
                self._state = DeckState.ABORTED
                self._status_message = "甩机急停[演练]" if in_dry_run else "甩机急停！已中止并发送撤销"
                self._log_event("shake_abort", f"undo={should_undo},dry={in_dry_run}")
        if should_undo:
            with self._lock:
                if self._undo_sent_this_inject:
                    should_undo = False
                else:
                    self._undo_sent_this_inject = True
        if should_undo:
            self._send_undo_safe(undo_count=3, dry_override=in_dry_run)
        return triggered

    def abort(self, *, send_undo: Optional[bool] = None, reason: str = "manual_abort") -> Dict[str, Any]:
        """外部按钮 / O5 工具触发急停，按需发送 `Esc` + `Ctrl+Z` 撤销。"""
        with self._lock:
            prev_state = self._state
            self.abort_event.set()
            self._state = DeckState.ABORTED
            last_was_dry = self._active_inject_dry_run if prev_state == DeckState.INJECTING else self._last_inject_dry_run
            if send_undo is None:
                do_undo = (prev_state in (DeckState.INJECTING, DeckState.DONE)) and (not last_was_dry)
            else:
                do_undo = bool(send_undo) and (not self.dry_run) and (not last_was_dry)
            self._status_message = "已急停撤销（Esc + Ctrl+Z）" if do_undo else "已急停并取消武装"
            self._log_event("abort", f"reason={reason},undo={do_undo},prev={prev_state.value},dry={last_was_dry}")

        undo_frames = 0
        if do_undo:
            undo_frames = self._send_undo_safe(undo_count=3, dry_override=last_was_dry)
        return {
            "ok": True,
            "state": DeckState.ABORTED.value,
            "reason": reason,
            "undo_sent": do_undo and undo_frames > 0,
            "undo_frames": undo_frames,
        }

    def _send_undo_safe(self, *, undo_count: int = 3, dry_override: Optional[bool] = None) -> int:
        is_dry = self.dry_run if dry_override is None else (self.dry_run or bool(dry_override))
        if is_dry or not self._safe_usb_ok():
            return 0
        try:
            return self.hid.emergency_undo(undo_count=undo_count, sleep_fn=self._sleep_fn)
        except Exception as exc:
            with self._lock:
                self._log_event("undo_error", str(exc))
            return 0

    def _build_shift_tap_frames(self) -> List[HidFrame]:
        return [
            HidFrame("keyboard", encode_keyboard_report(MOD_LSHIFT, ()), delay_sec=0.025),
            HidFrame("keyboard", encode_keyboard_report(MOD_NONE, ()), delay_sec=max(0.01, self.ime_config.shift_settle_sec)),
        ]

    def _play_frames_interruptible(self, frames: List[HidFrame], *, transport: Any = None) -> Tuple[int, bool]:
        """逐帧播放 HID 报告，每帧前检查 `abort_event` 实现毫秒级物理急停。"""
        active_transport = self.hid.transport if transport is None else transport
        sent = 0
        for frame in frames:
            if self.abort_event.is_set():
                return sent, True
            if frame.device == "keyboard":
                active_transport.write_keyboard(frame.report)
            elif frame.device == "touchpad":
                active_transport.write_touchpad(frame.report)
            sent += 1
            if frame.delay_sec > 0 and self._sleep_fn is not None:
                self._sleep_fn(frame.delay_sec)
        return sent, self.abort_event.is_set()

    def smart_type_text(self, text: str, *, press_enter: bool = False, transport: Any = None) -> Dict[str, Any]:
        """双通道智能打字：ASCII 直敲（可选 Shift 防 IME） / 中文 Base64 剪贴板粘贴。"""
        channel_code, channel_label = detect_injection_channel(text)
        if channel_code == "noop":
            return {"ok": True, "channel": "noop", "channel_label": channel_label, "frames_sent": 0, "aborted": False, "ime_shift_sent": False}

        frames: List[HidFrame] = []
        ime_shift_sent = False
        if channel_code == "ascii":
            if self.ime_config.auto_shift_before_ascii:
                frames.extend(self._build_shift_tap_frames())
                ime_shift_sent = True
            frames.extend(build_ascii_injection_reports(text, press_enter=press_enter))
        else:
            if self.ime_config.auto_shift_before_unicode:
                frames.extend(self._build_shift_tap_frames())
                ime_shift_sent = True
            frames.extend(build_unicode_injection_reports(text, press_enter=press_enter))

        sent, aborted = self._play_frames_interruptible(frames, transport=transport)
        return {
            "ok": not aborted,
            "channel": channel_code,
            "channel_label": channel_label,
            "frames_sent": sent,
            "aborted": aborted,
            "ime_shift_sent": ime_shift_sent,
        }

    def inject(self, *, force_dry_run: bool = False) -> Dict[str, Any]:
        """执行物理注入（必须已处于 `ARMED` 状态，绝不允许跳过审单盲打！）。"""
        with self._lock:
            if self._state != DeckState.ARMED:
                return {"ok": False, "error": "not_armed", "state": self._state.value}
            if self._result is None:
                return {"ok": False, "error": "no_review_item"}
            usb_ok = self._safe_usb_ok()
            usb_attached = usb_ok and self._safe_usb_attached()
            effective_dry_run = self.dry_run or force_dry_run or not usb_ok or not usb_attached
            result_obj = self._result
            self._state = DeckState.INJECTING
            self._active_inject_dry_run = effective_dry_run
            self._last_inject_dry_run = effective_dry_run
            self._undo_sent_this_inject = False
            if self.dry_run or force_dry_run or not usb_ok:
                self._status_message = "正在注入 [演练]"
            elif not usb_attached:
                self._status_message = "未连PC数据线 [安全演练]"
            else:
                self._status_message = "正在物理注入（摇晃急停）"
            self._log_event("inject_start", f"mode={self._mode.value},dry={effective_dry_run},attached={usb_attached}")

        # 演练/无 USB 时使用局部独立 RecordingTransport 传参，绝不篡改 self.hid（消除多线程竞态）
        active_transport = RecordingTransport() if effective_dry_run else self.hid.transport

        skipped_blocked: List[str] = []
        aborted = False
        frames_sent = 0
        channel_used = "noop"
        ime_shift_sent = False

        try:
            if isinstance(result_obj, TableExtractionResult):
                tsv = result_obj.to_tsv(sanitize_formulas=self.ime_config.sanitize_formulas)
                if not tsv:
                    with self._lock:
                        self._state = DeckState.REVIEW
                        self._status_message = "待注入表格为空，已退回待审"
                        self._active_inject_dry_run = self.dry_run
                    return {"ok": False, "error": "empty_payload", "frames_sent": 0, "state": DeckState.REVIEW.value}
                step = self.smart_type_text(tsv, press_enter=self.ime_config.press_enter_after_text, transport=active_transport)
                channel_used = step["channel"]
                frames_sent = step["frames_sent"]
                aborted = bool(step["aborted"])
                ime_shift_sent = bool(step["ime_shift_sent"])

            elif isinstance(result_obj, KvmAuditReport):
                channels = set()
                for cmd_obj in result_obj.commands:
                    if cmd_obj.blocked:
                        skipped_blocked.append(cmd_obj.cmd)
                        continue
                    if not cmd_obj.enabled:
                        continue
                    if self.abort_event.is_set():
                        aborted = True
                        break
                    step = self.smart_type_text(cmd_obj.cmd, press_enter=True, transport=active_transport)
                    channels.add(step["channel"])
                    frames_sent += step["frames_sent"]
                    ime_shift_sent = ime_shift_sent or bool(step["ime_shift_sent"])
                    if step["aborted"]:
                        aborted = True
                        break
                channel_used = "+".join(sorted(channels)) if channels else "noop"

            elif isinstance(result_obj, LumiTouchResult):
                target = result_obj.selected_target
                if target is None:
                    with self._lock:
                        self._state = DeckState.ERROR
                        self._status_message = "无有效触控目标"
                        self._active_inject_dry_run = self.dry_run
                    return {"ok": False, "error": "no_touch_target", "frames_sent": 0}
                channel_used = "touchpad_abs"
                px = target.nx * self.touch_ref_width
                py = target.ny * self.touch_ref_height
                w, h = self.touch_ref_width, self.touch_ref_height
                frames: List[HidFrame] = [
                    HidFrame("touchpad", encode_touchpad_report(BTN_NONE, px, py, width=w, height=h), delay_sec=0.015)
                ]
                if target.action == "click":
                    frames.append(HidFrame("touchpad", encode_touchpad_report(BTN_LEFT, px, py, width=w, height=h), delay_sec=0.03))
                    frames.append(HidFrame("touchpad", encode_touchpad_report(BTN_NONE, px, py, width=w, height=h), delay_sec=0.015))
                elif target.action == "right_click":
                    frames.append(HidFrame("touchpad", encode_touchpad_report(BTN_RIGHT, px, py, width=w, height=h), delay_sec=0.03))
                    frames.append(HidFrame("touchpad", encode_touchpad_report(BTN_NONE, px, py, width=w, height=h), delay_sec=0.015))
                elif target.action == "double_click":
                    for _ in range(2):
                        frames.append(HidFrame("touchpad", encode_touchpad_report(BTN_LEFT, px, py, width=w, height=h), delay_sec=0.025))
                        frames.append(HidFrame("touchpad", encode_touchpad_report(BTN_NONE, px, py, width=w, height=h), delay_sec=0.035))
                elif target.action == "scroll":
                    wheel_val = target.wheel if target.wheel != 0 else -3
                    frames.append(HidFrame("touchpad", encode_touchpad_report(BTN_NONE, px, py, width=w, height=h, wheel=wheel_val), delay_sec=0.03))
                frames_sent, aborted = self._play_frames_interruptible(frames, transport=active_transport)
            else:
                with self._lock:
                    self._active_inject_dry_run = self.dry_run
                return {"ok": False, "error": "unsupported_result_type", "frames_sent": 0}
        except OSError as exc:
            with self._lock:
                self._state = DeckState.ERROR
                self._active_inject_dry_run = self.dry_run
                self._status_message = f"USB HID 写入失败: {type(exc).__name__}"
                self._log_event("inject_oserror", str(exc))
            return {"ok": False, "error": f"hid_write_failed:{type(exc).__name__}", "frames_sent": frames_sent, "state": DeckState.ERROR.value}

        if aborted:
            undo_frames = 0
            need_undo = False
            if not effective_dry_run:
                with self._lock:
                    if not self._undo_sent_this_inject:
                        self._undo_sent_this_inject = True
                        need_undo = True
                if need_undo:
                    undo_frames = self._send_undo_safe(undo_count=3, dry_override=effective_dry_run)
            with self._lock:
                self._state = DeckState.ABORTED
                self._active_inject_dry_run = self.dry_run
                self._status_message = "注入中途急停[演练]" if effective_dry_run else "注入中途急停，已发送撤销"
                self._log_event("inject_aborted", f"frames={frames_sent},dry={effective_dry_run}")
            return {
                "ok": False,
                "aborted": True,
                "state": DeckState.ABORTED.value,
                "channel": channel_used,
                "frames_sent": frames_sent,
                "skipped_blocked": skipped_blocked,
                "dry_run": effective_dry_run,
                "undo_sent": (not effective_dry_run) and (self._undo_sent_this_inject or undo_frames > 0),
            }

        with self._lock:
            self._state = DeckState.DONE
            self._active_inject_dry_run = self.dry_run
            note = "（演练模式，未触碰真机）" if effective_dry_run else "（已写入 USB HID）"
            self._status_message = f"注入完成{note}"
            self._log_event("inject_done", f"channel={channel_used},frames={frames_sent},blocked={len(skipped_blocked)}")
        return {
            "ok": True,
            "aborted": False,
            "state": DeckState.DONE.value,
            "channel": channel_used,
            "frames_sent": frames_sent,
            "ime_shift_sent": ime_shift_sent,
            "skipped_blocked": skipped_blocked,
            "dry_run": effective_dry_run,
            "usb_connected": usb_ok,
        }

    def snapshot(self) -> ReviewSnapshot:
        """生成面向 UI 与 HTTP 接口的统一摘要快照。"""
        with self._lock:
            usb_ok = self._safe_usb_ok()
            usb_attached = usb_ok and self._safe_usb_attached()
            res = self._result
            title = f"PineDeck · {self._mode.label}"
            lines: List[str] = []
            channel_code = "noop"
            channel_label = "未就绪"
            payload_preview = ""
            blocked_count = 0
            selected_target: Optional[TouchTarget] = None
            is_demo = bool(getattr(res, "is_demo", False)) if res is not None else False

            if isinstance(res, TableExtractionResult):
                title = res.title
                payload_preview = res.to_tsv(sanitize_formulas=self.ime_config.sanitize_formulas)
                channel_code, channel_label = detect_injection_channel(payload_preview)
                for f in res.fields[:6]:
                    warn = " [!]" if f.formula_risk else ""
                    lines.append(f"{f.key}: {f.value}{warn}")
                if not lines and res.headers:
                    lines.append(" | ".join(res.headers[:4]))
            elif isinstance(res, KvmAuditReport):
                title = f"错误: {res.error_code}"
                lines.append(res.summary)
                enabled_cmds = [c.cmd for c in res.commands if c.enabled and not c.blocked]
                blocked_count = sum(1 for c in res.commands if c.blocked)
                payload_preview = "\n".join(enabled_cmds)
                channel_code, channel_label = detect_injection_channel(payload_preview)
                for idx, c in enumerate(res.commands[:5]):
                    tag = "[拦]" if c.blocked else ("[警]" if c.risk == "caution" else "[安]")
                    if not c.enabled and not c.blocked:
                        tag = "[跳]"
                    lines.append(f"{idx + 1}.{tag} {c.cmd}")
            elif isinstance(res, LumiTouchResult):
                title = res.screen_summary
                selected_target = res.selected_target
                channel_code = "touchpad_abs"
                channel_label = "绝对触摸板 HID"
                for idx, t in enumerate(res.targets[:5]):
                    mark = "▶" if idx == res.selected_index else " "
                    lines.append(f"{mark}{idx + 1}. {t.label} ({t.nx:.2f},{t.ny:.2f})")
            else:
                lines.append("对准纸单/报错屏/桌面点击扫描")
                lines.append("或点 Demo 样例直接体验审单流")

            if channel_code == "ascii":
                ime_hint = "Shift切英文:开" if self.ime_config.auto_shift_before_ascii else "请确认英文输入法"
            elif channel_code == "unicode_ps_b64":
                ime_hint = (
                    "Win+R前Shift切英文:开"
                    if self.ime_config.auto_shift_before_unicode
                    else "正文剪贴板免干扰;Win+R需英文IME"
                )
            elif channel_code == "touchpad_abs":
                ime_hint = "归一化坐标绝对映射"
            else:
                ime_hint = "待加载内容"

            return ReviewSnapshot(
                state=self._state,
                mode=self._mode,
                title=title,
                summary_lines=lines,
                channel_code=channel_code,
                channel_label=channel_label,
                ime_hint=ime_hint,
                usb_connected=usb_ok,
                dry_run=self.dry_run or not usb_ok,
                armed=(self._state == DeckState.ARMED),
                is_demo=is_demo,
                status_message=self._status_message,
                payload_preview=payload_preview,
                blocked_count=blocked_count,
                selected_target=selected_target,
                audit_events=list(self._audit_events[-10:]),
                usb_attached=usb_attached,
            )
