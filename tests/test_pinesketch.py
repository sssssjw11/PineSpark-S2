"""PineSketch 纯 PC 单元测试（零硬件依赖）。"""

from __future__ import annotations

import math
import sys
import unittest
from pathlib import Path

import numpy as np

PROJECT_ROOT = Path(__file__).resolve().parent.parent
if str(PROJECT_ROOT) not in sys.path:
    sys.path.insert(0, str(PROJECT_ROOT))

from apps.pinesketch.gaze_asd import (  # noqa: E402
    GazeAsdConfig,
    GazeAsdGate,
    compute_lip_opening,
    estimate_head_gaze,
    parse_face_landmarks_flat,
)
from apps.pinesketch.main import INFO_RECT, VIEW_RECT, build_ui_buttons  # noqa: E402
from apps.pinesketch.paper_tracker import (  # noqa: E402
    IncrementalInkTracker,
    PaperTracker,
    compute_homography,
    detect_paper_quad,
    invert_homography,
    load_demo_canvas,
    map_point,
    order_quad_points,
)
from apps.pinesketch.physics_sandbox import (  # noqa: E402
    PhysicsConfig,
    PhysicsWorld,
    extract_collision_grid,
)
from apps.pinesketch.ui_compiler import (  # noqa: E402
    ALLOWED_ACTIONS,
    HoverTriggerController,
    PaperControl,
    compile_boxes_offline,
    extract_index_fingertip_2d,
    parse_compiled_ui,
)
from tools import deploy_board  # noqa: E402


def _make_face_478(
    *,
    yaw_shift_px: float = 0.0,
    pitch_drop_delta: float = 0.0,
    lip_open_px: float = 2.0,
) -> list[float]:
    """构造 478 点扁平 2D 人脸数组（956 项），精确设定视线与唇开合。"""
    pts = [(100.0, 100.0)] * 478
    pts[10] = (200.0, 60.0)                         # forehead
    pts[152] = (200.0, 260.0)                       # chin (face_h=200)
    pts[33] = (140.0, 130.0)                        # left eye outer
    pts[133] = (172.0, 130.0)                       # left eye inner
    pts[362] = (228.0, 130.0)                       # right eye inner
    pts[263] = (260.0, 130.0)                       # right eye outer (eye_cx=200, eye_span=120)
    pts[1] = (200.0 + yaw_shift_px, 198.0 + pitch_drop_delta)  # nose tip (neutral drop = 68/200=0.34)
    pts[61] = (170.0, 226.0)                        # mouth left
    pts[291] = (230.0, 226.0)                       # mouth right (width=60)
    pts[13] = (200.0, 226.0 - lip_open_px * 0.5)    # lip upper inner
    pts[14] = (200.0, 226.0 + lip_open_px * 0.5)    # lip lower inner
    flat: list[float] = []
    for x, y in pts:
        flat.extend([x, y])
    return flat


class TestPineSketchPackagingAndDemo(unittest.TestCase):
    def test_app_manifest_icon_demo_canvas_and_deploy_bundle(self):
        app_dir = PROJECT_ROOT / "apps" / "pinesketch"
        meta = deploy_board.validate_app_dir(app_dir)
        self.assertEqual(meta["id"], "pinespark_sketch")
        icon = app_dir / "icon.png"
        self.assertTrue(icon.is_file())
        self.assertTrue(icon.read_bytes().startswith(b"\x89PNG\r\n\x1a\n"))
        demo = app_dir / "assets" / "demo_canvas.png"
        self.assertTrue(demo.is_file())
        self.assertTrue(demo.read_bytes().startswith(b"\x89PNG\r\n\x1a\n"))

        summary = deploy_board.deploy_app("pinesketch", root_dir=PROJECT_ROOT, dry_run=True)
        self.assertEqual(summary["app_id"], "pinespark_sketch")
        for f in ("main.py", "paper_tracker.py", "ui_compiler.py", "physics_sandbox.py", "gaze_asd.py", "assets/demo_canvas.png", "icon.png"):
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


class TestPaperTracker(unittest.TestCase):
    def test_homography_roundtrip_and_quad_order(self):
        pts = [(500, 380), (120, 90), (490, 100), (100, 390)]
        ordered = order_quad_points(pts)
        self.assertEqual(tuple(ordered[0]), (120, 90))
        self.assertEqual(tuple(ordered[2]), (500, 380))
        dst = [(0, 0), (639, 0), (639, 479), (0, 479)]
        h = compute_homography(ordered, dst)
        h_inv = invert_homography(h)
        u, v = map_point(h, 300, 240)
        x_back, y_back = map_point(h_inv, u, v)
        self.assertAlmostEqual(x_back, 300.0, delta=0.5)
        self.assertAlmostEqual(y_back, 240.0, delta=0.5)

    def test_demo_canvas_auto_detect_and_offline_boxes(self):
        demo = load_demo_canvas()
        self.assertIsNotNone(demo)
        quad = detect_paper_quad(demo)
        self.assertIsNotNone(quad)
        tracker = PaperTracker(canvas_w=640, canvas_h=480)
        tf, warped, ink_mask, _ev = tracker.process_frame(demo, 1.0)
        self.assertIsNotNone(tf)
        self.assertEqual(warped.shape[:2], (480, 640))
        self.assertGreater(int(np.count_nonzero(ink_mask)), 1000)

        compiled = compile_boxes_offline(warped)
        self.assertEqual(len(compiled.controls), 4, f"实际识别框数={len(compiled.controls)}, {compiled.controls}")

    def test_incremental_ink_debounce_600ms(self):
        ink = np.zeros((100, 100), dtype=np.uint8)
        trk = IncrementalInkTracker(min_change_ratio=0.01, stability_ratio=0.004, settle_ms=600.0)
        e0 = trk.update(ink, 0.0)
        self.assertFalse(e0.should_recompile)
        # 笔迹仍在增长 -> 不触发，且持续重置稳定计时
        ink1 = ink.copy()
        ink1[10:20, 10:30] = 255  # 2%
        e1 = trk.update(ink1, 0.2)
        self.assertTrue(e1.pending_recompile)
        self.assertFalse(e1.should_recompile)

        ink2 = ink1.copy()
        ink2[10:20, 30:45] = 255
        e2 = trk.update(ink2, 0.5)
        self.assertFalse(e2.should_recompile)

        # 稳定未满 600ms 不触发
        e3 = trk.update(ink2, 0.9)
        self.assertTrue(e3.pending_recompile)
        self.assertFalse(e3.should_recompile)

        # 稳定 >= 600ms 触发一次重编译并刷新基线
        e4 = trk.update(ink2, 1.25)
        self.assertTrue(e4.should_recompile)
        self.assertEqual(trk.recompile_count, 1)

        # 无新变化不重复触发
        e5 = trk.update(ink2, 2.0)
        self.assertFalse(e5.should_recompile)

        # 低速持续落笔防抖：每帧新增 0.15% (< stability_ratio 0.2%)，持续 1.2s 不得提前触发重编译
        slow_mask = np.zeros((100, 100), dtype=np.uint8)
        trk_slow = IncrementalInkTracker(min_change_ratio=0.004, stability_ratio=0.002, settle_ms=600.0)
        trk_slow.update(slow_mask, 0.0)
        for i in range(1, 25):
            slow_mask[10:13, (i - 1) * 5 : i * 5] = 255
            ev_s = trk_slow.update(slow_mask, i * 0.05)
            self.assertFalse(ev_s.should_recompile, f"低速持续画线在 t={i * 0.05:.2f}s 提前误触发")

    def test_degenerate_manual_quad_rejected(self):
        trk = PaperTracker(canvas_w=640, canvas_h=480)
        with self.assertRaises(ValueError):
            trk.set_manual_quad([(0, 0), (10, 0), (20, 0), (30, 0)])
        with self.assertRaises(ValueError):
            compute_homography([(0, 0), (10, 0), (20, 0), (30, 0)], [(0, 0), (639, 0), (639, 479), (0, 479)])


class TestUiCompilerAndHover(unittest.TestCase):
    def test_parse_compiled_ui_blocks_unlisted_actions(self):
        raw = """```json
        {
          "controls": [
            {"label": "播放", "bbox": [50, 100, 250, 300], "action": "play_pause", "confidence": 0.96},
            {"label": "黑客", "bbox": [300, 100, 500, 300], "action": "rm -rf /", "confidence": 0.99},
            {"label": "越权", "bbox": [550, 100, 750, 300], "action": "powershell_exec", "confidence": 0.99},
            {"label": "小爱", "bbox": [780, 100, 960, 300], "action": "lx04_next", "confidence": 0.91}
          ]
        }
        ```"""
        res = parse_compiled_ui(raw, canvas_w=640, canvas_h=480)
        self.assertEqual([c.action for c in res.controls], ["play_pause", "lx04_next"])
        self.assertEqual(res.rejected_actions, ["rm -rf /", "powershell_exec"])
        self.assertTrue(all(c.action in ALLOWED_ACTIONS for c in res.controls))

    def test_extract_index_fingertip_skips_box_and_depth(self):
        # 8 个手框角点 + 21*(x, y, rel_depth)
        flat = [1.0, 2.0, 3.0, 4.0, 5.0, 6.0, 7.0, 8.0]
        for i in range(21):
            flat.extend([100.0 + i * 5, 200.0 + i * 3, 9999.0])
        tip = extract_index_fingertip_2d(flat)
        self.assertEqual(tip, (140.0, 224.0))
        self.assertIsNone(extract_index_fingertip_2d([1.0, 2.0, 3.0]))

    def test_hover_mapping_350ms_trigger_and_cooldown(self):
        # 单应性透视：原图 x,y 放大 2 倍 -> 纸面 u,v = x/2, y/2
        src = [(0, 0), (1280, 0), (1280, 960), (0, 960)]
        dst = [(0, 0), (640, 0), (640, 480), (0, 480)]
        h = compute_homography(src, dst)

        fired = []
        ctrl = PaperControl("c1", "下一曲", (100, 100, 220, 220), "next_track", "hid")
        hover = HoverTriggerController(hover_ms=350.0, cooldown_sec=0.8, executor=lambda s: fired.append(s.action_id) or True)

        # 食指原图坐标 (320, 320) -> 纸面 (160, 160) 落在框内
        uv = map_point(h, 320, 320)
        self.assertIsNone(hover.update(uv, [ctrl], 1.0))
        self.assertIsNone(hover.update(uv, [ctrl], 1.25))
        hit = hover.update(uv, [ctrl], 1.38)
        self.assertIsNotNone(hit)
        self.assertEqual(fired, ["next_track"])
        self.assertEqual(len(hover.ripples), 1)
        # 冷却期内不连发
        self.assertIsNone(hover.update(uv, [ctrl], 1.6))
        self.assertIsNone(hover.update(uv, [ctrl], 2.0))


class TestPhysicsSandbox(unittest.TestCase):
    def test_platform_support_ink_bridge_rescue_and_imu_gravity(self):
        grid = np.zeros((48, 64), dtype=bool)
        # 左侧起始平台
        grid[30:32, 4:22] = True
        # 右侧终点平台（中间 22..38 为断桥深渊）
        grid[30:32, 38:60] = True

        world = PhysicsWorld(grid, config=PhysicsConfig(auto_ai=False), spawn_xy=(12.0, 24.0), goal_xy=(50.0, 27.0))
        for _ in range(90):
            world.step(1.0 / 60.0)
        self.assertTrue(world.player.grounded)
        self.assertLess(world.player.y, 30.0)

        # 在断桥处添画新墨迹踏板，并把小人置于新平台位置上方，确认支撑 + 若压住则挤出逃生
        new_grid = grid.copy()
        new_grid[28:30, 22:38] = True
        # 刻意模拟新画墨迹穿过小人身体 -> 必须自动向上挤出不卡死
        new_grid[int(world.player.y) : int(world.player.y) + 2, 10:15] = True
        old_y = world.player.y
        world.update_grid(new_grid)
        self.assertLessEqual(world.player.y, old_y)

        # IMU 倾斜改变重力方向
        gx_r, gy_r = world.set_gravity_from_imu(30.0)
        self.assertGreater(gx_r, 0.0)
        self.assertGreater(gy_r, 0.0)
        x_before = world.player.x
        for _ in range(45):
            world.step(1.0 / 60.0)
        self.assertGreater(world.player.x, x_before)

    def test_extract_collision_grid_from_ink(self):
        gray = np.full((240, 320), 250, dtype=np.uint8)
        gray[160:176, 40:280] = 15
        g = extract_collision_grid(gray, grid_w=64, grid_h=48)
        self.assertTrue(g[33, 20])
        self.assertFalse(g[10, 20])

    def test_demo_canvas_sandbox_has_no_ghost_text_walls_and_ai_reaches_goal(self):
        demo = load_demo_canvas()
        self.assertIsNotNone(demo)
        trk = PaperTracker(canvas_w=640, canvas_h=480)
        _tf, _warped, ink, _ev = trk.process_frame(demo, 1.0)
        self.assertIsNotNone(ink)
        grid = extract_collision_grid(ink, grid_w=96, grid_h=72, input_is_ink_mask=True)
        # 确保淡灰 GOAL / START 标注不会变成阻挡物（row 41..42 原先是 GOAL 幽灵墙）
        self.assertFalse(bool(np.any(grid[40:43, 75:92])))
        world = PhysicsWorld(grid, spawn_xy=(16.0, 49.0), goal_xy=(80.0, 41.2))
        for _ in range(420):
            world.step(1.0 / 60.0)
            if world.player.goals_reached > 0:
                break
        self.assertGreaterEqual(world.player.goals_reached, 1)
        self.assertEqual(world.player.respawns, 0)


class TestGazeAsdGate(unittest.TestCase):
    def test_looking_and_lip_active_triggers_but_draw_or_side_talk_stays_muted(self):
        gate = GazeAsdGate(GazeAsdConfig(activate_sec=0.35, release_sec=0.5))

        # 场景 1：低头画画 + 嘴部说话动 -> 零误触发
        for i in range(18):
            lip = 2.0 if i % 2 == 0 else 16.0
            st = gate.update_raw(_make_face_478(yaw_shift_px=0.0, pitch_drop_delta=45.0, lip_open_px=lip), i * 0.05)
            self.assertFalse(st.looking_at_cam)
            self.assertFalse(st.voice_active)

        # 场景 2：转头与旁人说话（大偏航） -> 零误触发
        gate.reset()
        for i in range(18):
            lip = 2.0 if i % 2 == 0 else 16.0
            st = gate.update_raw(_make_face_478(yaw_shift_px=42.0, pitch_drop_delta=0.0, lip_open_px=lip), i * 0.05)
            self.assertFalse(st.looking_at_cam)
            self.assertFalse(st.voice_active)

        # 场景 3：正视镜头但闭嘴发呆 -> 零误触发
        gate.reset()
        for i in range(18):
            st = gate.update_raw(_make_face_478(yaw_shift_px=0.0, pitch_drop_delta=0.0, lip_open_px=2.0), i * 0.05)
            self.assertTrue(st.looking_at_cam)
            self.assertFalse(st.lip_active)
            self.assertFalse(st.voice_active)

        # 场景 4：抬头直视镜头 + 明显开口唇动持续 >= activate_sec -> 精准激活
        gate.reset()
        activated = False
        for i in range(20):
            lip = 2.0 if i % 2 == 0 else 18.0
            st = gate.update_raw(_make_face_478(yaw_shift_px=2.0, pitch_drop_delta=0.0, lip_open_px=lip), i * 0.05)
            if st.voice_active:
                activated = True
        self.assertTrue(activated)

        # 场景 5（回归防误触）：低头画画时嘴动说话 -> 突然抬头闭嘴看屏幕 -> 绝不得残留误触发
        gate.reset()
        for i in range(12):
            lip = 2.0 if i % 2 == 0 else 18.0
            gate.update_raw(_make_face_478(yaw_shift_px=0.0, pitch_drop_delta=45.0, lip_open_px=lip), i * 0.05)
        for i in range(12, 28):
            st = gate.update_raw(_make_face_478(yaw_shift_px=0.0, pitch_drop_delta=0.0, lip_open_px=2.0), i * 0.05)
            self.assertFalse(st.voice_active, f"抬头闭嘴后在 t={i * 0.05:.2f}s 因旧唇动滑窗误触发")

        # 场景 6：非有限时间戳防御
        st_nan = gate.update_raw(_make_face_478(), float("nan"))
        self.assertFalse(st_nan.has_face)

    def test_parse_face_landmarks_478_3d_and_short(self):
        flat_3d = [0.0] * (478 * 3)
        flat_3d[1 * 3] = 201.0
        flat_3d[1 * 3 + 1] = 199.0
        lms = parse_face_landmarks_flat(flat_3d)
        self.assertEqual(len(lms), 478)
        self.assertEqual(lms[1], (201.0, 199.0))
        self.assertIsNone(estimate_head_gaze(parse_face_landmarks_flat([1.0, 2.0])))
        self.assertIsNone(compute_lip_opening(parse_face_landmarks_flat([])))

        # 验证歪头（Roll 30°）正对镜头不会产生假偏航角
        base = _make_face_478(yaw_shift_px=0.0, pitch_drop_delta=0.0, lip_open_px=2.0)
        cx, cy = 200.0, 160.0
        ang = math.radians(30.0)
        ca, sa = math.cos(ang), math.sin(ang)
        rotated = []
        for i in range(0, len(base), 2):
            dx, dy = base[i] - cx, base[i + 1] - cy
            rotated.extend([cx + dx * ca - dy * sa, cy + dx * sa + dy * ca])
        yaw_r, pitch_r = estimate_head_gaze(parse_face_landmarks_flat(rotated))
        self.assertAlmostEqual(yaw_r, 0.0, delta=0.5)
        self.assertAlmostEqual(pitch_r, 0.0, delta=0.5)

    def test_main_cli_dry_run_smoke(self):
        import subprocess

        for mode in ("ui", "sandbox", "gaze"):
            proc = subprocess.run(
                [
                    sys.executable,
                    str(PROJECT_ROOT / "apps" / "pinesketch" / "main.py"),
                    "--dry-run",
                    "--demo-paper",
                    "--mode",
                    mode,
                    "--smoke-sec",
                    "0.1",
                ],
                capture_output=True,
                text=True,
                timeout=10,
            )
            self.assertEqual(proc.returncode, 0, f"mode={mode}, stderr={proc.stderr}")

    def test_source_badge_mapping_and_mode_status(self):
        from apps.pinesketch.main import SketchMode, format_compile_source_label, initial_status_for_mode

        self.assertEqual(format_compile_source_label("offline_contours"), "离线识别")
        self.assertEqual(format_compile_source_label("vlm"), "VLM编译")
        self.assertEqual(format_compile_source_label("demo"), "内置示范")
        self.assertEqual(format_compile_source_label(""), "就绪")
        self.assertNotIn("示范纸", initial_status_for_mode(SketchMode.GAZE))
        self.assertIn("视线", initial_status_for_mode(SketchMode.GAZE))
        self.assertIn("重力", initial_status_for_mode(SketchMode.SANDBOX))

    def test_perf_demo_cache_vectorized_grid_and_surface_segments(self):
        from apps.pinesketch.main import PineSketchApp, SketchMode, render_sketch_frame
        from apps.pinesketch.physics_sandbox import compute_surface_segments

        # 1. 降采样白纸检测映射回 640×480 原图坐标
        demo = load_demo_canvas()
        self.assertIsNotNone(demo)
        quad = detect_paper_quad(demo, detect_width=320, detect_height=240)
        self.assertIsNotNone(quad)
        self.assertGreater(float(quad[2, 0] - quad[0, 0]), 300.0)
        self.assertGreater(float(quad[2, 1] - quad[0, 1]), 220.0)

        # 2. 向量化 extract_collision_grid 与朴素双重循环逐格 100% 一致
        rng = np.random.default_rng(42)
        mask = (rng.random((480, 640)) > 0.78).astype(np.uint8) * 255
        fast_grid = extract_collision_grid(mask, grid_w=96, grid_h=72, input_is_ink_mask=True)
        ink = (mask > 127).astype(np.float32)
        ref_grid = np.zeros((72, 96), dtype=bool)
        for r in range(72):
            y0 = int(r * 480 / 72)
            y1 = max(y0 + 1, int((r + 1) * 480 / 72))
            for c in range(96):
                x0 = int(c * 640 / 96)
                x1 = max(x0 + 1, int((c + 1) * 640 / 96))
                ref_grid[r, c] = float(np.mean(ink[y0:y1, x0:x1])) >= 0.22
        np.testing.assert_array_equal(fast_grid, ref_grid)

        # 3. compute_surface_segments 合并线段正确性
        tiny = np.zeros((5, 8), dtype=bool)
        tiny[2, 1:5] = True  # 上表面 row=2, [1, 5)
        tiny[3, 1:5] = True  # 内部实体不计为上表面
        tiny[3, 6:8] = True  # 上表面 row=3, [6, 8)
        tiny[0, 0:3] = True  # row=0 无上一行，与旧渲染逻辑一致不计
        segs = compute_surface_segments(tiny)
        self.assertEqual(segs, [(2, 1, 5), (3, 6, 8)])

        # 4. 静态 DEMO 缓存仅构建一次，reset 后可重建
        app = PineSketchApp(mode=SketchMode.SANDBOX, dry_run=True, demo_paper=True)
        c1 = app._get_or_build_demo_cache(1.0)
        c2 = app._get_or_build_demo_cache(2.0)
        self.assertIsNotNone(c1)
        self.assertIs(c1, c2)
        app._rebuild_sandbox(c1.ink_mask)
        self.assertGreater(len(app._surface_segments), 0)
        app._reset_demo_cache()
        c3 = app._get_or_build_demo_cache(3.0)
        self.assertIsNot(c1, c3)

        # 5. render_sketch_frame PC 环境安全 no-op
        render_sketch_frame(
            object(),
            None,
            SketchMode.SANDBOX,
            app.controls,
            app.hover,
            app.world,
            None,
            app.buttons,
            finger_canvas_xy=None,
            is_demo_paper=True,
            status_text="ok",
            ink_pending=False,
            compile_source="demo",
            fps=9.5,
            now_ts=1.0,
            roll_deg=0.0,
            surface_segments=app._surface_segments,
            player_trail=[(16.0, 49.0)],
            lip_history=[0.05, 0.12],
        )


if __name__ == "__main__":
    unittest.main()
