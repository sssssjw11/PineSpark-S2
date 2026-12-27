"""PineSight Pro 纯 PC 单元测试（含 AST 硬红线扫描与补强验证）。"""

from __future__ import annotations

import ast
import io
import json
import math
import re
import struct
import subprocess
import sys
import tempfile
import unittest
import urllib.error
import wave
from pathlib import Path
from types import SimpleNamespace

PROJECT_ROOT = Path(__file__).resolve().parent.parent
if str(PROJECT_ROOT) not in sys.path:
    sys.path.insert(0, str(PROJECT_ROOT))

from apps.pinesight.depth_corridor import (  # noqa: E402
    CorridorZone,
    DepthCorridorAnalyzer,
    SyntheticDepthField,
    build_corridor_layout,
    compute_horizon_shift,
    compute_roll_offset,
    distance_to_turbo_rgb,
)
from apps.pinesight.hand_guide import (  # noqa: E402
    TargetBox,
    compute_hand_object_alignment,
    compute_hand_palm_2d,
    extract_hand_2d_points,
    format_guide_speech,
)
from apps.pinesight.odradek_radar import (  # noqa: E402
    OdradekRadar,
    compute_odradek_pulse,
    generate_sonar_beep_wav,
    reticle_offset,
)
from apps.pinesight.ttc_engine import (  # noqa: E402
    AuditLogger,
    RiskLevel,
    TtcConfig,
    TtcEngine,
    compute_warning_strobe,
)
from pinecore.audio_bus import AudioBus, AudioMode  # noqa: E402
from pinecore.config import RuntimeConfig  # noqa: E402
from pinecore.hardware import AiIspGuard  # noqa: E402
from pinecore.map_client import MapClient  # noqa: E402
from tools import deploy_board, device_verify  # noqa: E402


class _SpyDepthModel:
    """记录每一次 get_distance 调用签名与坐标，严查是否误传框宽高。"""

    def __init__(self, fn):
        self._fn = fn
        self.calls = []

    def get_distance(self, depth_tensor, x, y, image_width, image_height, fit=None):
        self.calls.append((id(depth_tensor), x, y, image_width, image_height, fit))
        return self._fn(depth_tensor, x, y, image_width, image_height)


class _PoisonHandPoint:
    """2D 关键点毒丸对象：任何试图访问 .z 属性的行为立即抛 AssertionError。"""

    def __init__(self, x: float, y: float):
        self.x = x
        self.y = y

    @property
    def z(self):
        raise AssertionError("红线违规：严禁读取或混用 HandLandmarks 的 z 轴！")


class TestPineSightPackaging(unittest.TestCase):
    def test_app_manifest_icon_and_deploy_bundle(self):
        app_dir = PROJECT_ROOT / "apps" / "pinesight"
        meta = deploy_board.validate_app_dir(app_dir)
        self.assertEqual(meta["id"], "pinespark_sight")
        icon = app_dir / "icon.png"
        self.assertTrue(icon.is_file())
        self.assertTrue(icon.read_bytes().startswith(b"\x89PNG\r\n\x1a\n"))

        summary = deploy_board.deploy_app("pinesight", root_dir=PROJECT_ROOT, dry_run=True)
        self.assertEqual(summary["app_id"], "pinespark_sight")
        for f in ("main.py", "depth_corridor.py", "ttc_engine.py", "hand_guide.py", "odradek_radar.py", "icon.png", "pinecore/audio_bus.py"):
            self.assertIn(f, summary["files"])


class TestDepthCorridor(unittest.TestCase):
    def test_get_distance_receives_full_image_dimensions_and_quantile(self):
        # 注入 1 个单像素 0.15m 飞点噪声，其余为 2.4m，P15 分位数不应被单个飞点拉低到 0.15m
        seen_first = {"hit": False}

        def fn(_tensor, x, y, iw, ih):
            if not seen_first["hit"] and x < 200 and 120 < y < 340:
                seen_first["hit"] = True
                return 0.15
            return 2.4

        spy = _SpyDepthModel(fn)
        analyzer = DepthCorridorAnalyzer(width=640, height=480, grid_x=5, grid_y=4, quantile=0.15, fit="FIT_CONTAIN")
        frame = analyzer.analyze(spy, object(), timestamp=1.0)
        self.assertEqual(set(frame.readings.keys()), set(CorridorZone))
        # 所有调用必须严格传入源图宽高 (640, 480) 与 fit
        self.assertTrue(all(c[3] == 640 and c[4] == 480 and c[5] == "FIT_CONTAIN" for c in spy.calls))
        self.assertGreater(frame.readings[CorridorZone.LEFT].min_distance_m, 2.0)

    def test_imu_pitch_roll_compensation_and_no_collapse(self):
        self.assertGreater(compute_horizon_shift(15.0), 0)
        self.assertLess(compute_horizon_shift(-15.0), 0)
        self.assertGreater(compute_roll_offset(20.0), 0)
        layout = build_corridor_layout(640, 480, pitch_deg=85.0, roll_deg=-80.0)
        for box in layout.boxes.values():
            self.assertGreaterEqual(box.w, 60)
            self.assertGreaterEqual(box.h, 60)

    def test_ground_drop_off_detection_both_modes(self):
        analyzer = DepthCorridorAnalyzer(width=640, height=480)
        model = SyntheticDepthField()
        # 前两帧建立平地基线 ~1.2m
        analyzer.analyze(model, {"ground": 1.2}, timestamp=0.1)
        f2 = analyzer.analyze(model, {"ground": 1.2}, timestamp=0.2)
        self.assertFalse(f2.readings[CorridorZone.GROUND].drop_off_risk)
        # 第三帧整体骤增至 2.4m（向下台阶/坑洞）
        f3 = analyzer.analyze(model, {"ground": 2.4}, timestamp=0.3)
        self.assertTrue(f3.readings[CorridorZone.GROUND].drop_off_risk)
        self.assertGreaterEqual(f3.readings[CorridorZone.GROUND].drop_off_delta_m, 1.0)
        # 落差帧不得拉偏历史基线，故下一平地帧恢复正常
        f4 = analyzer.analyze(model, {"ground": 1.25}, timestamp=0.4)
        self.assertFalse(f4.readings[CorridorZone.GROUND].drop_off_risk)

        # 单帧上沿（稍远）相对下沿（脚前）骤降
        analyzer.reset_baseline()
        f5 = analyzer.analyze(
            model,
            {"ground": lambda nx, ny: 2.3 if ny < 0.85 else 1.0},
            timestamp=0.5,
        )
        self.assertTrue(f5.readings[CorridorZone.GROUND].drop_off_risk)

        # 正常平地线性透视斜坡（无台阶突变）不应误报台阶落差
        analyzer.reset_baseline()
        f6 = analyzer.analyze(
            model,
            {"ground": lambda nx, ny: 1.1 + (0.95 - ny) / (0.95 - 0.72) * 1.1},
            timestamp=0.6,
        )
        self.assertFalse(f6.readings[CorridorZone.GROUND].drop_off_risk)

    def test_pseudocolor_mapping_bounds(self):
        self.assertEqual(distance_to_turbo_rgb(float("nan")), (36, 40, 48))
        near = distance_to_turbo_rgb(0.3)
        far = distance_to_turbo_rgb(5.0)
        self.assertGreater(near[0], far[0])  # 近红
        self.assertGreater(far[2], near[2])  # 远蓝


class TestTtcEngineAndAudit(unittest.TestCase):
    def test_ttc_approaching_sequence_and_jsonl_feedback(self):
        with tempfile.TemporaryDirectory() as td:
            log_file = Path(td) / "audit.jsonl"
            audit = AuditLogger(log_file)
            cfg = TtcConfig(
                confirm_frames_stop=2,
                confirm_frames_caution=2,
                cooldown_sec_stop=1.5,
                cooldown_sec_caution=2.5,
            )
            engine = TtcEngine(config=cfg, audit_logger=audit)
            analyzer = DepthCorridorAnalyzer()
            model = SyntheticDepthField()

            # 模拟正前方物体从 3.0m 以 ~1.8m/s 匀速逼近（暗夜）
            distances = [3.0, 2.55, 2.1, 1.65, 1.2, 0.75]
            decisions = []
            for i, d in enumerate(distances):
                frame = analyzer.analyze(
                    model,
                    {"left": 4.0, "center": d, "right": 4.0, "overhead": 4.0, "ground": 1.4},
                    timestamp=1.0 + i * 0.25,
                    ambient_luma=30.0,
                )
                decisions.append(engine.update(frame, gyro=(0.05, 0.0, 0.0)))

            # 最终必须升级到 STOP 且触发暗夜频闪
            self.assertEqual(decisions[-1].overall_risk, RiskLevel.STOP)
            self.assertEqual(decisions[-1].primary_zone, CorridorZone.CENTER)
            self.assertLess(decisions[-1].min_ttc_sec, 1.5)
            self.assertTrue(decisions[-1].strobe.enabled)
            self.assertEqual(decisions[-1].strobe.freq_hz, 10.0)

            # 一键误报反馈写入 JSONL
            fb = audit.record_false_positive(zone=CorridorZone.CENTER, note="玻璃门反光")
            self.assertEqual(fb["event"], "false_positive_feedback")
            lines = [json.loads(line) for line in log_file.read_text(encoding="utf-8").splitlines()]
            self.assertEqual(len(lines), len(distances) + 1)
            self.assertEqual(lines[-1]["note"], "玻璃门反光")
            self.assertIn("context", lines[-1])

    def test_false_alarm_suppression_rules(self):
        cfg = TtcConfig(
            confirm_frames_stop=2,
            confirm_frames_caution=2,
            cooldown_sec_stop=1.5,
            cooldown_sec_caution=2.5,
            min_valid_ratio=0.5,
            max_gyro_rad_s=2.0,
        )
        engine = TtcEngine(config=cfg)
        analyzer = DepthCorridorAnalyzer()

        # 1. 低置信深度过滤
        sparse_model = SyntheticDepthField(zone_fn=lambda x, y, iw, ih: float("nan"))
        f_low = analyzer.analyze(sparse_model, {}, timestamp=1.0)
        d_low = engine.update(f_low)
        self.assertEqual(d_low.zones[CorridorZone.CENTER].suppression_reason, "low_confidence_depth")
        self.assertEqual(d_low.overall_risk, RiskLevel.CLEAR)

        # 2. 剧烈甩头抑制（且结束后不得残留甩头前旧速度）
        solid_model = SyntheticDepthField()
        engine.update(analyzer.analyze(solid_model, {"center": 3.0}, timestamp=1.05))
        d_fast = engine.update(analyzer.analyze(solid_model, {"center": 2.0}, timestamp=1.15))
        self.assertGreater(d_fast.zones[CorridorZone.CENTER].closing_speed_mps, 0.5)
        f_shake = analyzer.analyze(solid_model, {"center": 0.4}, timestamp=1.2)
        d_shake = engine.update(f_shake, gyro=(2.5, 0.0, 0.0))
        self.assertEqual(d_shake.zones[CorridorZone.CENTER].suppression_reason, "head_shake_veto")
        self.assertEqual(d_shake.overall_risk, RiskLevel.CLEAR)
        # 甩头结束首帧速度必须清零，不得残留假速度
        d_post_shake = engine.update(analyzer.analyze(solid_model, {"center": 2.0}, timestamp=1.35))
        self.assertEqual(d_post_shake.zones[CorridorZone.CENTER].closing_speed_mps, 0.0)

        # 3. 连续帧确认（第 1 帧极近被抑制，第 2 帧放行告警）
        d_unconf = engine.update(analyzer.analyze(solid_model, {"center": 0.4}, timestamp=1.5))
        self.assertTrue(d_unconf.zones[CorridorZone.CENTER].suppression_reason.startswith("unconfirmed_frames:"))
        self.assertEqual(d_unconf.overall_risk, RiskLevel.CLEAR)
        d_conf = engine.update(analyzer.analyze(solid_model, {"center": 0.4}, timestamp=1.7))
        self.assertEqual(d_conf.overall_risk, RiskLevel.STOP)
        self.assertIn(CorridorZone.CENTER, d_conf.alert_zones)

        # 4. 冷却期抑制
        d_cool = engine.update(analyzer.analyze(solid_model, {"center": 0.4}, timestamp=2.0))
        self.assertTrue(d_cool.zones[CorridorZone.CENTER].suppression_reason.startswith("cooldown_active:"))
        self.assertFalse(d_cool.zones[CorridorZone.CENTER].alert_emitted)

        # 5. 非正 dt 保护
        d_bad_dt = engine.update(analyzer.analyze(solid_model, {"center": 0.4}, timestamp=1.9))
        self.assertEqual(d_bad_dt.zones[CorridorZone.CENTER].suppression_reason, "non_positive_dt")

        # 6. CAUTION -> STOP 紧急升级击穿冷却
        engine.reset()
        analyzer.reset_baseline()
        engine.update(analyzer.analyze(solid_model, {"center": 1.0}, timestamp=1.0))
        dc = engine.update(analyzer.analyze(solid_model, {"center": 1.0}, timestamp=1.2))
        self.assertEqual(dc.overall_risk, RiskLevel.CAUTION)
        self.assertTrue(dc.zones[CorridorZone.CENTER].alert_emitted)
        self.assertEqual(dc.zones[CorridorZone.LEFT].confirmed_risk, RiskLevel.CLEAR)
        ds = engine.update(analyzer.analyze(solid_model, {"center": 0.4}, timestamp=1.4))
        self.assertEqual(ds.overall_risk, RiskLevel.STOP)
        self.assertTrue(ds.zones[CorridorZone.CENTER].alert_emitted)

    def test_night_strobe_logic(self):
        self.assertFalse(compute_warning_strobe(180.0, RiskLevel.STOP, 2.0, 0.8).enabled)
        self.assertFalse(compute_warning_strobe(40.0, RiskLevel.CLEAR, 0.1, math.inf).enabled)
        st_caution = compute_warning_strobe(40.0, RiskLevel.CAUTION, 1.1, 2.0)
        self.assertTrue(st_caution.enabled)
        self.assertEqual(st_caution.freq_hz, 4.0)
        st_stop = compute_warning_strobe(30.0, RiskLevel.STOP, 1.5, 1.0)
        self.assertTrue(st_stop.enabled)
        self.assertEqual(st_stop.freq_hz, 10.0)


class TestHandGuideAndOdradek(unittest.TestCase):
    def test_same_tensor_alignment_and_never_reads_hand_z(self):
        # 构造带毒丸 .z 属性的 18 个关键点：如果代码偷读 .z，立刻抛 AssertionError
        hand_pts = [_PoisonHandPoint(220, 300) for _ in range(18)]
        shared_tensor = {"tag": "same_frame"}

        def depth_fn(_t, x, y, iw, ih):
            # 右上方目标 (420, 180) 距离 0.90m；左下方手心 (220, 300) 距离 0.70m
            return 0.90 if x >= 320 else 0.70

        spy = _SpyDepthModel(depth_fn)
        target = TargetBox(label="水杯", x=390, y=150, w=60, h=60, image_width=640, image_height=480)
        res = compute_hand_object_alignment(spy, shared_tensor, target, hand_pts)

        self.assertTrue(res.ok)
        self.assertFalse(res.aligned)
        self.assertEqual(res.depth_tensor_id, id(shared_tensor))
        # 所有深度采样都必须来自同一个 tensor 且传源图宽高 (640, 480)
        self.assertTrue(all(c[0] == id(shared_tensor) and c[3] == 640 and c[4] == 480 for c in spy.calls))
        # 目标在手右上方且更远 -> dx>0(向右), dy<0(向上), dz=+20cm(往前伸)
        self.assertGreater(res.dx_cm, 0)
        self.assertLess(res.dy_cm, 0)
        self.assertAlmostEqual(res.dz_cm, 20.0, places=1)
        self.assertIn("向右", res.speech_text)
        self.assertIn("向上", res.speech_text)
        self.assertIn("往前伸", res.speech_text)

        # 完全对齐判定
        msg, aligned = format_guide_speech(1.5, -2.0, 1.0, label="钥匙")
        self.assertTrue(aligned)
        self.assertIn("已对齐钥匙", msg)

        # 空手与无效深度优雅报错
        self.assertFalse(compute_hand_object_alignment(spy, shared_tensor, target, []).ok)
        nan_spy = _SpyDepthModel(lambda *a: float("nan"))
        self.assertEqual(compute_hand_object_alignment(nan_spy, shared_tensor, target, hand_pts).error, "invalid_depth")

        # 归一化坐标手心自动放大；显式 normalized=False 时左上角像素 (1,1) 不被误放大
        palm = compute_hand_palm_2d([(0.5, 0.25)] * 18, image_width=640, image_height=480)
        self.assertEqual(palm, (320, 120))
        self.assertEqual(compute_hand_palm_2d([(1, 1)] * 18, image_width=640, image_height=480, normalized=False), (1, 1))

        # 官方 MaixPy nn.HandLandmarks 一维 obj.points 格式：[8 项框角点 + 21*(x, y, rel_depth)]
        flat_points = [10, 20, 110, 20, 110, 120, 10, 120]
        for i in range(21):
            flat_points.extend([100 + i, 200 + i, 9999 + i])  # 第 3 项为干扰深度值，绝不可读入
        pts_2d = extract_hand_2d_points(flat_points)
        self.assertEqual(len(pts_2d), 21)
        self.assertEqual(pts_2d[0], (100.0, 200.0))
        self.assertEqual(pts_2d[20], (120.0, 220.0))
        palm_flat = compute_hand_palm_2d(flat_points, image_width=640, image_height=480, normalized=False)
        # PALM_POINT_INDICES = (0, 5, 9, 17) -> mean = 7.75
        self.assertEqual(palm_flat, (108, 208))

    def test_odradek_pulse_monotonic_and_wav_generation(self):
        idle = compute_odradek_pulse(1.0, locked=False)
        self.assertFalse(idle.active)
        self.assertFalse(compute_odradek_pulse(float("nan"), locked=True).active)

        p_far = compute_odradek_pulse(3.8, locked=True)
        p_mid = compute_odradek_pulse(1.6, locked=True)
        p_near = compute_odradek_pulse(0.45, locked=True)
        self.assertGreater(p_far.interval_sec, p_mid.interval_sec)
        self.assertGreater(p_mid.interval_sec, p_near.interval_sec)
        self.assertLess(p_far.tone_hz, p_near.tone_hz)
        self.assertLess(p_far.light_duty, p_near.light_duty)

        # 陀螺仪准星偏移钳位
        self.assertEqual(reticle_offset(0.0, 0.0), (320, 240))
        rx, ry = reticle_offset(90.0, -90.0)
        self.assertLessEqual(rx, 620)
        self.assertLessEqual(ry, 460)

        # 无 YOLOWorld 时优雅回退中心准星测距雷达
        radar = OdradekRadar(labels=("cup", "keys"))
        state = radar.update(None, SyntheticDepthField(), {"center": 1.25}, roll_deg=2.0, pitch_deg=0.0)
        self.assertTrue(state.locked)
        self.assertAlmostEqual(state.distance_m, 1.25, places=2)
        self.assertTrue(radar.should_emit_beep(state.pulse, 10.0))
        self.assertFalse(radar.should_emit_beep(state.pulse, 10.05))

        # 未验证 labels 的 detector 绝不得把未知 class_id 冒标为自定义词表 "cup"
        class _UnlabeledDet:
            def detect(self, *a, **kw):
                return [SimpleNamespace(x=100, y=100, w=40, h=40, class_id=0, score=0.95)]

        radar_unverified = OdradekRadar(labels=("cup", "keys"), detector=_UnlabeledDet())
        st_unverified = radar_unverified.update(object(), SyntheticDepthField(), {"center": 1.8})
        self.assertEqual(st_unverified.detections, ())
        self.assertAlmostEqual(st_unverified.distance_m, 1.8, places=2)

        # 纯 Python 蜂鸣 WAV 可正常解析
        with tempfile.TemporaryDirectory() as td:
            wav_path = generate_sonar_beep_wav(Path(td) / "beep.wav", freq_hz=920.0, duration_ms=65)
            with wave.open(str(wav_path), "rb") as wf:
                self.assertEqual(wf.getnchannels(), 1)
                self.assertEqual(wf.getsampwidth(), 2)
                self.assertEqual(wf.getframerate(), 16000)
                self.assertGreater(wf.getnframes(), 900)


class TestAudioBusAiIspAndPatches(unittest.TestCase):
    def test_audio_bus_disables_ai_isp_for_tts_and_restores_on_cloud_preempt(self):
        kv = {"ai_isp": "1"}

        def make_guard():
            return AiIspGuard(getter=lambda s, k: kv[k], setter=lambda s, k, v: kv.__setitem__(k, v))

        bus = AudioBus(settle_sec=0.0, ai_isp_guard_factory=make_guard)
        yielded = []
        bus.acquire(AudioMode.OFFLINE_TTS, "melotts", on_yield=lambda: yielded.append("tts_closed"))
        self.assertEqual(kv["ai_isp"], "0")
        bus.acquire(AudioMode.ONLINE_O5, "cloud_qa", allow_preempt=True)
        self.assertEqual(yielded, ["tts_closed"])
        self.assertEqual(kv["ai_isp"], "1")
        bus.release("cloud_qa")

        # 回归：on_yield 回调内误调用 force_release() 也不得触发 RecursionError
        reenter = []
        bus.acquire(
            AudioMode.OFFLINE_TTS,
            "pinesight_tts",
            on_yield=lambda: (reenter.append("yield"), bus.force_release(reason="nested")),
            allow_preempt=True,
        )
        self.assertEqual(kv["ai_isp"], "0")
        bus.acquire(AudioMode.OFFLINE_SONAR, "pinesight_sonar", allow_preempt=True)
        self.assertEqual(reenter, ["yield"])
        self.assertEqual(kv["ai_isp"], "1")
        bus.release("pinesight_sonar")

    def test_map_client_synthesize_speech_wav_retries_transient_error(self):
        # 构造一个最小合法 WAV 字节（含 0xFFFFFFFF 占位头测试自动回填）
        pcm = b"\x00\x00" * 160
        raw_wav = b"RIFF" + struct.pack("<I", 0xFFFFFFFF) + b"WAVEfmt " + struct.pack("<IHHIIHH", 16, 1, 1, 16000, 32000, 2, 16) + b"data" + struct.pack("<I", 0xFFFFFFFF) + pcm
        b64 = __import__("base64").b64encode(raw_wav).decode("ascii")
        sse_lines = [
            f'data: {{"type":"speech.audio.delta","audio":"{b64}"}}\n'.encode("utf-8"),
            b'data: {"type":"speech.audio.done"}\n',
        ]
        attempts = {"n": 0}

        class _Resp:
            def __enter__(self):
                return self

            def __exit__(self, *a):
                return None

            def __iter__(self):
                return iter(sse_lines)

        def fake_opener(req, timeout=30.0):
            attempts["n"] += 1
            if attempts["n"] == 1:
                raise urllib.error.URLError("transient reset")
            return _Resp()

        cfg = RuntimeConfig(map_api_key="dummy-non-secret-test")
        cli = MapClient(cfg, opener=fake_opener)
        with tempfile.TemporaryDirectory() as td:
            out = cli.synthesize_speech_wav("你好", Path(td) / "out.wav", retries=1)
            self.assertEqual(attempts["n"], 2)
            with wave.open(str(out), "rb") as wf:
                self.assertEqual(wf.getnframes(), 160)

    def test_device_verify_ignores_commented_gadget_lines(self):
        with tempfile.TemporaryDirectory() as td:
            script = Path(td) / "usb-gadget.sh"
            script.write_text(
                "# echo 6 > functions/hid.GS0/report_length\n"
                "echo 8 > functions/hid.GS0/report_length\n"
                "# echo 4 > functions/hid.GS2/report_length\n"
                "echo 6 > functions/hid.GS2/report_length\n",
                encoding="utf-8",
            )
            res = device_verify._read_hid_report_len_lines(script)
            self.assertEqual(res["hid_gs0_line"], "echo 8 > functions/hid.GS0/report_length")
            self.assertEqual(res["hid_gs2_line"], "echo 6 > functions/hid.GS2/report_length")


class TestStaticRedLinesAndSmoke(unittest.TestCase):
    def test_ast_hard_red_lines(self):
        scan_dirs = [PROJECT_ROOT / "pinecore", PROJECT_ROOT / "apps", PROJECT_ROOT / "tools"]
        py_files = [p for d in scan_dirs if d.is_dir() for p in d.rglob("*.py")]
        self.assertGreater(len(py_files), 8)

        secret_re = re.compile(r"\b(sk-[A-Za-z0-9_-]{20,}|ghp_[A-Za-z0-9]{20,}|AKIA[0-9A-Z]{16})\b")

        for path in py_files:
            src = path.read_text(encoding="utf-8")
            tree = ast.parse(src, filename=str(path))
            self.assertIsNone(secret_re.search(src), f"疑似硬编码密钥: {path}")

            for node in ast.walk(tree):
                # 禁 `from maix import imu`
                if isinstance(node, ast.ImportFrom) and node.module == "maix":
                    for alias in node.names:
                        self.assertNotEqual(alias.name, "imu", f"禁止 from maix import imu: {path}")
                # 禁运行期导入 Pillow / ImageDraw / ImageFont
                if isinstance(node, ast.Import):
                    for alias in node.names:
                        self.assertFalse(alias.name.startswith("PIL"), f"禁止导入 Pillow: {path}")
                if isinstance(node, ast.ImportFrom) and node.module:
                    self.assertFalse(node.module.startswith("PIL"), f"禁止导入 Pillow: {path}")
                # 禁 calib_gyro 拼错（官方参数名必须是 calib_gryo）
                if isinstance(node, ast.keyword):
                    self.assertNotEqual(node.arg, "calib_gyro", f"拼写错误 calib_gyro（应为 calib_gryo）: {path}")
                # hand_guide.py 严禁任何 .z 属性访问
                if path.name == "hand_guide.py" and isinstance(node, ast.Attribute):
                    self.assertNotEqual(node.attr, "z", f"hand_guide.py 严禁访问 .z 属性: {path}:{node.lineno}")

    def test_main_cli_dry_run_smoke(self):
        with tempfile.TemporaryDirectory() as td:
            audit_path = Path(td) / "sight_audit.jsonl"
            proc = subprocess.run(
                [
                    sys.executable,
                    str(PROJECT_ROOT / "apps" / "pinesight" / "main.py"),
                    "--dry-run",
                    "--audit-log",
                    str(audit_path),
                    "--smoke-sec",
                    "0.1",
                ],
                capture_output=True,
                text=True,
                timeout=10,
            )
            self.assertEqual(proc.returncode, 0, f"stderr={proc.stderr}")
            self.assertTrue(audit_path.is_file())
            rows = [json.loads(line) for line in audit_path.read_text(encoding="utf-8").splitlines()]
            self.assertGreaterEqual(len(rows), 5)
            self.assertEqual(rows[-1]["event"], "false_positive_feedback")

    def test_ttc_tie_prefers_center_zone(self):
        fake = SyntheticDepthField(default_m=0.86)
        analyzer = DepthCorridorAnalyzer(width=640, height=480)
        eng = TtcEngine()
        for step in range(4):
            frame = analyzer.analyze(fake, {"left": 0.86, "center": 0.86, "right": 0.86, "overhead": 0.86, "ground": 0.86}, timestamp=1.0 + step * 0.1)
            dec = eng.update(frame, gyro=(0.0, 0.0, 0.0))
        self.assertEqual(dec.overall_risk, RiskLevel.CAUTION)
        self.assertEqual(dec.primary_zone, CorridorZone.CENTER)

    def test_corridor_view_toggle_cli_and_render_noop(self):
        from apps.pinesight.main import CorridorView, PineSightApp, SightMode, build_ui_buttons, parse_args, render_sight_frame

        self.assertEqual(parse_args([]).view, "hud")
        self.assertEqual(parse_args(["--view", "depth"]).view, "depth")
        self.assertEqual(CorridorView.HUD.toggle(), CorridorView.DEPTH)
        self.assertEqual(CorridorView.DEPTH.toggle(), CorridorView.HUD)

        app = PineSightApp(dry_run=True, initial_mode=SightMode.HAND_GUIDE, initial_view=CorridorView.HUD)
        app.handle_action("toggle_view")
        self.assertEqual(app.mode, SightMode.CORRIDOR)
        self.assertEqual(app.view_mode, CorridorView.DEPTH)
        self.assertIsNotNone(app.toast.current())
        self.assertIsNotNone(app.feedback.active_action())

        # PC 无 maix 下 render_sight_frame 安全 no-op
        render_sight_frame(
            object(),
            None,
            None,
            None,
            SightMode.CORRIDOR,
            None,
            None,
            None,
            None,
            build_ui_buttons(),
            info_text="test",
            view_mode=CorridorView.HUD,
            feedback=app.feedback,
            toast=app.toast,
        )


if __name__ == "__main__":
    unittest.main()
