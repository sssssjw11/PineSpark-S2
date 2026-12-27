"""PineSpark-S2 `pinecore/` 与 `tools/` 全面单元测试（PC 无 maix 环境可全量运行）。"""

from __future__ import annotations

import base64
import io
import json
import math
import os
import re
import sys
import tempfile
import unittest
import urllib.error
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import patch

PROJECT_ROOT = Path(__file__).resolve().parent.parent
if str(PROJECT_ROOT) not in sys.path:
    sys.path.insert(0, str(PROJECT_ROOT))

from pinecore import (  # noqa: E402
    AudioBus,
    AudioConflictError,
    AudioMode,
    BTN_LEFT,
    BTN_MIDDLE,
    BTN_NONE,
    BTN_RIGHT,
    HID_KEYBOARD_REPORT_LEN,
    HID_TOUCHPAD_REPORT_LEN,
    HidBridge,
    Lx04BridgeClient,
    MapClient,
    MapTransportError,
    RecordingTransport,
    build_ascii_injection_reports,
    build_emergency_undo_reports,
    build_ocr_payload,
    build_powershell_clipboard_command,
    build_powershell_clipboard_script,
    build_speech_payload,
    build_unicode_injection_reports,
    build_vision_payload,
    encode_keyboard_report,
    encode_touchpad_report,
    extract_chat_text,
    load_config,
    mask_secret,
    redact_dict,
)
from pinecore.hardware import (  # noqa: E402
    AiIspGuard,
    BusyLock,
    FillLight,
    ImuTracker,
    KEY_FN_CODE,
    KEY_STATE_PRESSED,
    ShakeDetector,
    ShutterShockDetector,
    SideKeyWatcher,
    calibrate_depth_value,
    sample_depth_median,
)
from pinecore.hid_bridge import (  # noqa: E402
    MOD_LCTRL,
    MOD_LGUI,
    MOD_LSHIFT,
    RUN_DIALOG_MAX_LEN,
    decode_ascii_injection_reports,
    decode_keyboard_report,
    decode_touchpad_report,
)
from pinecore.map_client import validate_map_url  # noqa: E402
from pinecore.ui import Rect, hit_test, layout_bottom_bar, load_board_font, wrap_text  # noqa: E402
from tools import board_setup, deploy_board  # noqa: E402

SAMPLE_JPEG = b"\xff\xd8\xff\xe0" + b"\x00" * 16 + b"\xff\xd9"
SAMPLE_WAV = b"RIFF" + (16).to_bytes(4, "little") + b"WAVEfmt " + b"\x00" * 8

SAMPLE_USB_GADGET = """#!/bin/bash
    if [[ "${maix_usb_hid_keyboard}x" == "1x" ]]; then
        mkdir -p functions/hid.GS0
        echo 1 > functions/hid.GS0/protocol
        echo 6 > functions/hid.GS0/report_length
        ln -s functions/hid.GS0 configs/c.1
    fi
    if [[ "${maix_usb_hid_touchpad}x" == "1x" ]]; then
        mkdir -p functions/hid.GS2
        echo 2 > functions/hid.GS2/protocol
        echo 6 > functions/hid.GS2/report_length
        ln -s functions/hid.GS2 configs/c.1
    fi
"""

SAMPLE_BOOT_CONFIG = """maix_language_locale=zh
maix_usb_mode=device
maix_usb_ncm=1
maix_usb_rndis=1
maix_usb_mass_storage=0
maix_usb_uvc=0
maix_usb_hid_mouse=0
maix_usb_hid_keyboard=0
maix_usb_hid_touchpad=0
maix_usb_hid_adb=0
maix_npu_ai_isp=1
"""


class _FakeHttpResponse:
    def __init__(self, body: bytes, status: int = 200) -> None:
        self._buf = io.BytesIO(body)
        self.status = status

    def read(self, n: int = -1) -> bytes:
        return self._buf.read(n)

    def __iter__(self):
        return iter(self._buf)

    def __enter__(self):
        return self

    def __exit__(self, exc_type, exc, tb):
        return False


class TestHidBridge(unittest.TestCase):
    def test_keyboard_8b_encode_decode_and_bounds(self):
        rep = encode_keyboard_report(MOD_LCTRL | MOD_LSHIFT, (0x04, 0x1D))
        self.assertEqual(len(rep), HID_KEYBOARD_REPORT_LEN)
        self.assertEqual(rep, [0x03, 0x00, 0x04, 0x1D, 0, 0, 0, 0])
        mod, keys = decode_keyboard_report(rep)
        self.assertEqual(mod, MOD_LCTRL | MOD_LSHIFT)
        self.assertEqual(keys, [0x04, 0x1D])

        with self.assertRaises(ValueError):
            encode_keyboard_report(0, (1, 2, 3, 4, 5, 6, 7))
        with self.assertRaises(ValueError):
            encode_keyboard_report(256, ())
        with self.assertRaises(ValueError):
            decode_keyboard_report([0, 1, 0, 0, 0, 0, 0, 0])  # 保留字节非 0
        with self.assertRaises(ValueError):
            decode_keyboard_report([0, 0, 0, 0, 0, 0])  # 6B 键盘应拒绝

    def test_touchpad_6b_encode_decode_and_right_click_0x02(self):
        # 右键必须为 0x02，而非 MaixPy docstring 笔误的 0x10
        rep_r = encode_touchpad_report(BTN_RIGHT, 320, 240, width=640, height=480, wheel=-15)
        self.assertEqual(len(rep_r), HID_TOUCHPAD_REPORT_LEN)
        self.assertEqual(rep_r[0], 0x02)
        btn, ax, ay, wheel = decode_touchpad_report(rep_r)
        self.assertEqual(btn, BTN_RIGHT)
        self.assertTrue(16000 <= ax <= 16500)
        self.assertTrue(16000 <= ay <= 16500)
        self.assertEqual(wheel, -15)

        # 左/中/组合按键 + 坐标钳位 [1, 0x7FFF] + 滚轮边界
        _, x0, y0, w_max = decode_touchpad_report(
            encode_touchpad_report(BTN_LEFT | BTN_MIDDLE, -100, 9999, width=640, height=480, wheel=127)
        )
        self.assertEqual(x0, 1)
        self.assertEqual(y0, 0x7FFF)
        self.assertEqual(w_max, 127)

        _, _, _, w_min = decode_touchpad_report(encode_touchpad_report(BTN_NONE, 0, 0, wheel=-127))
        self.assertEqual(w_min, -127)

        with self.assertRaises(ValueError):
            encode_touchpad_report(0x10, 10, 10)  # 错误的 0x10 掩码必须拦截
        with self.assertRaises(ValueError):
            encode_touchpad_report(BTN_NONE, 10, 10, wheel=128)
        with self.assertRaises(ValueError):
            encode_touchpad_report(BTN_NONE, 10, 10, width=640)

    def test_ascii_injection_roundtrip_and_non_ascii_rejected(self):
        sample = "Hello, PineSpark-S2! (a+b)=42; 'ok' \"yes\" \\ / \n\t"
        frames = build_ascii_injection_reports(sample)
        self.assertEqual(decode_ascii_injection_reports(frames), sample)
        with self.assertRaises(ValueError):
            build_ascii_injection_reports("你好")

    def test_unicode_powershell_b64_short_long_and_huge(self):
        # 1) 短文本（<= Win+R 245 字符安全阈值）：一步隐藏通道，绝不触发 259 字符截断
        short_text = "报销单：张三 ¥128.50\n'OK' \"A\" $env:X 🚀"
        cmd = build_powershell_clipboard_command(short_text)
        self.assertTrue(cmd.isascii())
        self.assertTrue(cmd.startswith('powershell -NoP -W 1 -c "Set-Clipboard -Value ('))
        self.assertLessEqual(len(cmd), RUN_DIALOG_MAX_LEN)

        m = re.search(r"FromBase64String\('([A-Za-z0-9+/=]+)'\)", cmd)
        self.assertIsNotNone(m)
        self.assertEqual(base64.b64decode(m.group(1)).decode("utf-8"), short_text)

        frames = build_unicode_injection_reports(short_text)
        first_mod, first_keys = decode_keyboard_report(frames[0].report)
        self.assertEqual((first_mod, first_keys), (MOD_LGUI, [0x15]))  # Win+R
        typed = decode_ascii_injection_reports(frames[2:-2])
        self.assertIn(cmd, typed)
        self.assertNotIn("powershell -NoP\n", typed)
        ctrl_v = [decode_keyboard_report(f.report) for f in frames[-2:] if decode_keyboard_report(f.report)[1]]
        self.assertEqual(ctrl_v, [(MOD_LCTRL, [0x19])])  # Ctrl+V

        # 2) 以 `-` 开头的特殊文本（必须有 -Value 防参数误解析）
        dash_cmd = build_powershell_clipboard_command("-rf /tmp")
        self.assertIn("Set-Clipboard -Value (", dash_cmd)

        # 3) 中长文本（cmd > 245）：必须自动走两段式前台 PowerShell 窗口，绝不直塞 Win+R
        long_text = "松果CAM参赛矩阵：" * 12
        self.assertGreater(len(build_powershell_clipboard_command(long_text)), RUN_DIALOG_MAX_LEN)
        long_frames = build_unicode_injection_reports(long_text)
        long_typed = decode_ascii_injection_reports(long_frames[2:-2])
        self.assertTrue(long_typed.startswith("powershell -NoP\n"))
        self.assertNotIn("-W 1", long_typed)  # 前台接收键入不可隐藏
        self.assertIn(";exit\n", long_typed)
        ml = re.search(r"FromBase64String\('([A-Za-z0-9+/=]+)'\)", long_typed)
        self.assertIsNotNone(ml)
        self.assertEqual(base64.b64decode(ml.group(1)).decode("utf-8"), long_text)

        # 4) 超长文本（Base64 > 1800）：逐行 $b+='...' 拼接
        huge_text = "超长白纸OCR文字测试" * 90
        huge_frames = build_unicode_injection_reports(huge_text)
        huge_typed = decode_ascii_injection_reports(huge_frames[2:-2])
        self.assertIn("$b=''\n", huge_typed)
        chunks = re.findall(r"\$b\+='([A-Za-z0-9+/=]+)'", huge_typed)
        self.assertGreaterEqual(len(chunks), 2)
        self.assertEqual(base64.b64decode("".join(chunks)).decode("utf-8"), huge_text)

        # 5) 含 chunk 拼接的 build_powershell_clipboard_script 验证
        script_chunked = build_powershell_clipboard_script(huge_text, chunk_size=256)
        self.assertIn("FromBase64String($b)", script_chunked)

    def test_hid_bridge_routing_and_emergency_undo(self):
        rec = RecordingTransport()
        bridge = HidBridge(rec)
        self.assertEqual(bridge.inject_text("abc", sleep_fn=None), "ascii")
        self.assertEqual(bridge.inject_text("中文注入", sleep_fn=None), "unicode_ps_b64")
        self.assertEqual(bridge.inject_text("", sleep_fn=None), "noop")
        bridge.click_at(320, 240, width=640, height=480, button=BTN_RIGHT, sleep_fn=None)
        self.assertEqual(len(rec.touchpad_reports), 3)
        self.assertEqual(rec.touchpad_reports[1][0], BTN_RIGHT)

        undo_frames = build_emergency_undo_reports(undo_count=2)
        pressed = [decode_keyboard_report(f.report) for f in undo_frames if decode_keyboard_report(f.report)[1]]
        self.assertEqual(pressed, [(0, [0x29]), (MOD_LCTRL, [0x1D]), (MOD_LCTRL, [0x1D])])


class TestHardwareSensors(unittest.TestCase):
    def test_shake_detector_cooldown_and_nan(self):
        det = ShakeDetector(acc_delta_threshold_g=1.0, gyro_threshold_rad=6.0, min_peaks=2, peak_window_sec=0.5, cooldown_sec=1.0)
        # 静止不触发
        self.assertFalse(det.update((0.0, 0.0, 1.0), (0.0, 0.0, 0.0), 0.1))
        self.assertFalse(det.update((0.0, 0.0, 1.02), (0.05, 0.0, 0.0), 0.2))
        # NaN 安全忽略
        self.assertFalse(det.update((float("nan"), 0.0, 1.0), (0.0, 0.0, 0.0), 0.3))
        # 两次有效峰值触发
        self.assertFalse(det.update((2.5, 0.0, 0.0), (0.0, 0.0, 0.0), 1.0))
        self.assertTrue(det.update((0.0, 0.0, 0.0), (7.5, 0.0, 0.0), 1.2))
        # 冷却期内不再触发
        self.assertFalse(det.update((3.0, 0.0, 0.0), (8.0, 0.0, 0.0), 1.5))
        self.assertFalse(det.update((3.0, 0.0, 0.0), (8.0, 0.0, 0.0), 1.7))
        # 冷却期后可再次触发
        self.assertFalse(det.update((3.0, 0.0, 0.0), (0.0, 0.0, 0.0), 2.5))
        self.assertTrue(det.update((3.0, 0.0, 0.0), (0.0, 0.0, 0.0), 2.65))

    def test_shutter_shock_detector(self):
        det = ShutterShockDetector(spike_threshold_g=0.25, gyro_veto_rad=3.0, cooldown_sec=0.4)
        # 初始化基线与稳态
        for i in range(10):
            self.assertFalse(det.update((0.0, 0.0, 1.0), (0.0, 0.0, 0.0), i * 0.02))
        # 剧烈转动期间即使加速度有变化也应被陀螺仪 veto
        self.assertFalse(det.update((0.0, 0.0, 1.6), (4.5, 0.0, 0.0), 0.30))
        # 稳定握持下快门机械冲击脉冲 -> 触发
        self.assertTrue(det.update((0.0, 0.0, 1.38), (0.05, 0.0, 0.0), 0.35))
        # 冷却期内抑制二次余震
        self.assertFalse(det.update((0.0, 0.0, 1.45), (0.0, 0.0, 0.0), 0.45))

    def test_imu_tracker_uses_calib_gryo_spelling(self):
        captured = {}

        class FakeSensor:
            def read_all(self, **kwargs):
                captured.update(kwargs)
                return SimpleNamespace(
                    acc=SimpleNamespace(x=0.0, y=0.0, z=1.0),
                    gyro=SimpleNamespace(x=0.0, y=0.0, z=0.0),
                    mag=SimpleNamespace(x=0.0, y=0.0, z=0.0),
                    temp=36.5,
                )

        class FakeFilter:
            def get_angle(self, acc, gyro, mag, dt, radian=False):
                captured["dt"] = dt
                captured["angle_radian"] = radian
                return SimpleNamespace(x=1.5, y=-2.0, z=10.0)

        tracker = ImuTracker(sensor=FakeSensor(), filter_obj=FakeFilter(), clock=lambda: 1.0)
        sample = tracker.read(dt=99.0)  # 验证 dt 钳位
        self.assertEqual(captured.get("calib_gryo"), True)
        self.assertEqual(captured.get("radian"), True)
        # 实测 MaixPy 4.12.6：radian=False 表示输出单位为度（输入 gyro 始终为 rad/s）
        self.assertEqual(captured.get("angle_radian"), False)
        self.assertLessEqual(captured.get("dt"), 0.5)
        self.assertAlmostEqual(sample.roll_deg, 1.5)
        self.assertAlmostEqual(sample.pitch_deg, -2.0)

        # 验证 data.mag 为 None 时不会传 None 给 get_angle（防 pybind11 崩溃）
        seen_mag = []

        class NoMagSensor:
            def read_all(self, **kwargs):
                return SimpleNamespace(
                    acc=SimpleNamespace(x=0.0, y=0.0, z=1.0),
                    gyro=SimpleNamespace(x=1.0, y=2.0, z=3.0),
                    mag=None,
                    temp=float("nan"),
                )

        class CaptureMagFilter:
            def get_angle(self, acc, gyro, mag, dt, radian=False):
                seen_mag.append((mag.x, mag.y, mag.z))
                return SimpleNamespace(x=0.0, y=0.0, z=0.0)

        s2 = ImuTracker(sensor=NoMagSensor(), filter_obj=CaptureMagFilter(), clock=lambda: 1.0).read(dt=0.02)
        self.assertEqual(seen_mag, [(0.0, 0.0, 0.0)])
        self.assertEqual(s2.temp_c, 0.0)

    def test_busy_lock_stale_and_active_protection(self):
        with tempfile.TemporaryDirectory() as td:
            lock_path = Path(td) / "busy"
            # 场景 1：陈旧死锁允许接管并退出清理
            lock_path.write_text("99999\n", encoding="utf-8")
            with BusyLock(lock_path, pid=1234, pid_alive_fn=lambda p: p == 1234):
                self.assertEqual(lock_path.read_text().strip(), "1234")
            self.assertFalse(lock_path.exists())

            # 场景 2：活锁拒绝抢占且不删除
            lock_path.write_text("5555\n", encoding="utf-8")
            with self.assertRaises(RuntimeError):
                BusyLock(lock_path, pid=1234, pid_alive_fn=lambda p: p == 5555).acquire()
            self.assertTrue(lock_path.exists())

    def test_ai_isp_guard_side_key_light_and_depth(self):
        store = {"ai_isp": "1"}
        guard = AiIspGuard(
            getter=lambda s, k: store[k],
            setter=lambda s, k, v: store.__setitem__(k, v),
        )
        with guard:
            self.assertEqual(store["ai_isp"], "0")
        self.assertEqual(store["ai_isp"], "1")

        # 读失败时 AiIspGuard 不应盲猜原值为 "1" 而误打开原本关闭的 AI-ISP
        writes = []

        def broken_getter(s, k):
            raise RuntimeError("read fail")

        with AiIspGuard(getter=broken_getter, setter=lambda s, k, v: writes.append(v)):
            pass
        self.assertEqual(writes, ["0"])

        # Func 键 431 识别
        fake_key = SimpleNamespace(read=lambda: (KEY_FN_CODE, KEY_STATE_PRESSED), close=lambda: None)
        watcher = SideKeyWatcher(key_obj=fake_key)
        self.assertTrue(watcher.is_fn_press(watcher.poll()))

        # FillLight duty 钳位
        seen = []
        fake_light = SimpleNamespace(set_duty=lambda d: seen.append(d), off=lambda: seen.append("off"))
        fl = FillLight(light_obj=fake_light)
        self.assertEqual(fl.set_duty(180.0), 100.0)
        self.assertEqual(fl.set_duty(-5.0), 0.0)
        self.assertIn("off", seen)

        # 深度校准与中位数采样（过滤 NaN 与 <= 0，校验真实签名 x, y, image_width, image_height）
        self.assertAlmostEqual(calibrate_depth_value(2.0, 1.0, 0.0), 2.0)
        self.assertTrue(math.isnan(calibrate_depth_value(0.0)))

        calls = []

        class FakeDepthModel:
            def get_distance(self, depth, x, y, image_width, image_height):
                calls.append((x, y, image_width, image_height))
                if (x + y) % 5 == 0:
                    return float("nan")
                if x < 316:
                    return -1.0
                return 1.8

        d = sample_depth_median(FakeDepthModel(), object(), 320, 240, 640, 480, radius_px=8, grid=3)
        self.assertAlmostEqual(d, 1.8)
        self.assertTrue(all(w == 640 and h == 480 for _, _, w, h in calls))


class TestAudioBus(unittest.TestCase):
    def test_exclusive_switch_yield_and_ai_isp(self):
        isp = {"val": "1"}
        yielded = []

        def guard_factory():
            return AiIspGuard(
                getter=lambda s, k: isp["val"],
                setter=lambda s, k, v: isp.__setitem__("val", v),
            )

        bus = AudioBus(settle_sec=0.0, ai_isp_guard_factory=guard_factory)
        bus.acquire(AudioMode.OFFLINE_TTS, "melotts", on_yield=lambda: yielded.append("melotts_stop"))
        self.assertEqual(isp["val"], "0")
        self.assertEqual(bus.mode, AudioMode.OFFLINE_TTS)

        # 非抢占冲突
        with self.assertRaises(AudioConflictError):
            bus.acquire(AudioMode.ONLINE_O5, "o5", allow_preempt=False)
        # 他人 release 不能误释放
        self.assertFalse(bus.release("o5"))
        self.assertEqual(bus.owner, "melotts")

        # 显式抢占触发 on_yield 并恢复 AI-ISP
        bus.acquire(AudioMode.ONLINE_O5, "o5", allow_preempt=True)
        self.assertEqual(yielded, ["melotts_stop"])
        self.assertEqual(isp["val"], "1")
        self.assertEqual(bus.mode, AudioMode.ONLINE_O5)

        # mode_guard 异常安全释放
        with self.assertRaises(RuntimeError):
            with bus.mode_guard(AudioMode.OFFLINE_SONAR, "sonar", allow_preempt=True):
                self.assertEqual(bus.mode, AudioMode.OFFLINE_SONAR)
                raise RuntimeError("boom")
        self.assertEqual(bus.mode, AudioMode.IDLE)
        self.assertIsNone(bus.owner)

        # 验证 play_wav 在抢占/收尾时调用 Player.reset(False)（真机无 stop()）
        import types

        reset_calls = []

        class FakePlayer:
            def __init__(self, path, block=True):
                self.path = path

            def volume(self, v):
                pass

            def play(self):
                pass

            def reset(self, start=False):
                reset_calls.append(start)

        fake_maix = types.ModuleType("maix")
        fake_audio = types.ModuleType("maix.audio")
        fake_audio.Player = FakePlayer
        fake_maix.audio = fake_audio
        with tempfile.TemporaryDirectory() as td:
            wav_p = Path(td) / "demo.wav"
            wav_p.write_bytes(SAMPLE_WAV)
            with patch("pinecore.audio_bus.HAS_MAIX", True), patch.dict(
                sys.modules, {"maix": fake_maix, "maix.audio": fake_audio}
            ):
                bus.play_wav(str(wav_p))
            self.assertEqual(reset_calls, [False])
            with self.assertRaises(FileNotFoundError):
                bus.play_wav(str(Path(td) / "missing.wav"))


class TestConfigAndMapClient(unittest.TestCase):
    def test_config_priority_and_redaction(self):
        with tempfile.TemporaryDirectory() as td:
            pinea_p = Path(td) / ".pinea_app.json"
            o5_p = Path(td) / "o5_config.json"
            pinea_p.write_text(
                json.dumps(
                    {
                        "map_api_key": "fake_pinea_key_12345",
                        "hub_lan_url": "http://192.168.1.2:18780",
                        "hub_token": "fake_hub_tok",
                        "tts_enabled": False,
                        "home_ssids": ["Home5G"],
                    }
                ),
                encoding="utf-8",
            )
            o5_p.write_text(
                json.dumps({"foreground": {"apiKey": "fake_o5_key_67890", "endpoint": "wss://example/ws"}}),
                encoding="utf-8",
            )
            # 文件优先级：pinea_app > o5_config
            cfg = load_config(env={}, pinea_config_path=pinea_p, o5_config_path=o5_p, binding_path=Path(td) / "none")
            self.assertEqual(cfg.map_api_key, "fake_pinea_key_12345")
            self.assertEqual(cfg.map_key_source, "file:pinea_app.map_api_key")
            self.assertFalse(cfg.tts_enabled)
            # 脱敏摘要绝不含明文
            summary_str = json.dumps(cfg.safe_summary())
            self.assertNotIn("fake_pinea_key_12345", summary_str)
            self.assertNotIn("fake_hub_tok", summary_str)
            self.assertEqual(mask_secret("abcd"), "<REDACTED:4>")
            redacted = redact_dict(
                {
                    "nested": {"apiKey": "secret_val", "ok": 1},
                    "url": "https://example.com/ws?token=super_secret&mode=fast",
                }
            )
            self.assertEqual(redacted["nested"]["apiKey"], "<REDACTED:10>")
            self.assertEqual(redacted["nested"]["ok"], 1)
            self.assertIn("token=<REDACTED:12>", redacted["url"])
            self.assertNotIn("super_secret", redacted["url"])

            # 环境变量覆盖文件
            cfg2 = load_config(
                env={"MODELBEST_API_KEY": "env_key_999", "MAP_ENV": "dev"},
                pinea_config_path=pinea_p,
                o5_config_path=o5_p,
            )
            self.assertEqual(cfg2.map_api_key, "env_key_999")
            self.assertEqual(cfg2.map_api_origin, "https://platform-dev.modelbest.co")

            # 损坏 JSON 优雅降级
            pinea_p.write_text("{broken json", encoding="utf-8")
            cfg3 = load_config(env={}, pinea_config_path=pinea_p, o5_config_path=Path(td) / "missing.json")
            self.assertFalse(cfg3.has_map_key)

    def test_map_payloads_and_security(self):
        vp = build_vision_payload(SAMPLE_JPEG, "画面里有什么？")
        self.assertEqual(vp["model"], "MiniCPM-V-4.7-35B-A3B")
        self.assertEqual(vp["chat_template_kwargs"], {"enable_thinking": False})
        self.assertFalse(vp["stream"])

        op = build_ocr_payload(SAMPLE_JPEG)
        self.assertEqual(op["model"], "minicpm-v-ocr-1.0")
        self.assertEqual(op["chat_template_kwargs"], {"enable_thinking": False})

        sp = build_speech_payload("你好", reference_wav=SAMPLE_WAV)
        self.assertEqual(sp["model"], "VoxCPM2")
        self.assertTrue(sp["ref_audio"].startswith("data:audio/wav;base64,"))

        with self.assertRaises(ValueError):
            build_vision_payload(b"not a jpeg", "hi")
        with self.assertRaises(ValueError):
            build_speech_payload("hi", reference_wav=b"not wav")

        # 白名单校验拒绝 HTTP 与非白名单域名
        with self.assertRaises(MapTransportError):
            validate_map_url("http://api.modelbest.cn/v1/models", ("api.modelbest.cn",))
        with self.assertRaises(MapTransportError):
            validate_map_url("https://evil.example/v1/models", ("api.modelbest.cn",))

        # extract_chat_text 兼容字符串与 list
        self.assertEqual(extract_chat_text({"choices": [{"message": {"content": " ok "}}]}), "ok")
        self.assertEqual(
            extract_chat_text({"choices": [{"message": {"content": [{"type": "text", "text": "AB"}]}}]}),
            "AB",
        )

    def test_map_client_mock_opener_and_sse_speech(self):
        import struct
        import wave

        cfg = load_config(env={"MODELBEST_API_KEY": "test_key_only"}, pinea_config_path=Path("/nope"), o5_config_path=Path("/nope"))
        seen_req = []

        # 构造模拟 VoxCPM2 流式 WAV（riff_size 与 data_size 均为 0xFFFFFFFF，48kHz mono s16）
        pcm = b"\x00\x00" * 160
        streaming_wav = (
            b"RIFF" + struct.pack("<I", 0xFFFFFFFF) + b"WAVE"
            + b"fmt " + struct.pack("<IHHIIHH", 16, 1, 1, 48000, 96000, 2, 16)
            + b"data" + struct.pack("<I", 0xFFFFFFFF) + pcm
        )

        def fake_opener(req, timeout=10):
            seen_req.append(req)
            if req.full_url.endswith("/v1/chat/completions"):
                body = json.dumps({"choices": [{"message": {"content": "导演OK"}}]}).encode("utf-8")
                return _FakeHttpResponse(body)
            if req.full_url.endswith("/v1/audio/speech"):
                b64 = base64.b64encode(streaming_wav).decode("ascii")
                # 故意用无空格 `data:` 验证宽松 SSE 解析
                sse = (
                    f'event: speech.audio.delta\n'
                    f'data:{json.dumps({"type": "speech.audio.delta", "audio": b64})}\n'
                    f'data: {json.dumps({"type": "speech.audio.done"})}\n'
                ).encode("utf-8")
                return _FakeHttpResponse(sse)
            raise urllib.error.HTTPError(req.full_url, 404, "not found", None, None)

        client = MapClient(cfg, opener=fake_opener)
        ans = client.chat_vision(SAMPLE_JPEG, "评估构图")
        self.assertEqual(ans, "导演OK")
        sent_payload = json.loads(seen_req[0].data.decode("utf-8"))
        self.assertEqual(sent_payload["chat_template_kwargs"], {"enable_thinking": False})

        with tempfile.TemporaryDirectory() as td:
            out_wav = Path(td) / "out.wav"
            client.synthesize_speech_wav("测试播报", out_wav)
            fixed = out_wav.read_bytes()
            self.assertEqual(len(fixed), len(streaming_wav))
            # 验证回填后的头可被标准 wave 模块正确读取
            with wave.open(str(out_wav), "rb") as wf:
                self.assertEqual(wf.getnframes(), 160)
                self.assertEqual(wf.getframerate(), 48000)

        # 验证 synthesize_speech_wav 对网络/TLS 异常统一包装为 MapTransportError
        def failing_opener(req, timeout=10):
            raise urllib.error.URLError("net down")

        def tls_failing_opener(req, timeout=10):
            import ssl

            raise urllib.error.URLError(ssl.SSLError("cert verify failed"))

        with tempfile.TemporaryDirectory() as td:
            with self.assertRaises(MapTransportError) as ctx:
                MapClient(cfg, opener=failing_opener).synthesize_speech_wav("测试", Path(td) / "x.wav")
            self.assertEqual(ctx.exception.kind, "network")
            with self.assertRaises(MapTransportError) as ctx_tls:
                MapClient(cfg, opener=tls_failing_opener).synthesize_speech_wav("测试", Path(td) / "y.wav")
            self.assertEqual(ctx_tls.exception.kind, "tls")


class TestUiAndLx04Bridge(unittest.TestCase):
    def test_ui_helpers_without_maix(self):
        self.assertFalse(load_board_font())
        btns = layout_bottom_bar([("拍照", "shot"), ("设置", "cfg"), ("返回", "back")])
        self.assertEqual(len(btns), 3)
        self.assertEqual(btns[-1].x2, 630)
        hit = hit_test(btns, btns[1].x + 5, btns[1].y + 5)
        self.assertIsNotNone(hit)
        self.assertEqual(hit.action, "cfg")
        self.assertIsNone(hit_test(btns, 0, 0))

        lines = wrap_text("这是一段很长的中英文Mixed测试文本用于验证自动换行", max_cols=10, max_lines=2)
        self.assertEqual(len(lines), 2)
        self.assertTrue(lines[-1].endswith("…"))
        self.assertTrue(Rect(0, 0, 10, 10).contains(9, 9))
        self.assertFalse(Rect(0, 0, 10, 10).contains(10, 10))

    def test_lx04_bridge_throttle_queue_and_mock(self):
        now = [0.0]
        posted = []

        def fake_opener(req, timeout=2.0):
            posted.append((req.full_url, json.loads(req.data.decode("utf-8"))))
            return _FakeHttpResponse(b'{"ok": true}', status=200)

        cli = Lx04BridgeClient(
            "http://192.168.31.135:19000",
            token="tok",
            min_interval_sec=0.5,
            max_queue=2,
            opener=fake_opener,
            clock=lambda: now[0],
        )
        self.assertTrue(cli.send_event("pinedeck", "confirm", {"id": 1}))
        # 节流期内入队，不阻塞发送
        self.assertFalse(cli.send_tts("第一条"))
        self.assertFalse(cli.send_tts("第二条"))
        self.assertFalse(cli.send_tts("第三条"))  # 溢出淘汰最旧 1 条
        self.assertEqual(cli.pending_count, 2)
        self.assertEqual(cli.dropped_count, 1)
        self.assertEqual(cli.flush(max_items=5), 2)
        self.assertEqual(len(posted), 3)

        # 断网静默降级不抛异常
        def offline_opener(req, timeout=2.0):
            raise urllib.error.URLError("down")

        cli_off = Lx04BridgeClient("http://127.0.0.1:19999", opener=offline_opener, min_interval_sec=0.0)
        self.assertFalse(cli_off.send_action("ping"))
        self.assertEqual(cli_off.error_count, 1)
        self.assertEqual(cli_off.pending_count, 1)

        with self.assertRaises(ValueError):
            Lx04BridgeClient("ftp://bad.example")

        # 对齐板端 tool_server.py /tools/notify_devices 真实契约（title/message/priority, <=16KB, ok 字段）
        local_posts = []
        local_ok_flag = [False]

        def local_opener(req, timeout=2.0):
            body = json.loads(req.data.decode("utf-8"))
            local_posts.append((req.full_url, body, len(req.data)))
            return _FakeHttpResponse(json.dumps({"ok": local_ok_flag[0]}).encode("utf-8"), status=200)

        local_cli = Lx04BridgeClient(
            "",
            notify_local_tool_server=True,
            min_interval_sec=0.0,
            opener=local_opener,
        )
        # 返回 {"ok": false} 时即使 HTTP 200 也应判失败并入队
        self.assertFalse(local_cli.send_event("pinesight", "ttc_warn", {"blob": "超长" * 5000}))
        self.assertEqual(local_cli.pending_count, 1)
        sent_url, sent_body, raw_len = local_posts[0]
        self.assertTrue(sent_url.endswith("/tools/notify_devices"))
        self.assertIn("title", sent_body)
        self.assertIn("message", sent_body)
        self.assertIn("priority", sent_body)
        self.assertLess(raw_len, 16384)
        # 恢复 ok=True 后 flush() 能重放 local 队列
        local_ok_flag[0] = True
        self.assertEqual(local_cli.flush(), 1)
        self.assertEqual(local_cli.pending_count, 0)


class TestTools(unittest.TestCase):
    def test_board_setup_fix_hid_idempotent_and_rollback(self):
        with tempfile.TemporaryDirectory() as td:
            gadget = Path(td) / "usb-gadget.sh"
            boot = Path(td) / "configs"
            bdir = Path(td) / "backup"
            gadget.write_text(SAMPLE_USB_GADGET, encoding="utf-8")
            boot.write_text(SAMPLE_BOOT_CONFIG, encoding="utf-8")

            # dry-run 不修改任何文件
            dry = board_setup.apply_fix_hid(usb_gadget_path=gadget, boot_config_path=boot, backup_dir=bdir, dry_run=True)
            self.assertEqual(dry["usb_gadget_status"], "patched")
            self.assertIn("echo 6 > functions/hid.GS0/report_length", gadget.read_text(encoding="utf-8"))
            self.assertFalse(bdir.exists())

            # 实际执行修复
            res = board_setup.apply_fix_hid(usb_gadget_path=gadget, boot_config_path=boot, backup_dir=bdir, dry_run=False)
            self.assertEqual(res["usb_gadget_status"], "patched")
            self.assertTrue((bdir / "usb-gadget.sh.bak").is_file())
            self.assertIn("echo 8 > functions/hid.GS0/report_length", gadget.read_text(encoding="utf-8"))
            self.assertIn("echo 6 > functions/hid.GS2/report_length", gadget.read_text(encoding="utf-8"))
            boot_after = boot.read_text(encoding="utf-8")
            self.assertIn("maix_usb_rndis=1", boot_after)
            self.assertIn("maix_usb_ncm=1", boot_after)
            self.assertIn("maix_usb_hid_keyboard=1", boot_after)
            self.assertIn("maix_usb_hid_touchpad=1", boot_after)

            # 幂等复跑不破坏原厂备份
            orig_bak = (bdir / "usb-gadget.sh.bak").read_text(encoding="utf-8")
            res2 = board_setup.apply_fix_hid(usb_gadget_path=gadget, boot_config_path=boot, backup_dir=bdir, dry_run=False)
            self.assertEqual(res2["usb_gadget_status"], "already_fixed")
            self.assertEqual(orig_bak, (bdir / "usb-gadget.sh.bak").read_text(encoding="utf-8"))

            # 回滚恢复原厂内容
            board_setup.rollback_hid(usb_gadget_path=gadget, boot_config_path=boot, backup_dir=bdir, dry_run=False)
            self.assertIn("echo 6 > functions/hid.GS0/report_length", gadget.read_text(encoding="utf-8"))
            self.assertIn("maix_usb_hid_keyboard=0", boot.read_text(encoding="utf-8"))

            # 红线拦截：禁止关闭 RNDIS/NCM
            with self.assertRaises(ValueError):
                board_setup.patch_boot_configs(SAMPLE_BOOT_CONFIG, {"maix_usb_rndis": "0", "maix_usb_ncm": "1"})

            # 陈旧 busy 锁清理 vs 活锁保留
            busy = Path(td) / "busy"
            busy.write_text("56900\n", encoding="utf-8")
            self.assertEqual(board_setup.clean_stale_busy_lock(busy, pid_alive_fn=lambda p: False)["status"], "stale_removed")
            self.assertFalse(busy.exists())
            busy.write_text("123\n", encoding="utf-8")
            self.assertEqual(board_setup.clean_stale_busy_lock(busy, pid_alive_fn=lambda p: True)["status"], "active_kept")
            self.assertTrue(busy.exists())

            # systemd 托管遗留服务暂停与合并、恢复测试
            from types import SimpleNamespace as _SN

            calls = []

            def fake_run(cmd, **kwargs):
                calls.append(list(cmd))
                return _SN(returncode=0, stdout="active\n", stderr="")

            paused_1 = board_setup.pause_legacy(
                backup_dir=bdir,
                busy_path=Path(td) / "no_busy",
                units_fn=lambda: ["pinea-tool-server.service"],
                procs_fn=lambda: [],
                runner=fake_run,
            )
            self.assertEqual(paused_1["stopped_units"], ["pinea-tool-server.service"])
            board_setup.pause_legacy(
                backup_dir=bdir,
                busy_path=Path(td) / "no_busy",
                units_fn=lambda: ["pinea-toast-server.service"],
                procs_fn=lambda: [],
                runner=fake_run,
            )
            state_data = json.loads((bdir / board_setup.LEGACY_STATE_NAME).read_text(encoding="utf-8"))
            self.assertEqual(state_data["units"], ["pinea-tool-server.service", "pinea-toast-server.service"])
            restored = board_setup.restore_legacy(backup_dir=bdir, runner=fake_run)
            self.assertEqual(
                restored["restored_units"],
                ["started_unit:pinea-tool-server.service", "started_unit:pinea-toast-server.service"],
            )
            self.assertFalse((bdir / board_setup.LEGACY_STATE_NAME).exists())

    def test_deploy_board_validation_and_collect(self):
        with tempfile.TemporaryDirectory() as td:
            root = Path(td)
            app_dir = root / "apps" / "pinedeck"
            core_dir = root / "pinecore"
            (app_dir / "__pycache__").mkdir(parents=True)
            core_dir.mkdir(parents=True)
            (app_dir / "app.yaml").write_text("id: pinedeck\nname: PineDeck Pro\nversion: 0.1.0\n", encoding="utf-8")
            (app_dir / "main.py").write_text("print('ok')\n", encoding="utf-8")
            (app_dir / "__pycache__" / "junk.pyc").write_bytes(b"123")
            (core_dir / "__init__.py").write_text("", encoding="utf-8")

            summary = deploy_board.deploy_app("pinedeck", root_dir=root, dry_run=True)
            self.assertEqual(summary["app_id"], "pinedeck")
            self.assertIn("pinecore/__init__.py", summary["files"])
            self.assertIn("main.py", summary["files"])
            self.assertFalse(any("pyc" in f for f in summary["files"]))

            # 禁止覆盖保留应用 ID
            (app_dir / "app.yaml").write_text("id: pineaone\nname: Bad\nversion: 1.0\n", encoding="utf-8")
            with self.assertRaises(ValueError):
                deploy_board.validate_app_dir(app_dir)

            # 路径穿越 ID 必须拒绝 & 行尾注释正确剥离 & tar 权限规范化
            (app_dir / "app.yaml").write_text("id: ../evil\nname: Bad # comment\nversion: 1.0\n", encoding="utf-8")
            with self.assertRaises(ValueError):
                deploy_board.validate_app_dir(app_dir)
            parsed = deploy_board.parse_app_yaml_minimal("id: pinedeck # ok\nname: 'PineDeck Pro' # c\nversion: 1.0\n")
            self.assertEqual(parsed, {"id": "pinedeck", "name": "PineDeck Pro", "version": "1.0"})
            import tarfile as _tf

            tb = deploy_board.build_tar_bytes([(app_dir / "main.py", "main.py")])
            with _tf.open(fileobj=io.BytesIO(tb), mode="r:gz") as tf:
                m = tf.getmember("main.py")
                self.assertEqual(m.mode, 0o644)
                self.assertEqual((m.uid, m.gid), (0, 0))
            with self.assertRaises(ValueError):
                deploy_board.build_tar_bytes([(app_dir / "main.py", "../escape.py")])

    def test_fps_meter_no_first_frame_spike(self):
        from pinecore.ui import FpsMeter

        meter = FpsMeter(window_sec=0.4, min_elapsed_sec=0.12)
        self.assertEqual(meter.tick(10.000), 0.0)
        # 紧邻首帧 1ms 内绝不能炸出 1000fps
        self.assertEqual(meter.tick(10.001), 0.0)
        for i in range(1, 5):
            val = meter.tick(10.0 + i * 0.1)
        # 10.001 + 10.1 + 10.2 + 10.3 + 10.4 = 5 帧 / 0.4s = 12.5 fps（未出现 1000fps 虚高）
        self.assertAlmostEqual(val, 12.5, delta=0.5)

    def test_imu_native_warmup_restores_kp_ki(self):
        from types import SimpleNamespace
        from pinecore.hardware import ImuTracker

        calls = []

        class _FakeFilter:
            def __init__(self):
                self.kp = 2.0
                self.ki = 0.01

            def get_angle(self, acc, gyro, mag, dt, radian=False):
                calls.append((self.kp, self.ki, dt, radian))
                return SimpleNamespace(x=90.0, y=1.0, z=0.0)

        class _FakeSensor:
            def read_all(self, **kwargs):
                return SimpleNamespace(
                    acc=SimpleNamespace(x=0.0, y=9.8, z=0.0),
                    gyro=SimpleNamespace(x=0.0, y=0.0, z=0.0),
                    mag=SimpleNamespace(x=0.0, y=0.0, z=0.0),
                )

        filt = _FakeFilter()
        tracker = ImuTracker(sensor=_FakeSensor(), filter_obj=filt)
        tracker._native_sensor = True
        tracker._warmup_native_filter(steps=5)
        self.assertEqual(len(calls), 5)
        self.assertTrue(all(c[0] == 25.0 and c[1] == 0.0 for c in calls))
        self.assertAlmostEqual(filt.kp, 2.0)
        self.assertAlmostEqual(filt.ki, 0.01)

    def test_ui_design_system_feedback_toast_and_noop_primitives(self):
        from pinecore.ui import (
            APP_ACCENTS,
            BUTTON_VARIANTS,
            THEME,
            ToastBanner,
            TouchFeedback,
            draw_button,
            draw_pill,
            draw_progress_bar,
            draw_rounded_rect,
            draw_toast,
            draw_top_bar,
            draw_viewfinder_corners,
            estimate_text_size,
            make_color,
        )

        # 深石墨调色板与四应用专属配色完整
        for key in ("bg", "surface", "surface_alt", "surface_hi", "border", "border_soft", "text", "muted", "ok", "warn", "danger"):
            self.assertIn(key, THEME)
        for app_key in ("pinedeck", "pinesight", "pinelens", "pinesketch"):
            self.assertIn(app_key, APP_ACCENTS)
            self.assertEqual(len(APP_ACCENTS[app_key]), 3)

        # TouchFeedback 默认 0.18s 按压余辉
        fb = TouchFeedback()
        self.assertAlmostEqual(fb.duration_sec, 0.18)
        fb.trigger("scan", now=10.0)
        self.assertTrue(fb.is_pressed("scan", now=10.10))
        self.assertFalse(fb.is_pressed("abort", now=10.10))
        self.assertEqual(fb.active_action(now=10.12), "scan")
        self.assertFalse(fb.is_pressed("scan", now=10.18))
        self.assertIsNone(fb.active_action(now=10.20))
        fb.trigger("confirm", now=11.0)
        fb.clear()
        self.assertIsNone(fb.active_action(now=11.05))

        # ToastBanner 展示 / 剩余比例 / 未知等级回退 info / 过期 / dismiss
        toast = ToastBanner(default_duration_sec=1.5)
        self.assertIsNone(toast.current(now=0.0))
        toast.show("已武装", level="ok", duration=2.0, now=1.0)
        cur = toast.current(now=1.5)
        self.assertIsNotNone(cur)
        self.assertEqual(cur[0], "已武装")
        self.assertEqual(cur[1], "ok")
        self.assertAlmostEqual(cur[2], 0.75, places=2)
        self.assertIsNone(toast.current(now=3.0))

        toast.show("回退等级", level="unknown_lvl", duration=1.0, now=5.0)
        self.assertEqual(toast.current(now=5.1)[1], "info")
        toast.show("  ", now=5.2)  # 空消息自动 dismiss
        self.assertIsNone(toast.current(now=5.25))

        # 全部绘制原语在 PC 无 maix 环境必须安全 no-op
        toast.show("测试提示", level="warn", duration=1.0, now=2.0)
        sentinel = object()
        draw_rounded_rect(sentinel, 0, 0, 100, 40, 8, fill=THEME["surface"], border=THEME["border"])
        draw_pill(sentinel, 0, 0, 100, 26, "胶囊", dot_rgb=THEME["ok"], scale=0.76)
        draw_viewfinder_corners(sentinel, 10, 10, 120, 80, color=APP_ACCENTS["pinedeck"])
        draw_progress_bar(sentinel, 10, 10, 120, 8, 0.65, border_rgb=THEME["border"])
        draw_top_bar(
            sentinel,
            "PineDeck",
            accent=APP_ACCENTS["pinedeck"],
            pills=[{"text": "待审单", "dot_rgb": THEME["warn"]}],
            fn_hint="[Fn]",
            fps=9.8,
        )
        for v in BUTTON_VARIANTS:
            draw_button(sentinel, Rect(0, 0, 100, 50, label="按钮", action="act"), variant=v, pressed=True)
        self.assertFalse(draw_toast(sentinel, toast, now=2.2))
        self.assertEqual(make_color((300, -5, 12)), (255, 0, 12))
        self.assertGreater(estimate_text_size("中文AB")[0], 20)


if __name__ == "__main__":
    unittest.main()
