"""PineLink 免驱 HID 备用引擎（USB Gadget + 蓝牙 5.4 BLE 探针）与双引擎智能路由器。

设计目标：
- 即使安卓手机未开启无线调试 / 未装 ADB 工具，也可通过 USB-C OTG 免驱 HID
  执行返桌面、返回、切换应用、蓝牙/USB 快门、刷短视频滑动、媒体切歌与 ASCII 文本输入。
- 蓝牙 5.4 `BleHidStatusProbe` 非阻塞探测板端 `hci0` / `bluetoothctl` 状态；
  若板端缺少 `dbus` / `bleak` / HID Profile 能力，则优雅报告降级提示，绝不崩溃。
"""

from __future__ import annotations

import re
import shutil
import subprocess
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any, Callable, Dict, List, Optional, Tuple

from pinecore.hid_bridge import (
    ASCII_KEYMAP,
    BTN_LEFT,
    BTN_NONE,
    DevHidgTransport,
    HidBridge,
    HidFrame,
    KEY_DOWN,
    KEY_ENTER,
    KEY_ESC,
    KEY_LEFT,
    KEY_RIGHT,
    KEY_SPACE,
    KEY_TAB,
    KEY_UP,
    MOD_LALT,
    MOD_LGUI,
    MOD_NONE,
    MaixHidTransport,
    RecordingTransport,
    encode_touchpad_report,
)

if __package__:
    from .adb_engine import (
        KEYCODE_BACK,
        KEYCODE_CAMERA,
        KEYCODE_HOME,
        KEYCODE_MEDIA_NEXT,
        KEYCODE_MEDIA_PLAY_PAUSE,
        KEYCODE_MEDIA_PREVIOUS,
        KEYCODE_VOLUME_DOWN,
        KEYCODE_VOLUME_UP,
        WirelessAdbEngine,
    )
    from .voice_planner import PhoneActionStep
else:  # pragma: no cover - MaixApp 独立脚本启动路径
    from adb_engine import (  # type: ignore
        KEYCODE_BACK,
        KEYCODE_CAMERA,
        KEYCODE_HOME,
        KEYCODE_MEDIA_NEXT,
        KEYCODE_MEDIA_PLAY_PAUSE,
        KEYCODE_MEDIA_PREVIOUS,
        KEYCODE_VOLUME_DOWN,
        KEYCODE_VOLUME_UP,
        WirelessAdbEngine,
    )
    from voice_planner import PhoneActionStep  # type: ignore

ENGINE_MODES = ("auto", "adb", "hid")
VIRTUAL_SCREEN_SPAN = 1000.0

_MAC_RE = re.compile(r"([0-9A-Fa-f]{2}:){5}[0-9A-Fa-f]{2}")
_PAIRED_LINE_RE = re.compile(r"^Device\s+((?:[0-9A-Fa-f]{2}:){5}[0-9A-Fa-f]{2})\s*(.*)$")


def probe_usb_udc_attached(udc_root: str | Path = "/sys/class/udc") -> bool:
    """检查 Linux USB Gadget UDC 是否已被手机/电脑枚举为 `configured`。"""
    root = Path(udc_root)
    if not root.is_dir():
        return False
    try:
        for entry in root.iterdir():
            state_file = entry / "state"
            if state_file.is_file():
                state = state_file.read_text(encoding="utf-8", errors="ignore").strip().lower()
                if state == "configured":
                    return True
    except OSError:
        return False
    return False


@dataclass(frozen=True)
class BleProbeStatus:
    """板端蓝牙 5.4 状态与 HID Profile 探测快照。"""

    adapter_present: bool = False
    powered: bool = False
    mac_address: str = ""
    paired_devices: Tuple[str, ...] = field(default_factory=tuple)
    hid_profile_ready: bool = False
    detail: str = "未探测"


class BleHidStatusProbe:
    """只读非阻塞蓝牙 5.4 探针（绝不修改系统服务，缺工具时优雅降级）。"""

    def __init__(
        self,
        *,
        runner: Optional[Callable[..., Any]] = None,
        which_fn: Optional[Callable[[str], Optional[str]]] = None,
    ) -> None:
        self._runner = runner
        self._which_fn = which_fn or shutil.which

    def _run(self, argv: List[str], timeout: float = 2.5) -> Tuple[int, str]:
        if self._runner is not None:
            try:
                proc = self._runner(argv, timeout=timeout)
                return int(getattr(proc, "returncode", 1)), str(getattr(proc, "stdout", "") or "")
            except Exception:
                return 1, ""
        try:
            proc = subprocess.run(
                argv,
                capture_output=True,
                text=True,
                encoding="utf-8",
                errors="replace",
                timeout=timeout,
                check=False,
            )
            return proc.returncode, proc.stdout or ""
        except Exception:
            return 1, ""

    def probe(self) -> BleProbeStatus:
        btctl = self._which_fn("bluetoothctl")
        if not btctl:
            return BleProbeStatus(detail="无 bluetoothctl（BLE 降级）")

        rc_show, out_show = self._run([btctl, "show"])
        if rc_show != 0 or not out_show.strip():
            return BleProbeStatus(detail="蓝牙适配器未响应")

        mac_match = _MAC_RE.search(out_show)
        mac = mac_match.group(0).upper() if mac_match else ""
        powered = "powered: yes" in out_show.lower()

        paired: List[str] = []
        rc_dev, out_dev = self._run([btctl, "devices", "Paired"])
        if rc_dev != 0:
            rc_dev, out_dev = self._run([btctl, "paired-devices"])
        if rc_dev == 0 and out_dev:
            for line in out_dev.splitlines():
                m = _PAIRED_LINE_RE.match(line.strip())
                if m:
                    name = m.group(2).strip() or m.group(1).upper()
                    paired.append(name)

        # 检查是否存在 Python HID GATT / DBus 库，缺库时诚实降级为仅探针模式
        has_hid_lib = False
        try:
            import importlib.util

            has_hid_lib = bool(
                importlib.util.find_spec("dbus") or importlib.util.find_spec("bleak")
            )
        except Exception:
            has_hid_lib = False

        if not powered:
            detail = "BT 已关"
        elif has_hid_lib:
            detail = f"BT 就绪 · 已配对{len(paired)}"
        else:
            detail = f"BT 在线({len(paired)}) · HID 走 USB"

        return BleProbeStatus(
            adapter_present=True,
            powered=powered,
            mac_address=mac,
            paired_devices=tuple(paired),
            hid_profile_ready=powered and has_hid_lib,
            detail=detail,
        )


def _create_default_hid_bridge(dry_run: bool) -> HidBridge:
    if dry_run:
        return HidBridge(transport=RecordingTransport(), dry_run=True)
    try:
        return HidBridge(transport=MaixHidTransport(), dry_run=False)
    except Exception:
        return HidBridge(transport=DevHidgTransport(), dry_run=False)


class AndroidHidEngine:
    """将安卓快捷操作与触控手势映射为标准 8B 键盘 / 6B 触摸板 HID 报告。"""

    def __init__(self, bridge: Optional[HidBridge] = None, *, dry_run: bool = False) -> None:
        self.dry_run = bool(dry_run)
        self.bridge = bridge if bridge is not None else _create_default_hid_bridge(self.dry_run)
        self._sleep_fn = (lambda _t: None) if self.dry_run else None

    def _play_combo(self, modifiers: int, keycode: int) -> None:
        if self._sleep_fn is not None:
            self.bridge.tap_combo(modifiers, keycode, sleep_fn=self._sleep_fn)
        else:
            self.bridge.tap_combo(modifiers, keycode)

    def go_home(self) -> None:
        self._play_combo(MOD_LGUI, ASCII_KEYMAP["h"][1])

    def go_back(self) -> None:
        self._play_combo(MOD_NONE, KEY_ESC)

    def recent_apps(self) -> None:
        self._play_combo(MOD_LALT, KEY_TAB)

    def camera_shutter(self) -> None:
        self._play_combo(MOD_NONE, KEY_ENTER)

    def media_toggle(self) -> None:
        self._play_combo(MOD_NONE, KEY_SPACE)

    def media_next(self) -> None:
        self._play_combo(MOD_NONE, KEY_RIGHT)

    def media_prev(self) -> None:
        self._play_combo(MOD_NONE, KEY_LEFT)

    def volume_up(self) -> None:
        self._play_combo(MOD_NONE, KEY_UP)

    def volume_down(self) -> None:
        self._play_combo(MOD_NONE, KEY_DOWN)

    def input_ascii(self, text: str, *, press_enter: bool = False) -> str:
        if self._sleep_fn is not None:
            return self.bridge.inject_text(text, press_enter=press_enter, sleep_fn=self._sleep_fn)
        return self.bridge.inject_text(text, press_enter=press_enter)

    def tap_norm(self, nx: float, ny: float) -> None:
        px = max(0.0, min(1.0, float(nx))) * VIRTUAL_SCREEN_SPAN
        py = max(0.0, min(1.0, float(ny))) * VIRTUAL_SCREEN_SPAN
        if self._sleep_fn is not None:
            self.bridge.click_at(px, py, width=VIRTUAL_SCREEN_SPAN, height=VIRTUAL_SCREEN_SPAN, sleep_fn=self._sleep_fn)
        else:
            self.bridge.click_at(px, py, width=VIRTUAL_SCREEN_SPAN, height=VIRTUAL_SCREEN_SPAN)

    def swipe_norm(self, x1: float, y1: float, x2: float, y2: float, *, steps: int = 6) -> int:
        sx = max(0.0, min(1.0, float(x1))) * VIRTUAL_SCREEN_SPAN
        sy = max(0.0, min(1.0, float(y1))) * VIRTUAL_SCREEN_SPAN
        ex = max(0.0, min(1.0, float(x2))) * VIRTUAL_SCREEN_SPAN
        ey = max(0.0, min(1.0, float(y2))) * VIRTUAL_SCREEN_SPAN
        count = max(2, min(20, int(steps)))
        frames: List[HidFrame] = [
            HidFrame(
                "touchpad",
                encode_touchpad_report(BTN_NONE, sx, sy, width=VIRTUAL_SCREEN_SPAN, height=VIRTUAL_SCREEN_SPAN),
                delay_sec=0.01,
            ),
            HidFrame(
                "touchpad",
                encode_touchpad_report(BTN_LEFT, sx, sy, width=VIRTUAL_SCREEN_SPAN, height=VIRTUAL_SCREEN_SPAN),
                delay_sec=0.018,
            ),
        ]
        for idx in range(1, count + 1):
            t = idx / count
            cx = sx + (ex - sx) * t
            cy = sy + (ey - sy) * t
            frames.append(
                HidFrame(
                    "touchpad",
                    encode_touchpad_report(BTN_LEFT, cx, cy, width=VIRTUAL_SCREEN_SPAN, height=VIRTUAL_SCREEN_SPAN),
                    delay_sec=0.016,
                )
            )
        frames.append(
            HidFrame(
                "touchpad",
                encode_touchpad_report(BTN_NONE, ex, ey, width=VIRTUAL_SCREEN_SPAN, height=VIRTUAL_SCREEN_SPAN),
                delay_sec=0.012,
            )
        )
        if self._sleep_fn is not None:
            return self.bridge.play_frames(frames, sleep_fn=self._sleep_fn)
        return self.bridge.play_frames(frames)

    def emergency_stop_home(self) -> None:
        self.go_back()
        self.go_back()
        self.go_home()


class DualPhoneTransport:
    """无线 ADB 主引擎 + 免驱 HID 备用引擎双模智能路由器。"""

    def __init__(
        self,
        adb_engine: WirelessAdbEngine,
        hid_engine: AndroidHidEngine,
        *,
        ble_probe: Optional[BleHidStatusProbe] = None,
        mode: str = "auto",
        dry_run: bool = False,
        udc_probe_fn: Callable[[], bool] = probe_usb_udc_attached,
        backup_dir: str | Path = "/root/pinelink_photos",
    ) -> None:
        self.adb = adb_engine
        self.hid = hid_engine
        self.ble_probe = ble_probe or BleHidStatusProbe()
        self.mode = mode if mode in ENGINE_MODES else "auto"
        self.dry_run = bool(dry_run)
        self._udc_probe_fn = udc_probe_fn
        self.backup_dir = Path(backup_dir)
        self.ble_status = BleProbeStatus()
        self.last_channel = "idle"
        self.refresh_ble_status()

    def set_mode(self, mode: str) -> str:
        norm = str(mode or "auto").strip().lower()
        if norm not in ENGINE_MODES:
            raise ValueError(f"不支持的引擎模式: {mode!r}")
        self.mode = norm
        return self.mode

    def cycle_mode(self) -> str:
        idx = ENGINE_MODES.index(self.mode)
        self.mode = ENGINE_MODES[(idx + 1) % len(ENGINE_MODES)]
        return self.mode

    def refresh_ble_status(self) -> BleProbeStatus:
        try:
            self.ble_status = self.ble_probe.probe()
        except Exception:
            self.ble_status = BleProbeStatus(detail="BLE 探针不可用")
        return self.ble_status

    def usb_attached(self) -> bool:
        if self.dry_run:
            return True
        return bool(self._udc_probe_fn())

    def active_engine_label(self) -> Tuple[str, str]:
        """返回 `(顶栏短标签, 语义色key)`。"""
        if self.dry_run:
            return ("DRY演练", "warn")
        if self.mode == "hid":
            return ("HID已连", "ok") if self.usb_attached() else ("HID免驱", "warn")
        adb_st = self.adb.probe_status()
        if adb_st.connected:
            return ("ADB已连", "ok")
        if self.mode == "auto" and self.usb_attached():
            return ("HID降级", "accent")
        return ("无线待连", "warn")

    def _choose_channel(self, step: PhoneActionStep, *, force_dry: bool) -> str:
        if force_dry or self.dry_run:
            return "hid" if self.mode == "hid" else step.preferred_engine
        if self.mode == "hid":
            return "hid"
        adb_st = self.adb.probe_status()
        if self.mode == "adb":
            return "adb"
        if adb_st.connected:
            return "adb"
        return "hid"

    def execute_step(self, step: PhoneActionStep, *, force_dry_run: bool = False) -> Dict[str, Any]:
        eff_dry = force_dry_run or self.dry_run
        channel = self._choose_channel(step, force_dry=eff_dry)
        action = step.action
        params = step.params or {}

        if eff_dry:
            self.last_channel = f"{channel}_dry"
            return {
                "ok": True,
                "action": action,
                "channel": self.last_channel,
                "message": f"[演练:{channel.upper()}] {step.label}",
            }

        if channel == "adb":
            adb_res = self._exec_adb_action(action, params)
            if adb_res is not None:
                self.last_channel = "adb" if adb_res.get("ok") else "adb_err"
                return adb_res

        # 平滑降级至免驱 USB/BLE HID
        hid_res = self._exec_hid_action(action, params, label=step.label)
        self.last_channel = "hid" if hid_res.get("ok") else "hid_degraded"
        return hid_res

    def _exec_adb_action(self, action: str, params: Dict[str, Any]) -> Optional[Dict[str, Any]]:
        if action == "taobao_search":
            res = self.adb.open_taobao_search(str(params.get("query") or ""))
        elif action == "navigate":
            res = self.adb.open_navigation(str(params.get("destination") or ""))
        elif action == "insert_contact":
            res = self.adb.open_insert_contact(
                str(params.get("name") or ""),
                str(params.get("phone") or ""),
                company=str(params.get("company") or ""),
                email=str(params.get("email") or ""),
            )
        elif action == "send_sms":
            res = self.adb.open_sms_compose(
                str(params.get("recipient") or ""),
                str(params.get("body") or ""),
            )
        elif action == "dial_phone":
            res = self.adb.open_dialer(str(params.get("phone") or ""))
        elif action == "open_payment":
            res = self.adb.open_payment_code(str(params.get("provider") or "alipay"))
        elif action == "open_url":
            res = self.adb.start_intent_uri(str(params.get("url") or ""))
        elif action == "input_text":
            res = self.adb.input_text_safe(str(params.get("text") or ""))
        elif action == "tap_text":
            res = self.adb.tap_text(str(params.get("text") or ""))
        elif action == "go_home":
            res = self.adb.press_key(KEYCODE_HOME)
        elif action == "go_back":
            res = self.adb.press_key(KEYCODE_BACK)
        elif action == "media_toggle":
            res = self.adb.press_key(KEYCODE_MEDIA_PLAY_PAUSE)
        elif action == "media_next":
            res = self.adb.press_key(KEYCODE_MEDIA_NEXT)
        elif action == "media_prev":
            res = self.adb.press_key(KEYCODE_MEDIA_PREVIOUS)
        elif action == "volume_up":
            res = self.adb.press_key(KEYCODE_VOLUME_UP)
        elif action == "volume_down":
            res = self.adb.press_key(KEYCODE_VOLUME_DOWN)
        elif action == "camera_shutter":
            res = self.adb.press_key(KEYCODE_CAMERA)
        elif action == "swipe_up":
            res = self.adb.swipe(540, 1500, 540, 420, duration_ms=260)
        elif action == "swipe_down":
            res = self.adb.swipe(540, 420, 540, 1500, duration_ms=260)
        elif action == "backup_photos":
            sync = self.adb.backup_recent_photos(self.backup_dir, limit=int(params.get("limit") or 5))
            return {"ok": sync.ok, "action": action, "channel": "adb", "message": sync.message, "files": list(sync.files)}
        elif action == "push_photo":
            sync = self.adb.push_photo_to_phone(str(params.get("local_path") or ""), self.backup_dir)
            return {"ok": sync.ok, "action": action, "channel": "adb", "message": sync.message, "files": list(sync.files)}
        else:
            return None

        return {
            "ok": res.ok,
            "action": action,
            "channel": res.channel,
            "message": res.stdout if res.ok else (res.stderr or "ADB 执行失败"),
        }

    def _exec_hid_action(self, action: str, params: Dict[str, Any], *, label: str) -> Dict[str, Any]:
        if action == "go_home":
            self.hid.go_home()
        elif action == "go_back":
            self.hid.go_back()
        elif action == "media_toggle":
            self.hid.media_toggle()
        elif action == "media_next":
            self.hid.media_next()
        elif action == "media_prev":
            self.hid.media_prev()
        elif action == "volume_up":
            self.hid.volume_up()
        elif action == "volume_down":
            self.hid.volume_down()
        elif action == "camera_shutter":
            self.hid.camera_shutter()
        elif action == "swipe_up":
            self.hid.swipe_norm(0.5, 0.78, 0.5, 0.24)
        elif action == "swipe_down":
            self.hid.swipe_norm(0.5, 0.24, 0.5, 0.78)
        elif action == "input_text":
            txt = str(params.get("text") or "")
            if txt and all(ord(c) < 128 for c in txt):
                self.hid.input_ascii(txt, press_enter=False)
            else:
                return {
                    "ok": False,
                    "action": action,
                    "channel": "hid",
                    "degraded_hint": "中文直输需无线 ADB（或开启 ADBKeyboard）",
                    "message": "HID 仅支持 ASCII 键入",
                }
        else:
            return {
                "ok": False,
                "action": action,
                "channel": "hid",
                "degraded_hint": f"「{label}」需要无线 ADB 深链接，当前仅支持 HID 基础键鼠",
                "message": "需无线 ADB 深链接",
            }
        return {"ok": True, "action": action, "channel": "hid", "message": f"[HID] {label}"}

    def emergency_stop_home(self) -> Dict[str, Any]:
        """双通道急停回桌面。"""
        triggered: List[str] = []
        if self.dry_run:
            self.last_channel = "stop_dry"
            return {"ok": True, "channels": ["adb_dry", "hid_dry"], "message": "演练急停已回桌面"}

        if self.mode != "hid":
            st = self.adb.probe_status()
            if st.connected:
                self.adb.emergency_stop_home()
                triggered.append("adb")
        if self.mode != "adb" or self.usb_attached():
            try:
                self.hid.emergency_stop_home()
                triggered.append("hid")
            except Exception:
                pass
        self.last_channel = "+".join(triggered) if triggered else "local"
        return {
            "ok": True,
            "channels": triggered,
            "message": f"急停回桌面 ({self.last_channel})" if triggered else "已本地终止任务",
        }
