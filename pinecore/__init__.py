"""PineSpark-S2 共享核心底座（pinecore）。

为 PineDeck Pro / PineSight Pro / PineLens Pro / PineSketch 四个参赛应用
提供零硬编码配置、硬件安全封装（IMU/AHRS/HID/补光灯/Func键/Busy锁/AI-ISP）、
MAP 直连 HTTP 客户端、单进程音频总线、原生中文字体 UI 与 LX04 桥接。
在无 `maix` 的 PC 环境中可完整导入并接受单元测试。
"""

from .config import (
    BUSY_LOCK_PATH,
    FONT_PATH,
    MAP_ENVIRONMENTS,
    MAP_MODELS,
    MODEL_PATHS,
    RuntimeConfig,
    load_config,
    mask_secret,
    redact_dict,
)
from .audio_bus import AudioBus, AudioConflictError, AudioMode
from .hid_bridge import (
    BTN_LEFT,
    BTN_MIDDLE,
    BTN_NONE,
    BTN_RIGHT,
    HID_KEYBOARD_REPORT_LEN,
    HID_TOUCHPAD_REPORT_LEN,
    HidBridge,
    RecordingTransport,
    build_ascii_injection_reports,
    build_emergency_undo_reports,
    build_powershell_clipboard_command,
    build_powershell_clipboard_script,
    build_unicode_injection_reports,
    encode_keyboard_report,
    encode_touchpad_report,
)
from .lx04_bridge import Lx04BridgeClient
from .map_client import (
    MapClient,
    MapTransportError,
    build_ocr_payload,
    build_speech_payload,
    build_vision_payload,
    extract_chat_text,
)

__version__ = "0.1.0"

__all__ = [
    "__version__",
    "BUSY_LOCK_PATH",
    "FONT_PATH",
    "MAP_ENVIRONMENTS",
    "MAP_MODELS",
    "MODEL_PATHS",
    "RuntimeConfig",
    "load_config",
    "mask_secret",
    "redact_dict",
    "AudioBus",
    "AudioConflictError",
    "AudioMode",
    "BTN_LEFT",
    "BTN_MIDDLE",
    "BTN_NONE",
    "BTN_RIGHT",
    "HID_KEYBOARD_REPORT_LEN",
    "HID_TOUCHPAD_REPORT_LEN",
    "HidBridge",
    "RecordingTransport",
    "build_ascii_injection_reports",
    "build_emergency_undo_reports",
    "build_powershell_clipboard_command",
    "build_powershell_clipboard_script",
    "build_unicode_injection_reports",
    "encode_keyboard_report",
    "encode_touchpad_report",
    "Lx04BridgeClient",
    "MapClient",
    "MapTransportError",
    "build_ocr_payload",
    "build_speech_payload",
    "build_vision_payload",
    "extract_chat_text",
]
