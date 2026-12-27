"""PineSpark-S2 四大新物种 Spike 全面单元测试（精度、边界、端点拦截、35% 丢帧无损恢复与安全门控）。"""

from __future__ import annotations

import ast
import json
import math
import sys
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

import cv2
import numpy as np

PROJECT_ROOT = Path(__file__).resolve().parent.parent
if str(PROJECT_ROOT) not in sys.path:
    sys.path.insert(0, str(PROJECT_ROOT))

from pinecore.hid_bridge import HidBridge, RecordingTransport, decode_ascii_injection_reports  # noqa: E402
from spikes import spike_drop, spike_pulse, spike_stage, spike_tangi  # noqa: E402
from tools import run_spikes  # noqa: E402


class TestSpikePulse(unittest.TestCase):
    def test_evm_zero_flash_odd_resolution_and_invalid_args(self):
        evm = spike_pulse.LaplacianEvmProcessor(fps=30.0, mode="pulse", levels=4, alpha=30.0)
        # 奇数分辨率验证金字塔重构边界对齐
        frame = np.full((121, 163, 3), (120, 145, 190), dtype=np.uint8)
        out0 = evm.process_frame(frame)
        self.assertEqual(out0.shape, frame.shape)
        self.assertTrue(np.array_equal(out0, frame), "首帧必须严格零闪无跳变")

        evm_motion = spike_pulse.LaplacianEvmProcessor(fps=30.0, mode="motion", levels=4, alpha=20.0)
        self.assertEqual(evm_motion.band_hz, spike_pulse.MOTION_BAND_HZ)
        out_m0 = evm_motion.process_frame(frame)
        self.assertTrue(np.array_equal(out_m0, frame))

        with self.assertRaises(ValueError):
            spike_pulse.LaplacianEvmProcessor(mode="invalid")
        with self.assertRaises(ValueError):
            evm.process_frame(np.zeros((10, 10, 3), dtype=np.uint8))

    def test_rppg_72bpm_and_96bpm_generalization_and_noise_rejection(self):
        # 1) 标定基准 72.0 BPM (0.8% 绿调制 + 4.5% 低频光照漂移 + 噪声)
        res = spike_pulse.run_benchmark(output_png=None, fps=30.0, true_bpm=72.0, true_vib_hz=4.20)
        self.assertTrue(res["passed"], f"PinePulse 基准未达标: {res}")
        self.assertLessEqual(res["rppg"]["bpm_error"], 2.0)
        self.assertGreaterEqual(res["rppg"]["confidence"], 0.4)
        self.assertTrue(res["evm"]["zero_flash_first_frame"])
        self.assertGreaterEqual(res["evm"]["bandpass_gain_x"], 5.0)
        self.assertLessEqual(res["vibration"]["error_hz"], 0.15)

        # 2) 泛化验证：非标定心率 96.0 BPM + 另一微振频率 6.40 Hz（杜绝特判！）
        frames_96, _ = spike_pulse._synthesize_pulse_sequence(fps=30.0, duration_sec=10.0, true_bpm=96.0, seed=99)
        est = spike_pulse.RppgEstimator(fps=30.0)
        for f in frames_96:
            est.push_frame_roi(f)
        out_96 = est.estimate()
        self.assertLessEqual(abs(out_96.bpm - 96.0), 2.0)
        self.assertGreaterEqual(out_96.confidence, 0.4)

        vib_frames_64, _ = spike_pulse._synthesize_vibration_sequence(fps=30.0, duration_sec=8.0, true_hz=6.40, amplitude_px=0.30, seed=88)
        vib_64 = spike_pulse.VibrationFreqEstimator(fps=30.0).estimate_from_frames(vib_frames_64)
        self.assertLessEqual(abs(vib_64.freq_hz - 6.40), 0.15)

        # 3) 纯白噪声输入：置信度必须显著低于真实心率（防假阳性）
        rng = np.random.default_rng(777)
        noise_rgb = 150.0 + rng.normal(0.0, 2.0, size=(300, 3))
        noise_est = spike_pulse.RppgEstimator(fps=30.0).estimate(noise_rgb)
        self.assertLess(noise_est.confidence, 0.35)

    def test_nyquist_guard_black_frame_and_asymmetric_flicker_vibration(self):
        # 超奈奎斯特频带必须显式抛错，绝不静默坍缩为 0 带通
        with self.assertRaises(ValueError):
            spike_pulse.LaplacianEvmProcessor(fps=15.0, mode="motion", band_hz=(8.0, 10.0))

        # 全黑常量输入返回 bpm=0.0, confidence=0.0；NaN 输入抛错
        black_est = spike_pulse.RppgEstimator(fps=30.0).estimate(np.zeros((100, 3), dtype=np.float64))
        self.assertEqual(black_est.bpm, 0.0)
        self.assertEqual(black_est.confidence, 0.0)
        nan_rgb = np.full((100, 3), np.nan, dtype=np.float64)
        with self.assertRaises(ValueError):
            spike_pulse.RppgEstimator(fps=30.0).estimate(nan_rgb)

        # 非对称单台阶机械边缘 + 2.30 Hz 强光照闪烁（10 DN），3x3 光流须精确剥离光照并命中 4.20 Hz
        fps = 30.0
        n = 240
        t = np.arange(n, dtype=np.float64) / fps
        yy, xx = np.mgrid[0:128, 0:128].astype(np.float64)
        base = (60.0 + 140.0 / (1.0 + np.exp(-(xx - 64.0) / 2.0))).astype(np.float32)
        rng = np.random.default_rng(42)
        frames = []
        for i in range(n):
            dx = float(0.30 * math.sin(2.0 * math.pi * 4.20 * t[i]))
            mat = np.array([[1.0, 0.0, dx], [0.0, 1.0, 0.0]], dtype=np.float32)
            sh = cv2.warpAffine(base, mat, (128, 128), flags=cv2.INTER_CUBIC, borderMode=cv2.BORDER_REFLECT101)
            sh = sh + 10.0 * math.sin(2.0 * math.pi * 2.30 * t[i]) + rng.normal(0.0, 0.8, sh.shape)
            frames.append(np.clip(np.rint(sh), 0, 255).astype(np.uint8))
        vest = spike_pulse.VibrationFreqEstimator(fps=fps).estimate_from_frames(frames)
        self.assertLessEqual(abs(vest.freq_hz - 4.20), 0.15)
        self.assertGreaterEqual(vest.confidence, 0.7)


class TestSpikeTangi(unittest.TestCase):
    def test_wrap_angle_delta_and_hysteresis_no_chatter(self):
        self.assertAlmostEqual(spike_tangi.wrap_angle_delta(178.0, 180.0), -2.0)
        self.assertAlmostEqual(spike_tangi.wrap_angle_delta(-177.0, 180.0), 3.0)
        self.assertAlmostEqual(spike_tangi.wrap_angle_delta(355.0, 360.0), -5.0)

        # 在 15° 齿感边界附近做 ±1.5° 微小抖动，滞回死区必须保证 0 次反向抖动误触发
        rec = RecordingTransport()
        hid = HidBridge(rec, dry_run=True)
        tr = spike_tangi.TangibleKnobTracker(period_deg=180.0, ema_alpha=1.0, step_deg=15.0, hysteresis_deg=3.5, hid_bridge=hid, hid_mode="wheel")
        tr.update_angle(0.0)
        obs_up = tr.update_angle(16.0)
        self.assertEqual(obs_up.tick, 1)
        self.assertEqual(len(rec.touchpad_reports), 1)
        # 在 14..16° 小幅来回抖动绝不触发反向 -1
        for ang in (14.5, 16.0, 13.5, 15.5, 14.0):
            self.assertEqual(tr.update_angle(ang).tick, 0)

    def test_knob_cross_180_and_palmpad_benchmark(self):
        res = spike_tangi.run_benchmark(output_png=None)
        self.assertTrue(res["passed"], f"PineTangi 基准未达标: {res}")
        self.assertLessEqual(res["knob"]["angle_mae_deg"], 2.5)
        self.assertEqual(res["knob"]["jump_180_count"], 0)
        self.assertGreaterEqual(res["knob"]["pos_ticks"], 14)
        self.assertGreaterEqual(res["knob"]["neg_ticks"], 6)
        self.assertEqual(res["palmpad"]["tap_count"], 2)
        self.assertEqual(res["palmpad"]["false_triggers_in_idle_hover"], 0)
        self.assertGreaterEqual(res["palmpad"]["drag_frames"], 15)

    def test_palmpad_rotation_invariance(self):
        # 无论左掌整体旋转 45° 并平移缩放，指尖落在掌心几何中心永远投影为 (0.5, 0.5)
        theta = math.radians(45.0)
        ca, sa = math.cos(theta), math.sin(theta)
        cx, cy = 412.0, 198.0
        pw, ph = 140.0, 160.0

        def _w(u: float, v: float):
            lx, ly = (u - 0.5) * pw, (v - 0.5) * ph
            return (cx + ca * lx - sa * ly, cy + sa * lx + ca * ly)

        palm = spike_tangi.PalmAnchors(wrist=_w(0.5, 0.0), index_mcp=_w(0.0, 0.5), middle_mcp=_w(0.5, 1.0), pinky_mcp=_w(1.0, 0.5))
        u, v = spike_tangi.PalmpadTracker.project_to_palm(palm, _w(0.72, 0.31))
        self.assertAlmostEqual(u, 0.72, places=4)
        self.assertAlmostEqual(v, 0.31, places=4)

    def test_fast_turn_zero_ghost_ticks_blank_desk_and_palmpad_fast_entry(self):
        # 1) 高速旋转（25°/帧 × 10 = 250°）必须当场跟齐 16 格，停手后 0 幽灵续转
        rec = RecordingTransport()
        hid = HidBridge(rec, dry_run=True)
        tr = spike_tangi.TangibleKnobTracker(ema_alpha=1.0, step_deg=15.0, hysteresis_deg=3.0, hid_bridge=hid)
        tr.update_angle(0.0)
        moving_ticks = [tr.update_angle(k * 25.0).tick for k in range(1, 11)]
        stopped_ticks = [tr.update_angle(250.0).tick for _ in range(8)]
        self.assertEqual(sum(moving_ticks), 16)
        self.assertEqual(stopped_ticks, [0] * 8)
        self.assertEqual(len(rec.keyboard_reports), 16 * 2)

        # 2) 空桌面纯噪声图像不可被 Otsu 误识为物体
        rng = np.random.default_rng(1)
        blank = np.clip(120 + rng.normal(0.0, 3.0, (200, 200, 3)), 0, 255).astype(np.uint8)
        with self.assertRaises(ValueError):
            spike_tangi.TangibleKnobTracker.extract_object_pose(blank)

        # 3) Palmpad 从 None 首次入掌后高速 2 帧掠过必须 0 假 Tap
        pp = spike_tangi.PalmpadTracker()
        palm = spike_tangi.PalmAnchors((50, 0), (0, 50), (50, 100), (100, 50))
        ev0 = pp.update(palm, (20, 50), 0.0)
        ev1 = pp.update(palm, (80, 50), 0.10)
        self.assertEqual(ev0.event, "")
        self.assertEqual(ev1.event, "")
        self.assertEqual(pp.tap_count, 0)


class TestSpikeStage(unittest.TestCase):
    def test_dwc3_endpoint_auditor_hard_limits(self):
        aud = spike_stage.Dwc3EndpointAuditor(max_in=7, max_out=7)

        r_hid = aud.audit_profile("pinedeck_hid")
        self.assertTrue(r_hid.ok)
        self.assertEqual((r_hid.in_used, r_hid.out_used), (6, 4))

        r_uvc = aud.audit_profile("pinestage_uvc")
        self.assertTrue(r_uvc.ok)
        self.assertEqual((r_uvc.in_used, r_uvc.out_used), (6, 2))

        r_ovf = aud.audit_profile("overflow_all_in_one")
        self.assertFalse(r_ovf.ok)
        self.assertEqual((r_ovf.in_used, r_ovf.out_used), (8, 4))
        with self.assertRaises(spike_stage.EndpointOverflowError):
            aud.validate_or_raise(spike_stage.USB_PROFILES["overflow_all_in_one"])

        # 无救砖网卡时必须拦截
        with self.assertRaises(spike_stage.EndpointOverflowError):
            aud.validate_or_raise(("uvc", "hid_keyboard"), require_network=True)

        # /boot/configs 文本解析审计：rndis(2)+ncm(2)+uvc(2)+kb(1)=7 IN, 3 OUT -> 刚好满载 7 IN；加上 touchpad 立刻 8 IN 溢出
        cfg_txt = "maix_usb_rndis=1\nmaix_usb_ncm=1\nmaix_usb_uvc=1\nmaix_usb_hid_keyboard=1\n"
        r_cfg = aud.audit_boot_configs(cfg_txt)
        cfg_ovf = cfg_txt + "maix_usb_hid_touchpad=1\n"
        self.assertTrue(r_cfg.ok)
        self.assertEqual(r_cfg.in_used, 7)
        self.assertFalse(aud.audit_boot_configs(cfg_ovf).ok)

    def test_stage_ar_compositor_and_benchmark(self):
        res = spike_stage.run_benchmark(output_png=None, iterations=10)
        self.assertTrue(res["passed"], f"PineStage 基准未达标: {res}")
        self.assertGreaterEqual(res["compositor_640x480"]["theoretical_fps"], 30.0)
        self.assertGreaterEqual(res["compositor_640x480"]["spread_state"]["compare_expand_ratio"], 0.85)
        self.assertLessEqual(res["compositor_640x480"]["near_state"]["compare_expand_ratio"], 0.15)
        self.assertTrue(res["gates"]["dwc3_overflow_blocked"])

    def test_uvc_probe_reads_local_mock_files(self):
        with tempfile.TemporaryDirectory() as td:
            root = Path(td)
            gadget = root / "usb-gadget.sh"
            boot = root / "boot_configs"
            gadget.write_text('if [[ "${maix_usb_uvc}x" == "1x" ]]; then mkdir -p functions/uvc.GS0; fi\n', encoding="utf-8")
            boot.write_text("maix_usb_rndis=1\nmaix_usb_ncm=1\nmaix_usb_uvc=1\n", encoding="utf-8")
            info = spike_stage.UvcBridgeProbe(usb_gadget_path=gadget, boot_config_path=boot).probe()
            self.assertTrue(info["usb_gadget_has_uvc_block"])
            self.assertEqual(info["boot_maix_usb_uvc"], "1")
            self.assertTrue(info["boot_endpoint_audit"]["ok"])

    def test_grayscale_input_and_three_objects_non_overlapping_cards(self):
        comp = spike_stage.StageArCompositor(640, 480)
        gray = np.full((480, 640), 42, dtype=np.uint8)
        objs = [
            spike_stage.ArObjectSpec("a", "ObjA", (50, 180, 100, 100), (56, 189, 248), 0.9, (("K", "V1"),)),
            spike_stage.ArObjectSpec("b", "ObjB", (450, 180, 100, 100), (245, 158, 11), 0.9, (("K", "V2"),)),
            spike_stage.ArObjectSpec("c", "ObjC", (240, 260, 100, 100), (52, 211, 153), 0.9, (("K", "V3"),)),
        ]
        out, meta = comp.compose_frame(gray, objs)
        self.assertEqual(out.shape, (480, 640, 3))
        rects = meta["card_rects"]
        self.assertEqual(len(rects), 3)
        # 检查任意两张卡片面积无重叠
        for i in range(len(rects)):
            x1, y1, w1, h1 = rects[i]
            for j in range(i + 1, len(rects)):
                x2, y2, w2, h2 = rects[j]
                ix = max(0, min(x1 + w1, x2 + w2) - max(x1, x2))
                iy = max(0, min(y1 + h1, y2 + h2) - max(y1, y2))
                self.assertEqual(ix * iy, 0, f"卡片重叠: {rects[i]} vs {rects[j]}")


class TestSpikeDrop(unittest.TestCase):
    def test_frame_crc_rejects_single_bit_corruption(self):
        codec = spike_drop.ColorFountainCodec()
        droplets = codec.encode_stream(b"hello air-gap world" * 10, redundancy=1.5)
        raw = bytearray(droplets[0].frame_bytes)
        self.assertIsNotNone(codec.unpack_frame_bytes(bytes(raw)))
        # 翻转 1 bit，帧级 CRC 必须立即拒收
        raw[15] ^= 0x01
        self.assertIsNone(codec.unpack_frame_bytes(bytes(raw)))

    def test_35pct_loss_harsh_optical_lossless_recovery_and_secret_auditor(self):
        res = spike_drop.run_benchmark(output_png=None, drop_rate=0.35, capture_fps=12.0)
        self.assertTrue(res["passed"], f"PineDrop 基准未达标: {res}")
        self.assertTrue(res["optical_channel"]["byte_exact_match"])
        self.assertTrue(res["optical_channel"]["crc32_match"])
        self.assertGreaterEqual(res["optical_channel"]["drop_rate_actual"], 0.35)
        self.assertGreater(res["optical_channel"]["effective_throughput_kbps_at_12fps"], 0.2)

        # 脱敏审计门控细粒度验证
        aud = spike_drop.AirGapSecretAuditor()
        probe, secrets = spike_drop._build_synthetic_secret_probe_text()
        rep = aud.audit(probe)
        self.assertFalse(rep.passed)
        self.assertGreaterEqual(len(rep.findings), 4)
        for sec in secrets:
            self.assertNotIn(sec, rep.redacted_text)
        # 确认注入脱敏文本后，反解出的键盘敲击流绝不含任何明文秘密
        rec = RecordingTransport()
        hid = HidBridge(rec, dry_run=True)
        out = aud.gate_and_inject(probe, hid, allow_redacted_inject=True, sleep_fn=None)
        self.assertTrue(out["injected"])
        typed = decode_ascii_injection_reports(rec.keyboard_reports)
        for sec in secrets:
            self.assertNotIn(sec, typed)
        self.assertIn("SAFE_PARAM = 42", typed)

    def test_multi_seed_erasure_gf2_fallback_tiny_payload_and_secret_bypass_regressions(self):
        codec = spike_drop.ColorFountainCodec()
        payload = spike_drop.SAMPLE_PYTHON_PAYLOAD.encode("utf-8")
        drops = codec.encode_stream(payload, redundancy=3.0)

        # 1) 20 独立随机种子在 35% 与 40% 真实伯努利丢帧下 100% 恢复
        for p_drop in (0.35, 0.40):
            for s in range(20):
                rng = np.random.default_rng(5000 + int(p_drop * 100) * 100 + s)
                dec = codec.new_decoder()
                for d in drops:
                    if rng.random() < p_drop:
                        continue
                    dec.feed_frame_bytes(d.frame_bytes)
                    if dec.is_complete:
                        break
                self.assertEqual(dec.recovered_bytes, payload, f"seed={s} p_drop={p_drop} 恢复失败")

        # 2) 极小载荷（1 字节）编解码闭环
        tiny = b"Z"
        tiny_drops = codec.encode_stream(tiny, redundancy=2.0)
        dec_tiny = codec.new_decoder()
        dec_tiny.feed_frame_image(tiny_drops[0].image_bgr)
        self.assertEqual(dec_tiny.recovered_bytes, tiny)

        # 3) 强制跳过所有度-1 方程，验证 GF(2) 高斯消元兜底链路 100% 恢复
        dec_gf2 = codec.new_decoder()
        for d in drops:
            if len(d.neighbors) == 1:
                continue
            dec_gf2.feed_frame_bytes(d.frame_bytes)
            if dec_gf2.is_complete:
                break
        self.assertTrue(dec_gf2.gf2_fallback_used)
        self.assertEqual(dec_gf2.recovered_bytes, payload)

        # 4) AirGapSecretAuditor 绕过回归：JSON、前缀环境变量、GitHub PAT、含空格引号密码、截断 Base64 PEM、行号精确
        aud = spike_drop.AirGapSecretAuditor()
        dummy_gh = "ghp_" + "1234567890abcdef" * 2 + "1234"
        dummy_json = '{"password": "SuperSecret123", "api_key": "MySecretVal9876"}'
        rep_json = aud.audit(dummy_json)
        self.assertFalse(rep_json.passed)
        self.assertNotIn("SuperSecret123", rep_json.redacted_text)
        self.assertNotIn("MySecretVal9876", rep_json.redacted_text)

        dummy_env = f'OPENAI_API_KEY=real_val_99887766\nDB_PASSWORD="my secret pass 2026"\nGITHUB_TOKEN={dummy_gh}\n'
        rep_env = aud.audit(dummy_env)
        self.assertFalse(rep_env.passed)
        for leaked in ("real_val_99887766", "my secret pass 2026", dummy_gh):
            self.assertNotIn(leaked, rep_env.redacted_text)

        # 截断 PEM（缺 END）带 + / = 多行 Base64 不得泄漏主体（动态拼装避免静态扫描误报）
        pem_hdr = "-----BEGIN " + "PRIVATE KEY" + "-----"
        trunc_pem = (
            f"{pem_hdr}\n"
            "MIIEvQIBADANBgkqhkiG9w0BAQEFAASCBKcwggSjAgEAAoIBAQC7+abc/def==\n"
            "MIIEsecondlineOfPrivateKeyBodyWithPlusAndSlash+/==\n"
            "\n"
            "SAFE_LINE = 1\n"
        )
        rep_pem = aud.audit(trunc_pem)
        self.assertFalse(rep_pem.passed)
        self.assertNotIn("MIIEsecondline", rep_pem.redacted_text)
        self.assertIn("SAFE_LINE = 1", rep_pem.redacted_text)

        # 多行 PEM 后第 9 行 sk- 必须精确报告 line_no == 9
        dummy_sk = "sk-" + "TestLineNoCheck" + "1234567890abcdef"
        rsa_begin = "-----BEGIN " + "RSA PRIVATE KEY" + "-----"
        rsa_end = "-----END " + "RSA PRIVATE KEY" + "-----"
        multiline = (
            f"{rsa_begin}\nL2\nL3\nL4\nL5\n{rsa_end}\n"
            "L7\nL8\n"
            f'API = "{dummy_sk}"\n'
        )
        rep_ln = aud.audit(multiline)
        sk_finding = [f for f in rep_ln.findings if f.rule == "sk_api_key"][0]
        self.assertEqual(sk_finding.line_no, 9)

        # 正常代码、比较表达式与 URL 零误报
        clean_src = (
            "def check_password_policy(url='https://example.com/v1/assets/long_path_12345678901234567890'):\n"
            "    if password == 'none':\n"
            "        return True\n"
            "    pwd = os.getenv('X')\n"
            "    return False\n"
        )
        self.assertTrue(aud.audit(clean_src).passed)


class TestRunnerAndHardRedlines(unittest.TestCase):
    def test_run_spikes_local_and_offline_remote_graceful(self):
        with tempfile.TemporaryDirectory() as td:
            out_dir = Path(td)
            rc = run_spikes.main(["--local", "--artifacts-dir", str(out_dir)])
            self.assertEqual(rc, 0)
            rep_file = out_dir / "spike_report.json"
            self.assertTrue(rep_file.is_file())
            data = json.loads(rep_file.read_text(encoding="utf-8"))
            self.assertTrue(data["overall_local_passed"])
            for png_name in ("pulse_spectrum.png", "tangi_tracking.png", "stage_ar_preview.png", "drop_frame_sample.png"):
                p = out_dir / png_name
                self.assertTrue(p.is_file() and p.stat().st_size > 10_000, f"图表生成异常: {p}")

        # 离线优雅降级验证（mock subprocess 报超时）
        with patch("tools.run_spikes.subprocess.run", side_effect=OSError("unreachable")):
            res = run_spikes.probe_remote_board("root@192.168.31.108", bind="192.168.31.135", key="id_test")
            self.assertFalse(res["board_online"])
            self.assertIn("--remote root@192.168.31.108", res["rerun_command"])

        # 仅传 --remote 未传 --local 时，overall_local_passed 必须为 None 而非谎报 True
        with tempfile.TemporaryDirectory() as td:
            out_dir = Path(td)
            with patch("tools.run_spikes.probe_remote_board", return_value={"board_online": False, "rerun_command": "cmd"}):
                rc = run_spikes.main(["--remote", "root@192.168.31.108", "--artifacts-dir", str(out_dir)])
            self.assertEqual(rc, 0)
            rep = json.loads((out_dir / "spike_report.json").read_text(encoding="utf-8"))
            self.assertIsNone(rep["overall_local_passed"])
            self.assertNotIn("local", rep)

    def test_ast_zero_pil_in_pinecore_apps_spikes(self):
        """AST 硬红线扫描：pinecore/apps/spikes 严禁导入 PIL / Pillow。"""
        violations = []
        for sub in ("pinecore", "apps", "spikes"):
            base = PROJECT_ROOT / sub
            if not base.is_dir():
                continue
            for py_file in sorted(base.rglob("*.py")):
                tree = ast.parse(py_file.read_text(encoding="utf-8"), filename=str(py_file))
                for node in ast.walk(tree):
                    if isinstance(node, ast.Import):
                        for alias in node.names:
                            if alias.name == "PIL" or alias.name.startswith("PIL."):
                                violations.append(f"{py_file}: import {alias.name}")
                    elif isinstance(node, ast.ImportFrom):
                        mod = node.module or ""
                        if mod == "PIL" or mod.startswith("PIL."):
                            violations.append(f"{py_file}: from {mod} import ...")
        self.assertEqual(violations, [], f"发现禁止的 PIL 导入: {violations}")


if __name__ == "__main__":
    unittest.main()
