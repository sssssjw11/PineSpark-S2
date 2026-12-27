"""PineLens Pro 纯 PC 单元测试（零硬件依赖）。"""

from __future__ import annotations

import csv
import io
import json
import sys
import tempfile
import threading
import time
import unittest
import urllib.error
import urllib.request
from pathlib import Path

PROJECT_ROOT = Path(__file__).resolve().parent.parent
if str(PROJECT_ROOT) not in sys.path:
    sys.path.insert(0, str(PROJECT_ROOT))

from apps.pinelens.composition_guard import (  # noqa: E402
    AutoShutterGate,
    CompositionConfig,
    CompositionGuard,
    build_demo_pose_and_depth,
    evaluate_depth_clutter,
    parse_yolo11_pose_points,
)
from apps.pinelens.director_tools import DirectorStateBridge, create_director_server  # noqa: E402
from apps.pinelens.horizon_imu import (  # noqa: E402
    HorizonConfig,
    HorizonMonitor,
    TriggerSource,
    compute_horizon_line_endpoints,
)
from apps.pinelens.main import INFO_RECT, VIEW_RECT, build_ui_buttons  # noqa: E402
from apps.pinelens.moment_slate import (  # noqa: E402
    MomentSlateManager,
    SlateEntry,
    create_slate_http_server,
    escape_csv_cell,
    export_cmx3600_edl,
    export_slate_csv,
    format_timecode,
    parse_director_review,
    resolve_safe_download_path,
)
from tools import deploy_board  # noqa: E402


def _http_req(url: str, *, method: str = "GET", payload=None, headers=None):
    hdrs = dict(headers or {})
    data = None
    if payload is not None:
        data = json.dumps(payload, ensure_ascii=False).encode("utf-8")
        hdrs["Content-Type"] = "application/json"
    req = urllib.request.Request(url, data=data, method=method, headers=hdrs)
    try:
        with urllib.request.urlopen(req, timeout=5.0) as resp:
            return resp.status, resp.read(), dict(resp.headers)
    except urllib.error.HTTPError as exc:
        return exc.code, exc.read(), dict(exc.headers)


def _make_pose_flat(
    *,
    cx: float = 213.0,
    head_y: float = 100.0,
    knee_y: float = 360.0,
    ankle_y: float = -1.0,
    elbow_x_off: float = 55.0,
):
    return [
        cx, head_y,                 # 0 nose
        cx - 10, head_y - 8,        # 1 l_eye
        cx + 10, head_y - 8,        # 2 r_eye
        cx - 18, head_y - 4,        # 3 l_ear
        cx + 18, head_y - 4,        # 4 r_ear
        cx - 46, head_y + 52,       # 5 l_shoulder
        cx + 46, head_y + 52,       # 6 r_shoulder
        cx - elbow_x_off, head_y + 112,  # 7 l_elbow
        cx + elbow_x_off, head_y + 112,  # 8 r_elbow
        cx - elbow_x_off, head_y + 168,  # 9 l_wrist
        cx + elbow_x_off, head_y + 168,  # 10 r_wrist
        cx - 32, head_y + 172,      # 11 l_hip
        cx + 32, head_y + 172,      # 12 r_hip
        cx - 34, knee_y,            # 13 l_knee
        cx + 34, knee_y,            # 14 r_knee
        cx - 34 if ankle_y >= 0 else -1, ankle_y,  # 15 l_ankle
        cx + 34 if ankle_y >= 0 else -1, ankle_y,  # 16 r_ankle
    ]


class TestPineLensPackagingAndUi(unittest.TestCase):
    def test_app_manifest_icon_and_deploy_bundle(self):
        app_dir = PROJECT_ROOT / "apps" / "pinelens"
        meta = deploy_board.validate_app_dir(app_dir)
        self.assertEqual(meta["id"], "pinespark_lens")
        icon = app_dir / "icon.png"
        self.assertTrue(icon.is_file())
        self.assertTrue(icon.read_bytes().startswith(b"\x89PNG\r\n\x1a\n"))

        summary = deploy_board.deploy_app("pinelens", root_dir=PROJECT_ROOT, dry_run=True)
        self.assertEqual(summary["app_id"], "pinespark_lens")
        for f in ("main.py", "horizon_imu.py", "composition_guard.py", "moment_slate.py", "director_tools.py", "icon.png"):
            self.assertIn(f, summary["files"])

    def test_hud_regions_no_overlap(self):
        rects = [VIEW_RECT, INFO_RECT] + build_ui_buttons()
        for i, r1 in enumerate(rects):
            self.assertGreaterEqual(r1.x, 0)
            self.assertGreaterEqual(r1.y, 0)
            self.assertLessEqual(r1.x2, 640)
            self.assertLessEqual(r1.y2, 480)
            for r2 in rects[i + 1 :]:
                ox = min(r1.x2, r2.x2) > max(r1.x, r2.x)
                oy = min(r1.y2, r2.y2) > max(r1.y, r2.y)
                self.assertFalse(ox and oy, f"UI 重叠: {r1} vs {r2}")

    def test_fit_contain_rect_matches_4_3_camera(self):
        from pinecore.ui import compute_contain_rect

        r = compute_contain_rect(640, 480, VIEW_RECT)
        self.assertEqual(r.h, VIEW_RECT.h)
        self.assertAlmostEqual(r.w / r.h, 640 / 480, delta=0.01)
        self.assertGreaterEqual(r.x, VIEW_RECT.x)
        self.assertLessEqual(r.x2, VIEW_RECT.x2)
        # 居中对称误差不超过 1px
        self.assertLessEqual(abs((r.x - VIEW_RECT.x) - (VIEW_RECT.x2 - r.x2)), 1)


class TestHorizonImu(unittest.TestCase):
    def test_roll_alert_and_pitch_sweet_zone(self):
        mon = HorizonMonitor(HorizonConfig(smoothing_alpha=1.0))
        ok = mon.update(roll_deg=0.4, pitch_deg=-3.5, timestamp=1.0)
        self.assertEqual(ok.roll_level, "ok")
        self.assertEqual(ok.pitch_zone, "sweet")
        self.assertTrue(ok.all_ok)

        warn = mon.update(roll_deg=1.5, pitch_deg=0.0, timestamp=1.1)
        self.assertEqual(warn.roll_level, "warn")
        self.assertTrue(warn.level_ok)

        alert = mon.update(roll_deg=3.2, pitch_deg=-12.0, timestamp=1.2)
        self.assertEqual(alert.roll_level, "alert")
        self.assertFalse(alert.level_ok)
        self.assertEqual(alert.pitch_zone, "too_low")
        self.assertFalse(alert.pitch_ok)

        high = mon.update(roll_deg=0.0, pitch_deg=6.5, timestamp=1.3)
        self.assertEqual(high.pitch_zone, "too_high")
        self.assertFalse(high.pitch_ok)

        # 零位校准归零
        mon.calibrate_zero()
        cal = mon.update(roll_deg=0.0, pitch_deg=6.5, timestamp=1.4)
        self.assertAlmostEqual(cal.pitch_deg, 0.0, places=2)
        self.assertTrue(cal.all_ok)

    def test_shutter_shock_peak_and_gyro_veto(self):
        mon = HorizonMonitor(HorizonConfig(smoothing_alpha=1.0))
        # 建立稳态基线 1g
        for i in range(4):
            s = mon.update(roll_deg=0.0, pitch_deg=0.0, acc=(0.0, 0.0, 1.0), gyro=(0.0, 0.0, 0.0), timestamp=i * 0.05)
            self.assertFalse(s.shutter_shock)
        # 机械快门短促冲击（无剧烈转动）
        hit = mon.update(roll_deg=0.0, pitch_deg=0.0, acc=(0.0, 0.0, 1.45), gyro=(0.05, 0.0, 0.0), timestamp=0.25)
        self.assertTrue(hit.shutter_shock)
        # 冷却期内不重复触发
        dup = mon.update(roll_deg=0.0, pitch_deg=0.0, acc=(0.0, 0.0, 1.5), gyro=(0.0, 0.0, 0.0), timestamp=0.35)
        self.assertFalse(dup.shutter_shock)
        # 剧烈甩动角速度抑制快门误触
        veto = mon.update(roll_deg=0.0, pitch_deg=0.0, acc=(0.0, 0.0, 1.6), gyro=(5.0, 0.0, 0.0), timestamp=1.0)
        self.assertFalse(veto.shutter_shock)

    def test_horizon_line_endpoints(self):
        p1, p2 = compute_horizon_line_endpoints(320, 200, 100, 0.0, 0.0)
        self.assertEqual(p1, (220, 200))
        self.assertEqual(p2, (420, 200))
        p1_r, p2_r = compute_horizon_line_endpoints(320, 200, 100, 10.0, 0.0)
        self.assertLess(p1_r[1], p2_r[1])


class TestCompositionGuard(unittest.TestCase):
    def test_parse_flat_yolo11_pose_handles_invalid_and_short(self):
        flat = [100, 80, -1, -1, 110, 75, float("nan"), 10]
        pose = parse_yolo11_pose_points(flat)
        self.assertEqual(pose.get(0), (100.0, 80.0))
        self.assertIsNone(pose.get(1))
        self.assertEqual(pose.get(2), (110.0, 75.0))
        self.assertIsNone(pose.get(3))
        self.assertEqual(pose.valid_count(), 2)

    def test_cut_joint_red_alert_and_headroom_and_thirds(self):
        guard = CompositionGuard(CompositionConfig())

        # 理想构图：头顶留白约 17%（仍在 6%–18% 甜区内），眼位靠近左三分交点(0.33, 0.33)，膝盖安全高于底边禁区
        good_pose = parse_yolo11_pose_points(_make_pose_flat(cx=213, head_y=120, knee_y=360, ankle_y=-1))
        good_m = guard.evaluate(good_pose, image_width=640, image_height=480, horizon_ok=True, pitch_ok=True)
        self.assertTrue(good_m.all_green)
        self.assertEqual(good_m.headroom_status, "ok")
        self.assertEqual(good_m.thirds_status, "ok")
        self.assertEqual(good_m.cut_joints, ())

        # 切膝盖红警（底边 6.5% 禁区：y >= 448.8）
        cut_pose = parse_yolo11_pose_points(_make_pose_flat(cx=213, head_y=102, knee_y=456, ankle_y=-1))
        cut_m = guard.evaluate(cut_pose, image_width=640, image_height=480, horizon_ok=True, pitch_ok=True)
        self.assertFalse(cut_m.all_green)
        self.assertIn("左膝", cut_m.cut_joints)
        self.assertIn("右膝", cut_m.cut_joints)

        # 头顶过窄红警（< 6%）
        tight_pose = parse_yolo11_pose_points(_make_pose_flat(cx=213, head_y=38, knee_y=340))
        tight_m = guard.evaluate(tight_pose, image_width=640, image_height=480, horizon_ok=True, pitch_ok=True)
        self.assertEqual(tight_m.headroom_status, "too_tight")
        self.assertFalse(tight_m.all_green)

        # 头顶留白过多（> 18%）
        loose_pose = parse_yolo11_pose_points(_make_pose_flat(cx=213, head_y=190, knee_y=400))
        loose_m = guard.evaluate(loose_pose, image_width=640, image_height=480, horizon_ok=True, pitch_ok=True)
        self.assertEqual(loose_m.headroom_status, "too_loose")
        self.assertFalse(loose_m.all_green)

        # 三分法偏移提示（主体居中偏下）
        center_pose = parse_yolo11_pose_points(_make_pose_flat(cx=320, head_y=102, knee_y=360))
        center_m = guard.evaluate(center_pose, image_width=640, image_height=480, horizon_ok=True, pitch_ok=True)
        self.assertEqual(center_m.thirds_status, "offset")
        self.assertGreater(center_m.thirds_offset or 0.0, 0.12)

    def test_depth_clutter_detects_pole_above_head(self):
        cfg = CompositionConfig()
        # 干净远景：人物头 0.88，背景全 0.15
        clean_depth = [[0.15 for _ in range(32)] for _ in range(24)]
        for r in range(4, 14):
            for c in range(9, 13):
                clean_depth[r][c] = 0.88
        clean = evaluate_depth_clutter(clean_depth, (213, 120), 82, 34, 640, 480, cfg)
        self.assertTrue(clean.evaluated)
        self.assertFalse(clean.alert)
        self.assertFalse(clean.pole_detected)
        self.assertGreater(clean.separation_score, 0.7)

        # 在头顶正上方插一根与头部同深度(0.84)的细长“电线杆”
        pole_depth = [row[:] for row in clean_depth]
        for r in range(0, 5):
            pole_depth[r][11] = 0.84
        pole = evaluate_depth_clutter(pole_depth, (213, 120), 82, 34, 640, 480, cfg)
        self.assertTrue(pole.alert)
        self.assertTrue(pole.pole_detected)
        self.assertIn("电线杆", pole.message)

        # 验证配置 clutter_pole_column_ratio=0.45 生效（不被硬编码 0.55 覆盖）
        pole_half = [row[:] for row in clean_depth]
        pole_half[1][11] = 0.85
        pole_half[2][11] = 0.85
        res_list = evaluate_depth_clutter(pole_half, (213, 120), 82, 34, 640, 480, CompositionConfig(clutter_pole_column_ratio=0.45))
        self.assertTrue(res_list.pole_detected)
        self.assertTrue(res_list.alert)

        # NumPy 向量化快路径与反向语义 closer_is_larger=False
        import numpy as np

        np_pole = np.asarray(pole_half, dtype=np.float32)
        res_np = evaluate_depth_clutter(np_pole, (213, 120), 82, 34, 640, 480, CompositionConfig(clutter_pole_column_ratio=0.45))
        self.assertTrue(res_np.pole_detected)
        self.assertTrue(res_np.alert)
        res_inv = evaluate_depth_clutter(1.0 - np_pole, (213, 120), 82, 34, 640, 480, CompositionConfig(closer_is_larger=False, clutter_pole_column_ratio=0.45))
        self.assertTrue(res_inv.pole_detected)
        self.assertTrue(res_inv.alert)

    def test_auto_shutter_gate_hold_and_cooldown(self):
        gate = AutoShutterGate(CompositionConfig(green_hold_sec=0.4, green_cooldown_sec=2.0))
        self.assertFalse(gate.update(True, 1.0))
        self.assertFalse(gate.update(True, 1.25))
        self.assertTrue(gate.update(True, 1.45))
        self.assertEqual(gate.fire_count, 1)
        # 冷却期内不连拍
        self.assertFalse(gate.update(True, 2.0))
        self.assertFalse(gate.update(True, 2.6))
        # 冷却结束后再次稳定触发
        self.assertFalse(gate.update(True, 3.6))
        self.assertTrue(gate.update(True, 4.1))
        self.assertEqual(gate.fire_count, 2)

    def test_demo_pose_and_depth_clean(self):
        pose, depth = build_demo_pose_and_depth(0.0)
        m = CompositionGuard().evaluate(pose, depth_map=depth, horizon_ok=True, pitch_ok=True)
        self.assertTrue(m.has_person)
        self.assertFalse(m.clutter.alert)


class TestMomentSlateAndHttp(unittest.TestCase):
    def test_csv_formula_injection_and_cmx3600_edl_export(self):
        self.assertEqual(escape_csv_cell("=CMD|' /C calc'!A0"), "'=CMD|' /C calc'!A0")
        self.assertEqual(escape_csv_cell("  +SUM(A1:A2)"), "'  +SUM(A1:A2)")
        self.assertEqual(escape_csv_cell("@evil"), "'@evil")
        self.assertEqual(escape_csv_cell("-2.5"), "'-2.5")
        self.assertEqual(escape_csv_cell(-2.5), "-2.5")
        self.assertEqual(format_timecode(65.5, fps=25), "00:01:05:13")
        self.assertEqual(format_timecode(65.48, fps=25), "00:01:05:12")

        entries = [
            SlateEntry(
                clip_id=1, scene="S01", shot="A01", take=1,
                timecode="00:00:02:00", duration_sec=2.0,
                trigger_source="auto_green", roll_deg=0.3, pitch_deg=-2.1,
                headroom_pct=11.2, thirds_offset=0.04, cut_joints="",
                depth_alert=False, depth_note="干净", verdict="OK",
                advice="=HYPERLINK('http://bad')", note="好镜头",
                image_filename="clip_0001.jpg", created_at="2026-12-25 10:00:00",
            ),
            SlateEntry(
                clip_id=2, scene="S01", shot="A01", take=2,
                timecode="00:00:10:00", duration_sec=3.0,
                trigger_source="func_key", roll_deg=3.5, pitch_deg=5.0,
                headroom_pct=4.0, thirds_offset=0.22, cut_joints="左膝/右膝",
                depth_alert=True, depth_note="电线杆", verdict="NG",
                advice="退后半步抬高仰角", note="切膝盖",
                image_filename="clip_0002.jpg", created_at="2026-12-25 10:00:08",
            ),
        ]
        with tempfile.TemporaryDirectory() as td:
            csv_path = export_slate_csv(entries, Path(td) / "slate.csv")
            raw = csv_path.read_bytes()
            self.assertTrue(raw.startswith(b"\xef\xbb\xbf"))
            rows = list(csv.reader(io.StringIO(raw.decode("utf-8-sig"))))
            self.assertEqual(rows[1][13], "'=HYPERLINK('http://bad')")
            self.assertEqual(rows[2][12], "NG")

            edl_path = export_cmx3600_edl(entries, Path(td) / "slate.edl", title="Demo Shoot", fps=25)
            edl = edl_path.read_text(encoding="utf-8")
            self.assertIn("TITLE: DEMO_SHOOT", edl)
            self.assertIn("FCM: NON-DROP FRAME", edl)
            self.assertIn("00:00:02:00 00:00:04:00", edl)
            self.assertIn("00:00:10:00 00:00:13:00", edl)
            self.assertIn("ResolveColorGreen", edl)
            self.assertIn("ResolveColorRed", edl)

    def test_parse_director_review(self):
        v, adv, note = parse_director_review('```json\n{"verdict":"OK","advice":"保持当前机位","note":"留白舒服"}\n```')
        self.assertEqual((v, adv, note), ("OK", "保持当前机位", "留白舒服"))
        v2, adv2, _ = parse_director_review("NG 机位偏低需要微调")
        self.assertEqual(v2, "NG")
        self.assertIn("机位", adv2)

    def test_slate_manager_async_vlm_and_path_traversal_block(self):
        calls = []
        release_evt = threading.Event()

        class FakeMapClient:
            def chat_vision(self, jpeg, prompt, **kwargs):
                calls.append(kwargs)
                release_evt.wait(timeout=2.0)
                return '{"verdict":"OK","advice":"保持微笑","note":"光线通透"}'

        with tempfile.TemporaryDirectory() as td:
            mgr = MomentSlateManager(td, map_client=FakeMapClient())
            fake_jpg = b"\xff\xd8\xff\xe0demo\xff\xd9"
            entry = mgr.record_moment(
                trigger_source=TriggerSource.FUNC_KEY.value,
                roll_deg=0.5, pitch_deg=-2.0,
                metrics_dict={"headroom_ratio": 0.11, "all_green": True, "cut_joints": [], "advice": "<script>alert(1)</script>"},
                jpeg_bytes=fake_jpg,
                use_vlm=True,
                run_async=True,
            )
            # 异步审片放行前返回快照必须保持 PENDING，且不阻塞主线程
            self.assertEqual(entry.verdict, "PENDING")
            release_evt.set()
            mgr.wait_pending(timeout=3.0)
            self.assertEqual(mgr.entries[0].verdict, "OK")
            self.assertEqual(calls[0]["enable_thinking"], False)

            # 路径穿越防护单测
            secret = Path(td).parent / "outside_secret.csv"
            secret.write_text("TOP_SECRET", encoding="utf-8")
            try:
                for bad in ("../outside_secret.csv", "..%2foutside_secret.csv", "..%252foutside_secret.csv", "sub\\a.csv", "evil.py", "a\x00.csv"):
                    self.assertIsNone(resolve_safe_download_path(Path(td), bad), f"未拦截穿越: {bad}")
                self.assertIsNotNone(resolve_safe_download_path(Path(td), "pinelens_slate.csv"))
                self.assertIsNotNone(resolve_safe_download_path(Path(td), entry.image_filename))
            finally:
                if secret.exists():
                    secret.unlink()

            # 场景名含 ../ 必须在构造时即被清洗，杜绝路径穿越写文件
            evil_parent = Path(td) / "sub_slate"
            evil_mgr = MomentSlateManager(evil_parent, scene="../evil", shot="../../a")
            self.assertNotIn("..", evil_mgr.scene)
            self.assertNotIn("..", evil_mgr.shot)
            evil_entry = evil_mgr.record_moment(
                trigger_source="touch", roll_deg=0.0, pitch_deg=0.0,
                metrics_dict={}, jpeg_bytes=fake_jpg, use_vlm=False,
            )
            self.assertTrue((evil_parent / evil_entry.image_filename).is_file())
            self.assertEqual([p.name for p in Path(td).glob("*.jpg")], [entry.image_filename])

            with create_slate_http_server(mgr, host="127.0.0.1", port=0) as srv:
                code, body, _ = _http_req(f"{srv.base_url}/")
                self.assertEqual(code, 200)
                self.assertNotIn(b"<script>", body)
                code_dl, raw_csv, hdrs = _http_req(f"{srv.base_url}/files/pinelens_slate.csv")
                self.assertEqual(code_dl, 200)
                self.assertTrue(raw_csv.startswith(b"\xef\xbb\xbf"))
                self.assertIn("attachment", hdrs.get("Content-Disposition", ""))
                code_bad, _, _ = _http_req(f"{srv.base_url}/files/..%2F..%2Fetc%2Fpasswd")
                self.assertEqual(code_bad, 403)
                code_py, _, _ = _http_req(f"{srv.base_url}/files/main.py")
                self.assertEqual(code_py, 403)


class TestDirectorToolsHttp(unittest.TestCase):
    def test_auth_strict_bool_and_endpoints(self):
        with tempfile.TemporaryDirectory() as td:
            mon = HorizonMonitor(HorizonConfig(smoothing_alpha=1.0))
            mon.update(roll_deg=0.2, pitch_deg=-3.0, timestamp=1.0)
            guard = CompositionGuard()
            pose, depth = build_demo_pose_and_depth(0.0)
            guard.evaluate(pose, depth_map=depth, horizon_ok=True, pitch_ok=True)
            mgr = MomentSlateManager(td)
            bridge = DirectorStateBridge(horizon_monitor=mon, composition_guard=guard, slate_manager=mgr)

            token = "test-director-token"
            with create_director_server(bridge, host="127.0.0.1", port=0, auth_token=token) as srv:
                # 无令牌 -> 401
                code, _, _ = _http_req(f"{srv.base_url}/pinelens/metrics")
                self.assertEqual(code, 401)
                hdr = {"Authorization": f"Bearer {token}"}
                code_m, raw_m, _ = _http_req(f"{srv.base_url}/pinelens/metrics", headers=hdr)
                self.assertEqual(code_m, 200)
                data_m = json.loads(raw_m.decode("utf-8"))
                self.assertTrue(data_m["ok"])
                self.assertEqual(data_m["horizon"]["roll_deg"], 0.2)

                # 严格布尔：字符串 "false" 必须被 400 拒绝，防止越权开启 HID 快门
                code_bad, _, _ = _http_req(
                    f"{srv.base_url}/pinelens/guide",
                    method="POST",
                    payload={"enable_hid_shutter": "false"},
                    headers=hdr,
                )
                self.assertEqual(code_bad, 400)
                self.assertFalse(guard.config.enable_hid_shutter)

                # 合法指导更新
                # 原子校验：部分字段非法时不得污染任何配置或导演文案
                code_atomic_bad, _, _ = _http_req(
                    f"{srv.base_url}/pinelens/guide",
                    method="POST",
                    payload={"message": "should_not_apply", "headroom_min": 0.25},
                    headers=hdr,
                )
                self.assertEqual(code_atomic_bad, 400)
                self.assertEqual(guard.config.headroom_min, 0.06)
                self.assertEqual(bridge.director_message, "")

                code_g, raw_g, _ = _http_req(
                    f"{srv.base_url}/pinelens/guide",
                    method="POST",
                    payload={"message": "右移半步避开灯杆", "scene": "S02", "shot": "B03", "enable_hid_shutter": False},
                    headers=hdr,
                )
                self.assertEqual(code_g, 200)
                self.assertEqual(json.loads(raw_g.decode("utf-8"))["changed"]["scene"], "S02")

                # 抓拍严格布尔校验
                code_c_bad, _, _ = _http_req(
                    f"{srv.base_url}/pinelens/capture",
                    method="POST",
                    payload={"trigger_hid": "true"},
                    headers=hdr,
                )
                self.assertEqual(code_c_bad, 400)

                code_c, raw_c, _ = _http_req(
                    f"{srv.base_url}/pinelens/capture",
                    method="POST",
                    payload={"source": "o5_tool", "use_vlm": False, "trigger_hid": False},
                    headers=hdr,
                )
                self.assertEqual(code_c, 200)
                self.assertEqual(json.loads(raw_c.decode("utf-8"))["entry"]["scene"], "S02")

                code_s, raw_s, _ = _http_req(f"{srv.base_url}/pinelens/slate", headers=hdr)
                self.assertEqual(code_s, 200)
                self.assertEqual(json.loads(raw_s.decode("utf-8"))["count"], 1)

    def test_main_cli_dry_run_smoke(self):
        import subprocess

        with tempfile.TemporaryDirectory() as td:
            proc = subprocess.run(
                [
                    sys.executable,
                    str(PROJECT_ROOT / "apps" / "pinelens" / "main.py"),
                    "--dry-run",
                    "--no-http",
                    "--slate-dir",
                    td,
                    "--smoke-sec",
                    "0.1",
                ],
                capture_output=True,
                text=True,
                timeout=10,
            )
            self.assertEqual(proc.returncode, 0, f"stderr={proc.stderr}")
            self.assertTrue((Path(td) / "pinelens_slate.csv").is_file())
            self.assertTrue((Path(td) / "pinelens_slate.edl").is_file())

    def test_dynamic_hid_shutter_lazy_init(self):
        from unittest.mock import patch

        from apps.pinelens.main import PineLensApp

        with tempfile.TemporaryDirectory() as td:
            app = PineLensApp(dry_run=False, enable_http=False, enable_hid_shutter=False, slate_dir=td)
            self.assertIsNone(app._hid_bridge)
            app.comp_cfg.enable_hid_shutter = True
            taps = []

            class FakeHid:
                def __init__(self, dry_run=False):
                    self.dry_run = dry_run

                def tap_combo(self, mod, key, sleep_fn=None):
                    taps.append((mod, key))

            with patch("apps.pinelens.main.HidBridge", FakeHid):
                self.assertTrue(app._maybe_fire_hid_shutter())
            self.assertEqual(len(taps), 1)
            self.assertEqual(taps[0][1], 0x80)

    def test_slate_workbench_html_zero_cdn_and_guard_lamps(self):
        from apps.pinelens.main import _guard_lamp_statuses, render_lens_frame
        from apps.pinelens.moment_slate import _render_slate_html
        from pinecore.ui import THEME

        with tempfile.TemporaryDirectory() as td:
            mgr = MomentSlateManager(td)
            mgr.record_moment(
                trigger_source="touch",
                roll_deg=0.4,
                pitch_deg=-2.0,
                metrics_dict={"all_green": True, "headroom_ratio": 0.12, "advice": "<b>safe</b>"},
                jpeg_bytes=b"\xff\xd8\xff\xe0jpg\xff\xd9",
                use_vlm=False,
            )
            page = _render_slate_html(mgr)
            # 暗色电影工作台核心控件完整
            for token in (
                "kpi-total",
                "kpi-ok",
                "kpi-ng",
                "kpi-rate",
                "data-filter=\"OK\"",
                "data-filter=\"NG\"",
                "auto-poll",
                "lightbox",
                "Escape",
                "copy-btn",
                "@media(max-width:768px)",
                "pinelens_slate.csv",
                "pinelens_slate.edl",
                "/api/slate",
            ):
                self.assertIn(token, page)
            # 零外网依赖且不含未转义恶意标签或原始 <script> 字面串
            self.assertNotIn("http://", page)
            self.assertNotIn("https://", page)
            self.assertNotIn("<script>", page)
            self.assertNotIn("<b>safe</b>", page)
            self.assertIn("&lt;b&gt;safe&lt;/b&gt;", page)
            self.assertNotIn("innerHTML", page)

        # 4 颗构图守门指示灯状态覆盖
        hs = HorizonMonitor(HorizonConfig(smoothing_alpha=1.0)).update(roll_deg=0.2, pitch_deg=-2.0, timestamp=1.0)
        pose, depth = build_demo_pose_and_depth(0.0)
        metrics = CompositionGuard().evaluate(pose, depth_map=depth, horizon_ok=hs.level_ok, pitch_ok=hs.pitch_ok)
        lamps = dict(_guard_lamp_statuses(hs, metrics))
        self.assertEqual(set(lamps.keys()), {"水平", "留白", "关节", "背景"})
        self.assertEqual(lamps["水平"], THEME["ok"])
        self.assertEqual(lamps["背景"], THEME["ok"])
        lamps_empty = dict(_guard_lamp_statuses(None, None))
        self.assertTrue(all(c == THEME["muted"] for c in lamps_empty.values()))

        # PC 环境 render_lens_frame 安全 no-op
        render_lens_frame(
            object(),
            None,
            hs,
            metrics,
            build_ui_buttons(),
            scene_label="S01-A01",
            slate_count=1,
            slate_port=8783,
            director_msg="",
            depth_enabled=True,
            is_demo=True,
            green_progress=0.5,
            fps=10.0,
        )


if __name__ == "__main__":
    unittest.main()
