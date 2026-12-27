"""USB HID 8B 键盘 / 6B 触摸板编解码与双通道中文/ASCII 注入。

已核准固件协议（对照板端 `/opt/scripts/usb-gadget.sh:266-295` 描述符实锤）：
- 键盘 `hid.GS0`：固定 8 字节 `[mod, 0x00, k1, k2, k3, k4, k5, k6]`
  （固件原版 `report_length` 误写为 6，须由 `board_setup.py --fix-hid` 改为 8）。
- 触摸板 `hid.GS2`：固定 6 字节 `[btn, x_lo, x_hi, y_lo, y_hi, wheel]`
  按键位掩码：`0x01`=左键、`0x02`=右键、`0x04`=中键。
  注：MaixPy docstring 误将右键写作 `0x10`，实际 `hid.GS2` 描述符为 3-bit button
  （Usage Min 1 / Max 3），故右键确为 `0x02`（bit 1）。
"""

from __future__ import annotations

import base64
import time
from dataclasses import dataclass, field
from typing import Dict, List, Optional, Protocol, Sequence, Tuple

HID_KEYBOARD_REPORT_LEN = 8
HID_TOUCHPAD_REPORT_LEN = 6

# Modifier bitmask (HID Usage Page 0x07, E0-E7)
MOD_NONE = 0x00
MOD_LCTRL = 0x01
MOD_LSHIFT = 0x02
MOD_LALT = 0x04
MOD_LGUI = 0x08  # Windows / Command / Super
MOD_RCTRL = 0x10
MOD_RSHIFT = 0x20
MOD_RALT = 0x40
MOD_RGUI = 0x80

# Touchpad button bitmask（对照 usb-gadget.sh:293 实锤）
BTN_NONE = 0x00
BTN_LEFT = 0x01
BTN_RIGHT = 0x02
BTN_MIDDLE = 0x04
BTN_VALID_MASK = BTN_LEFT | BTN_RIGHT | BTN_MIDDLE

# 常用控制键 HID Usage ID
KEY_NONE = 0x00
KEY_ENTER = 0x28
KEY_ESC = 0x29
KEY_BACKSPACE = 0x2A
KEY_TAB = 0x2B
KEY_SPACE = 0x2C
KEY_DELETE = 0x4C
KEY_RIGHT = 0x4F
KEY_LEFT = 0x50
KEY_DOWN = 0x51
KEY_UP = 0x52
KEY_HOME = 0x4A
KEY_END = 0x4D
KEY_PAGEUP = 0x4B
KEY_PAGEDOWN = 0x4E

KEY_F1 = 0x3A
KEY_F2 = 0x3B
KEY_F3 = 0x3C
KEY_F4 = 0x3D
KEY_F5 = 0x3E
KEY_F6 = 0x3F
KEY_F7 = 0x40
KEY_F8 = 0x41
KEY_F9 = 0x42
KEY_F10 = 0x43
KEY_F11 = 0x44
KEY_F12 = 0x45

# ASCII 字符 -> (modifier, hid_keycode)
ASCII_KEYMAP: Dict[str, Tuple[int, int]] = {}

for _idx, _ch in enumerate("abcdefghijklmnopqrstuvwxyz"):
    _code = 0x04 + _idx
    ASCII_KEYMAP[_ch] = (MOD_NONE, _code)
    ASCII_KEYMAP[_ch.upper()] = (MOD_LSHIFT, _code)

for _ch, _code in (
    ("1", 0x1E), ("2", 0x1F), ("3", 0x20), ("4", 0x21), ("5", 0x22),
    ("6", 0x23), ("7", 0x24), ("8", 0x25), ("9", 0x26), ("0", 0x27),
):
    ASCII_KEYMAP[_ch] = (MOD_NONE, _code)

for _ch, _code in (
    ("!", 0x1E), ("@", 0x1F), ("#", 0x20), ("$", 0x21), ("%", 0x22),
    ("^", 0x23), ("&", 0x24), ("*", 0x25), ("(", 0x26), (")", 0x27),
):
    ASCII_KEYMAP[_ch] = (MOD_LSHIFT, _code)

ASCII_KEYMAP.update({
    "\n": (MOD_NONE, KEY_ENTER),
    "\t": (MOD_NONE, KEY_TAB),
    " ": (MOD_NONE, KEY_SPACE),
    "-": (MOD_NONE, 0x2D), "_": (MOD_LSHIFT, 0x2D),
    "=": (MOD_NONE, 0x2E), "+": (MOD_LSHIFT, 0x2E),
    "[": (MOD_NONE, 0x2F), "{": (MOD_LSHIFT, 0x2F),
    "]": (MOD_NONE, 0x30), "}": (MOD_LSHIFT, 0x30),
    "\\": (MOD_NONE, 0x31), "|": (MOD_LSHIFT, 0x31),
    ";": (MOD_NONE, 0x33), ":": (MOD_LSHIFT, 0x33),
    "'": (MOD_NONE, 0x34), '"': (MOD_LSHIFT, 0x34),
    "`": (MOD_NONE, 0x35), "~": (MOD_LSHIFT, 0x35),
    ",": (MOD_NONE, 0x36), "<": (MOD_LSHIFT, 0x36),
    ".": (MOD_NONE, 0x37), ">": (MOD_LSHIFT, 0x37),
    "/": (MOD_NONE, 0x38), "?": (MOD_LSHIFT, 0x38),
})

RUN_DIALOG_MAX_LEN = 245
MAX_PS_SINGLE_LINE_B64 = 1800

KEY_RELEASE_8B = [0, 0, 0, 0, 0, 0, 0, 0]


@dataclass(frozen=True)
class HidFrame:
    """带目标设备类型和帧后建议延时的 HID 报告帧。"""

    device: str  # "keyboard" | "touchpad"
    report: List[int]
    delay_sec: float = 0.012


class HidTransport(Protocol):
    def write_keyboard(self, report: Sequence[int]) -> None: ...
    def write_touchpad(self, report: Sequence[int]) -> None: ...


@dataclass
class RecordingTransport:
    """用于 PC 单测与 dry-run 调试的抓包传输层。"""

    keyboard_reports: List[List[int]] = field(default_factory=list)
    touchpad_reports: List[List[int]] = field(default_factory=list)

    def write_keyboard(self, report: Sequence[int]) -> None:
        buf = [int(b) for b in report]
        if len(buf) != HID_KEYBOARD_REPORT_LEN:
            raise ValueError(f"键盘报告必须为 8 字节，实际 {len(buf)}")
        self.keyboard_reports.append(buf)

    def write_touchpad(self, report: Sequence[int]) -> None:
        buf = [int(b) for b in report]
        if len(buf) != HID_TOUCHPAD_REPORT_LEN:
            raise ValueError(f"触摸板报告必须为 6 字节，实际 {len(buf)}")
        self.touchpad_reports.append(buf)


class MaixHidTransport:
    """松果真机 MaixPy `maix.hid.Hid` 传输层（懒打开）。"""

    def __init__(self) -> None:
        self._kb = None
        self._tp = None

    def _ensure_kb(self):
        if self._kb is None:
            from maix import hid  # type: ignore

            self._kb = hid.Hid(hid.DeviceType.DEVICE_KEYBOARD)
        return self._kb

    def _ensure_tp(self):
        if self._tp is None:
            from maix import hid  # type: ignore

            self._tp = hid.Hid(hid.DeviceType.DEVICE_TOUCHPAD)
        return self._tp

    def write_keyboard(self, report: Sequence[int]) -> None:
        buf = _validate_bytes(report, HID_KEYBOARD_REPORT_LEN, "keyboard")
        self._ensure_kb().write(buf)

    def write_touchpad(self, report: Sequence[int]) -> None:
        buf = _validate_bytes(report, HID_TOUCHPAD_REPORT_LEN, "touchpad")
        self._ensure_tp().write(buf)


def resolve_hidg_paths(
    configfs_root: str = "/etc/configfs/usb_gadget/g1/functions",
    sys_class_root: str = "/sys/class/hidg",
    dev_root: str = "/dev",
) -> Tuple[str, str]:
    """动态解析 `hid.GS0`（键盘）与 `hid.GS2`（触摸板）对应的真实 `/dev/hidg*` 节点。

    注：当 `maix_usb_hid_mouse=0`（未启用 `hid.GS1`）时，Linux configfs 顺序分配节点号，
    松果真机实测 `hid.GS0` -> `/dev/hidg0`、`hid.GS2` -> `/dev/hidg1`（而非 `/dev/hidg2`）。
    """
    from pathlib import Path

    devno_to_path: Dict[str, str] = {}
    cls_dir = Path(sys_class_root)
    if cls_dir.is_dir():
        for entry in sorted(cls_dir.iterdir()):
            dev_file = entry / "dev"
            if dev_file.is_file():
                try:
                    devno_to_path[dev_file.read_text(encoding="utf-8").strip()] = f"{dev_root.rstrip('/')}/{entry.name}"
                except OSError:
                    continue

    fn_dir = Path(configfs_root)
    def _lookup(fn_name: str, fallbacks: Tuple[str, ...]) -> str:
        dev_file = fn_dir / fn_name / "dev"
        if dev_file.is_file():
            try:
                devno = dev_file.read_text(encoding="utf-8").strip()
                if devno in devno_to_path:
                    return devno_to_path[devno]
            except OSError:
                pass
        for cand in fallbacks:
            if Path(cand).exists():
                return cand
        return fallbacks[0]

    kb = _lookup("hid.GS0", (f"{dev_root.rstrip('/')}/hidg0",))
    tp = _lookup("hid.GS2", (f"{dev_root.rstrip('/')}/hidg1", f"{dev_root.rstrip('/')}/hidg2"))
    return kb, tp


class DevHidgTransport:
    """直写 Linux USB Gadget 字符设备（动态解析 `hid.GS0`/`hid.GS2` -> `/dev/hidg*`）的兜底传输层。"""

    def __init__(self, kb_path: Optional[str] = None, tp_path: Optional[str] = None) -> None:
        if kb_path is None or tp_path is None:
            resolved_kb, resolved_tp = resolve_hidg_paths()
            kb_path = resolved_kb if kb_path is None else kb_path
            tp_path = resolved_tp if tp_path is None else tp_path
        self.kb_path = kb_path
        self.tp_path = tp_path
        self._kb_fd = None
        self._tp_fd = None

    def _write_cached(self, attr: str, path: str, data: bytes) -> None:
        fh = getattr(self, attr)
        if fh is None or fh.closed:
            fh = open(path, "wb", buffering=0)
            setattr(self, attr, fh)
        try:
            fh.write(data)
        except OSError:
            self.close()
            raise

    def write_keyboard(self, report: Sequence[int]) -> None:
        buf = bytes(_validate_bytes(report, HID_KEYBOARD_REPORT_LEN, "keyboard"))
        self._write_cached("_kb_fd", self.kb_path, buf)

    def write_touchpad(self, report: Sequence[int]) -> None:
        buf = bytes(_validate_bytes(report, HID_TOUCHPAD_REPORT_LEN, "touchpad"))
        self._write_cached("_tp_fd", self.tp_path, buf)

    def close(self) -> None:
        for attr in ("_kb_fd", "_tp_fd"):
            fh = getattr(self, attr)
            if fh is not None:
                try:
                    fh.close()
                finally:
                    setattr(self, attr, None)

    def __enter__(self) -> "DevHidgTransport":
        return self

    def __exit__(self, exc_type, exc, tb) -> None:
        self.close()


def _validate_bytes(data: Sequence[int], expected_len: int, label: str) -> List[int]:
    if len(data) != expected_len:
        raise ValueError(f"{label} HID 报告必须为 {expected_len} 字节，实际 {len(data)}")
    out: List[int] = []
    for v in data:
        iv = int(v)
        if not 0 <= iv <= 255:
            raise ValueError(f"{label} HID 字节越界: {iv}（必须 0..255）")
        out.append(iv)
    return out


def encode_keyboard_report(modifiers: int = MOD_NONE, keys: Sequence[int] = ()) -> List[int]:
    """编码固定 8 字节 HID 键盘报告 `[mod, 0, k1, k2, k3, k4, k5, k6]`。"""
    mod = int(modifiers)
    if not 0 <= mod <= 0xFF:
        raise ValueError(f"修饰位越界: {mod}")
    if len(keys) > 6:
        raise ValueError(f"标准 8B Boot 键盘报告最多同时携带 6 个按键，实际 {len(keys)}")
    slots = [0] * 6
    for idx, code in enumerate(keys):
        ic = int(code)
        if not 0 <= ic <= 0xFF:
            raise ValueError(f"按键 Usage ID 越界: {ic}")
        slots[idx] = ic
    return [mod, 0x00, *slots]


def decode_keyboard_report(report: Sequence[int]) -> Tuple[int, List[int]]:
    """解码 8 字节 HID 键盘报告，返回 `(modifiers, non_zero_keys)`。"""
    buf = _validate_bytes(report, HID_KEYBOARD_REPORT_LEN, "keyboard")
    if buf[1] != 0x00:
        raise ValueError(f"保留字节 report[1] 必须为 0x00，实际 {buf[1]:#x}")
    return buf[0], [k for k in buf[2:] if k != 0]


def map_abs_coord(value: float, span: float) -> int:
    """将屏幕像素坐标映射并钳位到触摸板绝对范围 `[1, 0x7FFF]`。"""
    if span <= 0:
        raise ValueError(f"坐标跨度必须为正数，实际 {span}")
    ratio = max(0.0, min(1.0, float(value) / float(span)))
    mapped = round(ratio * 0x7FFF)
    return max(1, min(0x7FFF, mapped))


def encode_touchpad_report(
    buttons: int = BTN_NONE,
    x: float = 0.0,
    y: float = 0.0,
    *,
    width: Optional[float] = None,
    height: Optional[float] = None,
    wheel: int = 0,
) -> List[int]:
    """编码固定 6 字节绝对触摸板报告 `[btn, x_lo, x_hi, y_lo, y_hi, wheel]`。

    - 若同时传入 `width` 与 `height`，`x, y` 按像素映射至 `[1, 0x7FFF]`；
    - 否则 `x, y` 视为已归一化至 `[0, 0x7FFF]` 的原始坐标（0 钳位为 1）。
    - `buttons` 位掩码：`BTN_LEFT=0x01`, `BTN_RIGHT=0x02`, `BTN_MIDDLE=0x04`。
    """
    btn = int(buttons)
    if btn & ~BTN_VALID_MASK:
        raise ValueError(f"非法触摸板按键掩码: {btn:#x}（允许组合 0x01/0x02/0x04）")
    if (width is None) != (height is None):
        raise ValueError("width 和 height 必须同时指定或同时省略")
    if width is not None and height is not None:
        xi = map_abs_coord(x, width)
        yi = map_abs_coord(y, height)
    else:
        xi = max(1, min(0x7FFF, round(float(x))))
        yi = max(1, min(0x7FFF, round(float(y))))

    wi = int(wheel)
    if not -127 <= wi <= 127:
        raise ValueError(f"滚轮值越界: {wi}（必须 -127..127）")
    wheel_byte = wi & 0xFF
    return [btn, xi & 0xFF, (xi >> 8) & 0xFF, yi & 0xFF, (yi >> 8) & 0xFF, wheel_byte]


def decode_touchpad_report(report: Sequence[int]) -> Tuple[int, int, int, int]:
    """解码 6 字节触摸板报告，返回 `(buttons, abs_x, abs_y, signed_wheel)`。"""
    buf = _validate_bytes(report, HID_TOUCHPAD_REPORT_LEN, "touchpad")
    btn = buf[0]
    abs_x = buf[1] | (buf[2] << 8)
    abs_y = buf[3] | (buf[4] << 8)
    wheel = buf[5] - 256 if buf[5] >= 128 else buf[5]
    return btn, abs_x, abs_y, wheel


def build_key_tap_frames(
    modifiers: int,
    keycode: int,
    *,
    hold_sec: float = 0.015,
    gap_sec: float = 0.012,
) -> List[HidFrame]:
    return [
        HidFrame("keyboard", encode_keyboard_report(modifiers, (keycode,)), delay_sec=hold_sec),
        HidFrame("keyboard", encode_keyboard_report(MOD_NONE, ()), delay_sec=gap_sec),
    ]


def build_ascii_injection_reports(
    text: str,
    *,
    key_delay_sec: float = 0.012,
    press_enter: bool = False,
) -> List[HidFrame]:
    """通道 1：将纯 ASCII 文本转换为 8B 键盘敲击帧序列。"""
    frames: List[HidFrame] = []
    for ch in text:
        if ch == "\r":
            continue
        if ch not in ASCII_KEYMAP:
            raise ValueError(f"ASCII 通道不支持字符 {ch!r}（U+{ord(ch):04X}），请改用 Unicode 双通道注入")
        mod, code = ASCII_KEYMAP[ch]
        frames.extend(build_key_tap_frames(mod, code, hold_sec=key_delay_sec, gap_sec=key_delay_sec))
    if press_enter:
        frames.extend(build_key_tap_frames(MOD_NONE, KEY_ENTER, hold_sec=key_delay_sec, gap_sec=key_delay_sec))
    return frames


def decode_ascii_injection_reports(frames: Sequence[HidFrame | Sequence[int]]) -> str:
    """将 8B 键盘报告帧序列反解回 ASCII 字符串（便于单元测试精确校验）。"""
    rev = {v: k for k, v in ASCII_KEYMAP.items()}
    chars: List[str] = []
    for item in frames:
        rep = item.report if isinstance(item, HidFrame) else item
        mod, keys = decode_keyboard_report(rep)
        if not keys:
            continue
        for code in keys:
            pair = (mod, code)
            if pair in rev:
                chars.append(rev[pair])
    return "".join(chars)


def build_powershell_clipboard_script(text: str, *, chunk_size: int = MAX_PS_SINGLE_LINE_B64) -> str:
    """生成无注入风险的纯 ASCII PowerShell 剪贴板写入脚本（UTF-8 Base64）。

    - 使用 `Set-Clipboard -Value (...)` 防止以 `-` 开头的文本被误解析为参数开关；
    - Base64 字符集仅含 `[A-Za-z0-9+/=]`，放在单引号中完全杜绝引号/换行/`$`/分号注入；
    - 若 Base64 超过 `chunk_size`，自动拆分为 `$b=''` 多段拼接，避免超长单行。
    """
    payload_b64 = base64.b64encode(text.encode("utf-8")).decode("ascii")
    size = max(128, int(chunk_size))
    if len(payload_b64) <= size:
        return (
            "Set-Clipboard -Value "
            f"([Text.Encoding]::UTF8.GetString([Convert]::FromBase64String('{payload_b64}')))"
        )
    parts = [payload_b64[i : i + size] for i in range(0, len(payload_b64), size)]
    stmts = ["$b=''"] + [f"$b+='{part}'" for part in parts]
    stmts.append("Set-Clipboard -Value ([Text.Encoding]::UTF8.GetString([Convert]::FromBase64String($b)))")
    return ";".join(stmts)


def build_powershell_clipboard_command(text: str) -> str:
    """生成紧凑纯 ASCII 的 PowerShell Base64 剪贴板指令（短文本可直投 Windows `Win+R`）。

    重要：Windows 10/11 `Win+R` 运行框存在约 259 字符硬编码截断上限！
    先前使用的 UTF-16LE `-EncodedCommand` 对单个汉字也会膨胀至 303 字符而必然失败；
    改用 `-NoP -W 1 -c "Set-Clipboard -Value (...FromBase64String(...))"` 可将长度缩减约 3 倍
    （`-W 1` 等价于 `ProcessWindowStyle::Hidden`）。
    长文本（返回值 > 245 字符）请通过 `build_unicode_injection_reports()` 自动走两段式通道。
    """
    ps_script = build_powershell_clipboard_script(text)
    return f'powershell -NoP -W 1 -c "{ps_script}"'


def build_unicode_injection_reports(
    text: str,
    *,
    key_delay_sec: float = 0.008,
    run_dialog_wait_sec: float = 0.50,
    ps_launch_wait_sec: float = 1.2,
    clipboard_wait_sec: float = 1.2,
    run_dialog_max_len: int = RUN_DIALOG_MAX_LEN,
    press_enter: bool = False,
) -> List[HidFrame]:
    """通道 2：通过 `Win+R` + PowerShell UTF-8 Base64 写剪贴板 + `Ctrl+V` 免驱注入中文/Unicode。

    自动规避 Windows `Win+R` 259 字符截断上限：
    - 短文本（命令长度 <= `run_dialog_max_len`，默认 245）：一步隐藏执行；
    - 长文本（命令长度 > `run_dialog_max_len`）：两段式启动前台 `powershell -NoP`
      （不可加 `-W 1`，否则窗口隐藏无法接收键入），在 PowerShell 窗口内执行并 `;exit` 自动关窗还原焦点。
    """
    if not isinstance(text, str) or text == "":
        return []
    cmd = build_powershell_clipboard_command(text)
    frames: List[HidFrame] = []
    # 打开 Windows 运行框
    frames.extend(build_key_tap_frames(MOD_LGUI, ASCII_KEYMAP["r"][1], hold_sec=0.04, gap_sec=run_dialog_wait_sec))

    if len(cmd) <= run_dialog_max_len:
        # 一步隐藏通道（保证不超过 Win+R 259 字符上限）
        frames.extend(build_ascii_injection_reports(cmd, key_delay_sec=key_delay_sec, press_enter=True))
        frames.append(HidFrame("keyboard", encode_keyboard_report(MOD_NONE, ()), delay_sec=clipboard_wait_sec))
    else:
        # 两段式长文本通道：Win+R 仅键入 15 字符启动前台 PowerShell
        frames.extend(build_ascii_injection_reports("powershell -NoP", key_delay_sec=key_delay_sec, press_enter=True))
        frames.append(HidFrame("keyboard", encode_keyboard_report(MOD_NONE, ()), delay_sec=ps_launch_wait_sec))
        payload_b64 = base64.b64encode(text.encode("utf-8")).decode("ascii")
        if len(payload_b64) <= MAX_PS_SINGLE_LINE_B64:
            ps_script = build_powershell_clipboard_script(text)
            frames.extend(build_ascii_injection_reports(f"{ps_script};exit", key_delay_sec=key_delay_sec, press_enter=True))
        else:
            # 超长文本逐行输入，避开终端单行缓冲限制
            frames.extend(build_ascii_injection_reports("$b=''", key_delay_sec=key_delay_sec, press_enter=True))
            for idx in range(0, len(payload_b64), MAX_PS_SINGLE_LINE_B64):
                chunk = payload_b64[idx : idx + MAX_PS_SINGLE_LINE_B64]
                frames.extend(
                    build_ascii_injection_reports(f"$b+='{chunk}'", key_delay_sec=key_delay_sec, press_enter=True)
                )
            finish_cmd = "Set-Clipboard -Value ([Text.Encoding]::UTF8.GetString([Convert]::FromBase64String($b)));exit"
            frames.extend(build_ascii_injection_reports(finish_cmd, key_delay_sec=key_delay_sec, press_enter=True))
        frames.append(HidFrame("keyboard", encode_keyboard_report(MOD_NONE, ()), delay_sec=clipboard_wait_sec))

    # Ctrl+V 粘贴到当前焦点窗口
    frames.extend(build_key_tap_frames(MOD_LCTRL, ASCII_KEYMAP["v"][1], hold_sec=0.04, gap_sec=0.06))
    if press_enter:
        frames.extend(build_key_tap_frames(MOD_NONE, KEY_ENTER, hold_sec=0.03, gap_sec=0.03))
    return frames


def build_emergency_undo_reports(undo_count: int = 3) -> List[HidFrame]:
    """甩机物理急停：发送 Esc 取消选中/弹窗，再连发 `Ctrl+Z` 撤销。"""
    count = max(1, min(10, int(undo_count)))
    frames: List[HidFrame] = []
    frames.extend(build_key_tap_frames(MOD_NONE, KEY_ESC, hold_sec=0.03, gap_sec=0.04))
    z_code = ASCII_KEYMAP["z"][1]
    for _ in range(count):
        frames.extend(build_key_tap_frames(MOD_LCTRL, z_code, hold_sec=0.03, gap_sec=0.04))
    return frames


def is_pure_ascii_typable(text: str) -> bool:
    return all((ch == "\r" or ch in ASCII_KEYMAP) for ch in text)


class HidBridge:
    """面向应用层的统一 HID 桥接器（支持双通道自动路由与绝对触摸板）。"""

    def __init__(self, transport: Optional[HidTransport] = None, *, dry_run: bool = False) -> None:
        if transport is not None:
            self.transport: HidTransport = transport
        elif dry_run:
            self.transport = RecordingTransport()
        else:
            self.transport = MaixHidTransport()

    def play_frames(self, frames: Sequence[HidFrame], *, sleep_fn=time.sleep) -> int:
        sent = 0
        for frame in frames:
            if frame.device == "keyboard":
                self.transport.write_keyboard(frame.report)
            elif frame.device == "touchpad":
                self.transport.write_touchpad(frame.report)
            else:
                raise ValueError(f"未知 HID 设备类型: {frame.device}")
            sent += 1
            if frame.delay_sec > 0 and sleep_fn is not None:
                sleep_fn(frame.delay_sec)
        return sent

    def inject_text(self, text: str, *, force_unicode: bool = False, press_enter: bool = False, sleep_fn=time.sleep) -> str:
        """双通道智能注入：纯 ASCII 走直打，含中文/符号自动走 Base64 剪贴板通道。"""
        if not text:
            return "noop"
        if not force_unicode and is_pure_ascii_typable(text):
            frames = build_ascii_injection_reports(text, press_enter=press_enter)
            self.play_frames(frames, sleep_fn=sleep_fn)
            return "ascii"
        frames = build_unicode_injection_reports(text, press_enter=press_enter)
        self.play_frames(frames, sleep_fn=sleep_fn)
        return "unicode_ps_b64"

    def tap_combo(self, modifiers: int, keycode: int, *, sleep_fn=time.sleep) -> None:
        self.play_frames(build_key_tap_frames(modifiers, keycode), sleep_fn=sleep_fn)

    def emergency_undo(self, *, undo_count: int = 3, sleep_fn=time.sleep) -> int:
        return self.play_frames(build_emergency_undo_reports(undo_count=undo_count), sleep_fn=sleep_fn)

    def move_pointer(self, x: float, y: float, *, width: float, height: float, buttons: int = BTN_NONE, wheel: int = 0) -> List[int]:
        rep = encode_touchpad_report(buttons, x, y, width=width, height=height, wheel=wheel)
        self.transport.write_touchpad(rep)
        return rep

    def click_at(
        self,
        x: float,
        y: float,
        *,
        width: float,
        height: float,
        button: int = BTN_LEFT,
        sleep_fn=time.sleep,
    ) -> None:
        frames = [
            HidFrame("touchpad", encode_touchpad_report(BTN_NONE, x, y, width=width, height=height), delay_sec=0.01),
            HidFrame("touchpad", encode_touchpad_report(button, x, y, width=width, height=height), delay_sec=0.025),
            HidFrame("touchpad", encode_touchpad_report(BTN_NONE, x, y, width=width, height=height), delay_sec=0.01),
        ]
        self.play_frames(frames, sleep_fn=sleep_fn)
