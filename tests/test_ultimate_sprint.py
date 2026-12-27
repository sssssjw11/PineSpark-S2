"""十全十美极致升级单测：PineCore 遥测手势倒计时、PineHome 2.0、PineSketch 2.0、PineLink 2.1、PineMood、PineLockOn。"""

from __future__ import annotations

import ast
import json
import re
import subprocess
import sys
import urllib.error
import urllib.request
from pathlib import Path
from typing import Any, Dict

import pytest

PROJECT_ROOT = Path(__file__).resolve().parent.parent
if str(PROJECT_ROOT) not in sys.path:
    sys.path.insert(0, str(PROJECT_ROOT))

from apps.pinehome.home_server import HOME_HTML, PineHomeServer  # noqa: E402
from apps.pinelink.adb_engine import WirelessAdbEngine  # noqa: E402
from apps.pinelink.hid_engine import AndroidHidEngine, BleHidStatusProbe, DualPhoneTransport  # noqa: E402
from apps.pinelink.safety_guard import SafetyGuard  # noqa: E402
from apps.pinelink.skydrive_hub import SKYDRIVE_HTML, SkyDriveVault, create_skydrive_server  # noqa: E402
from apps.pinelockon.lockon_server import LOCKON_HTML, PineLockOnServer  # noqa: E402
from apps.pinelockon.main import PineLockOnApp  # noqa: E402
from apps.pinelockon.sentinel_engine import LockOnSentinel  # noqa: E402
from apps.pinemood.emotion_engine import DemoEmotionGenerator, MoodStateMachine, parse_classifier_result  # noqa: E402
from apps.pinemood.main import PineMoodApp  # noqa: E402
from apps.pinesketch.main import PineSketchApp, SketchMode  # noqa: E402
from apps.pinesketch.ui_compiler import build_mijia_demo_controls  # noqa: E402
from pinecore.mijia_bridge import MijiaBridge, MijiaSession, parse_natural_command  # noqa: E402
from pinecore.telemetry import BoardTelemetry  # noqa: E402
from pinecore.ui import APP_ACCENTS, ConfirmCountdown, TouchGestureTracker  # noqa: E402


# ---------------------------------------------------------------------------
# 1. PineCore: 遥测 / 手势防连点滑动长按 / 10s 确认倒计时
# ---------------------------------------------------------------------------


def test_board_telemetry_and_ui_accents(tmp_path: Path) -> None:
    tfile = tmp_path / "temp"
    mfile = tmp_path / "meminfo"
    tfile.write_text("72500\n", encoding="utf-8")
    mfile.write_text("MemTotal: 457728 kB\nMemAvailable: 262144 kB\n", encoding="utf-8")

    tel = BoardTelemetry(
        interval_sec=2.0,
        thermal_paths=(str(tfile),),
        meminfo_path=str(mfile),
        enable_wifi_probe=False,
    )
    snap = tel.sample(now=10.0)
    assert snap.cpu_temp_c == 72.5
    assert snap.mem_avail_mb == 256
    txt, col = snap.temp_badge()
    assert txt == "72°C" and col == (245, 158, 11)  # 65..78°C 琥珀预警

    # 高温珊瑚红
    tfile.write_text("81000\n", encoding="utf-8")
    hot_txt, hot_col = tel.sample(now=13.0).temp_badge()
    assert hot_txt == "81°C" and hot_col == (239, 68, 68)
    assert "pinemood" in APP_ACCENTS and "pinelockon" in APP_ACCENTS


def test_touch_gesture_tracker_and_confirm_countdown() -> None:
    g = TouchGestureTracker(swipe_px=60.0, long_press_sec=0.6, debounce_sec=0.14)
    # 按住不松不会连续触发 tap
    assert g.update(100, 100, True, now=0.0) is None
    assert g.update(102, 101, True, now=0.1) is None
    ev = g.update(102, 101, False, now=0.2)
    assert ev is not None and ev.kind == "tap"

    # 左滑 / 右滑
    assert g.update(300, 200, True, now=1.0) is None
    assert g.update(200, 205, True, now=1.1) is None
    ev_l = g.update(200, 205, False, now=1.2)
    assert ev_l is not None and ev_l.kind == "swipe_left"

    assert g.update(100, 200, True, now=2.0) is None
    assert g.update(220, 210, True, now=2.1) is None
    ev_r = g.update(220, 210, False, now=2.2)
    assert ev_r is not None and ev_r.kind == "swipe_right"

    # 长按仅触发一次，抬起不再触发 tap
    assert g.update(150, 150, True, now=3.0) is None
    ev_lp = g.update(154, 152, True, now=3.7)
    assert ev_lp is not None and ev_lp.kind == "long_press"
    assert g.update(154, 152, False, now=3.8) is None

    # 10s 倒计时自动过期
    cd = ConfirmCountdown(10.0)
    cd.arm({"kind": "device", "id": "d1"}, now=100.0)
    assert cd.active and 5.9 <= cd.remaining(now=104.0) <= 6.1
    assert cd.check_expired(now=109.0) is False
    assert cd.check_expired(now=110.1) is True
    assert not cd.active


# ---------------------------------------------------------------------------
# 2. PineHome 2.0: 真实状态批量回读 / 自然语言控全屋 / 氛围预设 / :8787
# ---------------------------------------------------------------------------


def test_mijia_prop_get_natural_command_and_mood_preset(tmp_path: Path) -> None:
    class _FakeResp:
        def __init__(self, body: bytes) -> None:
            self._body = body

        def read(self) -> bytes:
            return self._body

        def __enter__(self):
            return self

        def __exit__(self, *_a):
            return None

    def fake_opener(req: urllib.request.Request, timeout: float = 10.0):
        if "/miotspec/prop/get" in req.full_url:
            return _FakeResp(
                json.dumps(
                    {
                        "code": 0,
                        "result": [
                            {"did": "demo_living_light", "siid": 2, "piid": 1, "code": 0, "value": False},
                            {"did": "demo_living_light", "siid": 2, "piid": 2, "code": 0, "value": 33},
                            {"did": "demo_living_ac", "siid": 2, "piid": 4, "code": 0, "value": 23.0},
                        ],
                    }
                ).encode("utf-8")
            )
        raise AssertionError(f"unexpected URL {req.full_url}")

    bridge = MijiaBridge(auth_path=tmp_path / "none.json", auto_load_session=False, opener=fake_opener)
    # 测试在线批量回读 /miotspec/prop/get
    bridge.session = MijiaSession(user_id="123456", ssecurity="MDEyMzQ1Njc4OWFiY2RlZg==", service_token="tok")
    bridge.mode = "live"
    updated = bridge.sync_device_states()
    assert updated == 3
    assert bridge.get_device("demo_living_light").power_on is False  # type: ignore[union-attr]
    assert bridge.get_device("demo_living_light").brightness == 33  # type: ignore[union-attr]
    assert bridge.get_device("demo_living_ac").temperature == 23.0  # type: ignore[union-attr]

    # 切回演示态验证自然语言解析与安全护栏
    bridge.mode = "demo"
    bridge.session = None
    assert parse_natural_command("客厅灯 40%", bridge.devices, bridge.scenes)["action"] == "set_brightness"  # type: ignore[index]
    r1 = bridge.execute_natural_command("客厅灯 40%", source="web")
    assert r1.ok and bridge.get_device("demo_living_light").brightness == 40  # type: ignore[union-attr]

    r2 = bridge.execute_natural_command("客厅空调 24度", source="web")
    assert r2.ok and bridge.get_device("demo_living_ac").temperature == 24.0  # type: ignore[union-attr]

    r3 = bridge.execute_natural_command("打开门锁", source="web")
    assert not r3.ok and r3.blocked

    # 氛围预设严禁改动插座/门锁
    plug_before = bridge.get_device("demo_desk_plug").power_on  # type: ignore[union-attr]
    lock_before = bridge.get_device("demo_front_lock").power_on  # type: ignore[union-attr]
    r4 = bridge.apply_mood_preset("sleep", source="pinemood")
    assert r4.ok
    assert bridge.get_device("demo_living_light").power_on is False  # type: ignore[union-attr]
    assert bridge.get_device("demo_desk_plug").power_on is plug_before  # type: ignore[union-attr]
    assert bridge.get_device("demo_front_lock").power_on is lock_before  # type: ignore[union-attr]


def test_pinehome_server_command_route_and_html_safety(tmp_path: Path) -> None:
    assert "innerHTML" not in HOME_HTML
    assert not re.search(r'https?://(?!www\.w3\.org/)', HOME_HTML)
    bridge = MijiaBridge(auth_path=tmp_path / "none.json", auto_load_session=False)
    srv = PineHomeServer(bridge, host="127.0.0.1", port=0)
    base = srv.start()
    try:
        def _post(path: str, body: Dict[str, Any]):
            req = urllib.request.Request(
                f"{base}{path}",
                data=json.dumps(body).encode("utf-8"),
                method="POST",
                headers={"Content-Type": "application/json"},
            )
            try:
                with urllib.request.urlopen(req, timeout=5) as r:
                    return r.status, json.loads(r.read().decode("utf-8"))
            except urllib.error.HTTPError as e:
                return e.code, json.loads(e.read().decode("utf-8"))

        c1, d1 = _post("/api/command", {"text": "客厅灯 55%", "confirmed": False})
        assert c1 == 200 and d1["ok"]
        c2, d2 = _post("/api/command", {"text": "打开门锁", "confirmed": "false"})
        assert c2 == 403 and d2["blocked"]
    finally:
        srv.stop()


# ---------------------------------------------------------------------------
# 3. PineSketch 2.0 示范纸切换 & PineLink 2.1 Quick Clip
# ---------------------------------------------------------------------------


def test_pinesketch_mijia_demo_cycle() -> None:
    mijia_ctrls = build_mijia_demo_controls()
    assert [c.action for c in mijia_ctrls] == [
        "mijia_light_toggle",
        "mijia_fan_toggle",
        "mijia_curtain_toggle",
        "mijia_scene_movie",
    ]
    app = PineSketchApp(mode=SketchMode.UI, dry_run=True, demo_paper=False)
    app.handle_action("toggle_demo")
    assert app.use_demo_paper and app.demo_preset == "office"
    app.handle_action("toggle_demo")
    assert app.use_demo_paper and app.demo_preset == "mijia"
    app.handle_action("toggle_demo")
    assert not app.use_demo_paper


def test_pinelink_quick_clip_api_and_html_safety(tmp_path: Path) -> None:
    assert "innerHTML" not in SKYDRIVE_HTML
    assert not re.search(r'https?://(?!www\.w3\.org/)', SKYDRIVE_HTML)
    vault = SkyDriveVault(tmp_path / "vault")
    adb = WirelessAdbEngine(dry_run=True, state_path=None)
    hid = AndroidHidEngine(dry_run=True)
    dual = DualPhoneTransport(adb, hid, ble_probe=BleHidStatusProbe(which_fn=lambda _x: None), dry_run=True)
    guard = SafetyGuard(dual, dry_run=True)
    srv = create_skydrive_server(vault, guard, host="127.0.0.1", port=0)
    with srv:
        base = f"http://127.0.0.1:{srv.port}"
        req = urllib.request.Request(
            f"{base}/api/clips",
            data=json.dumps({"text": "取件码 6-2-9901"}).encode("utf-8"),
            method="POST",
            headers={"Content-Type": "application/json"},
        )
        with urllib.request.urlopen(req, timeout=5) as r:
            assert r.status == 200
        with urllib.request.urlopen(f"{base}/api/clips", timeout=5) as r:
            clips = json.loads(r.read().decode("utf-8"))["clips"]
            assert len(clips) == 1 and "6-2-9901" in clips[0]["text"]
        del_req = urllib.request.Request(f"{base}/api/clips", method="DELETE")
        with urllib.request.urlopen(del_req, timeout=5) as r:
            assert json.loads(r.read().decode("utf-8"))["removed"] == 1


# ---------------------------------------------------------------------------
# 4. PineMood (第 9 新物种): 隐私 AST 红线 + EMA/滞回/冷却 + CLI 冒烟
# ---------------------------------------------------------------------------


def test_pinemood_privacy_ast_and_state_machine() -> None:
    # 硬红线：apps/pinemood 严禁导入 MapClient / map_client
    for py_file in (PROJECT_ROOT / "apps" / "pinemood").glob("*.py"):
        tree = ast.parse(py_file.read_text(encoding="utf-8"), filename=str(py_file))
        for node in ast.walk(tree):
            if isinstance(node, ast.ImportFrom) and node.module and "map_client" in node.module:
                raise AssertionError(f"PineMood 禁止导入 map_client: {py_file}")
            if isinstance(node, ast.Import):
                for alias in node.names:
                    assert "map_client" not in alias.name

    parsed = parse_classifier_result([(3, 0.8), (6, 0.2)])
    assert parsed["happy"] > parsed["neutral"]

    fsm = MoodStateMachine(ema_alpha=0.6, hold_sec=2.0, cooldown_sec=10.0)
    gen = DemoEmotionGenerator("party")
    # 持续快乐触发一次自动切换，之后 10s 冷却内不再重复触发
    s0 = fsm.update(gen.sample(0.0), 0.0, face_detected=True)
    assert not s0.should_auto_apply
    s1 = fsm.update(gen.sample(0.5), 0.5, face_detected=True)  # EMA 首帧进入 party 候选
    assert not s1.should_auto_apply and s1.recommended_mood == "party"
    s2 = fsm.update(gen.sample(1.6), 1.6, face_detected=True)
    assert not s2.should_auto_apply and s2.hold_progress > 0.3
    s3 = fsm.update(gen.sample(2.7), 2.7, face_detected=True)
    assert s3.should_auto_apply and s3.recommended_mood == "party"
    fsm.mark_applied("party", 2.7)
    s4 = fsm.update(gen.sample(5.0), 5.0, face_detected=True)
    assert not s4.should_auto_apply and s4.cooldown_left > 5.0

    proc = subprocess.run(
        [sys.executable, str(PROJECT_ROOT / "apps" / "pinemood" / "main.py"), "--dry-run", "--auto", "--demo-mood", "relax"],
        capture_output=True,
        text=True,
        timeout=10,
    )
    assert proc.returncode == 0, proc.stderr
    inst = PineMoodApp(auto_mode=True, demo_mood="party", dry_run=True)
    assert inst.apply_mood("relax", now=1.0) is True


# ---------------------------------------------------------------------------
# 5. PineLockOn (第 10 新物种): 四维哨兵 + :8788 API + CLI 冒烟
# ---------------------------------------------------------------------------


def test_pinelockon_four_dimension_sentinel_and_server() -> None:
    # 1) 溢锅膨胀 >= 1.42x
    s = LockOnSentinel(preset="boil_watch", confirm_frames=2, cooldown_sec=4.0)
    s.arm((240, 180, 120, 120), now=0.0)
    assert s.update((200, 140, 180, 180), 0.9, now=1.0).new_alert is None
    st_swell = s.update((200, 140, 180, 180), 0.9, now=1.2)
    assert st_swell.new_alert is not None and st_swell.new_alert.kind == "swelled"

    # 2) 桌面防盗位移 >= 38px
    s2 = LockOnSentinel(preset="desk_guard", confirm_frames=2, cooldown_sec=4.0)
    s2.arm((240, 180, 100, 100), now=0.0)
    s2.update((295, 180, 100, 100), 0.9, now=1.0)
    assert s2.update((295, 180, 100, 100), 0.9, now=1.2).new_alert.kind == "moved"  # type: ignore[union-attr]

    # 3) 萌宠越出电子围栏
    s3 = LockOnSentinel(preset="pet_fence", confirm_frames=2, cooldown_sec=4.0)
    s3.arm((260, 200, 80, 80), now=0.0)
    s3.update((560, 200, 80, 80), 0.9, now=1.0)
    assert s3.update((560, 200, 80, 80), 0.9, now=1.2).new_alert.kind == "fence_breach"  # type: ignore[union-attr]

    # 4) 目标连续丢失
    s4 = LockOnSentinel(preset="desk_guard", confirm_frames=2, cooldown_sec=4.0)
    s4.arm((240, 180, 100, 100), now=0.0)
    lost_alert = None
    for i in range(7):
        st_l = s4.update(None, 0.0, now=1.0 + i * 0.1)
        if st_l.new_alert is not None:
            lost_alert = st_l.new_alert
    assert lost_alert is not None and lost_alert.kind == "lost"

    # :8788 Web 安全与接口校验
    assert "innerHTML" not in LOCKON_HTML
    assert not re.search(r'https?://(?!www\.w3\.org/)', LOCKON_HTML)
    app_inst = PineLockOnApp(preset="boil_watch", dry_run=True, enable_web=False)
    srv = PineLockOnServer(
        get_state_fn=app_inst._state_dict,
        get_jpeg_fn=lambda: b"\xff\xd8\xff\xd9",
        on_action_fn=app_inst._handle_web_action,
        host="127.0.0.1",
        port=0,
    )
    base = srv.start()
    try:
        with urllib.request.urlopen(f"{base}/api/state", timeout=5) as r:
            assert json.loads(r.read().decode("utf-8"))["preset"] == "boil_watch"
        req = urllib.request.Request(
            f"{base}/api/preset",
            data=json.dumps({"preset": "desk_guard"}).encode("utf-8"),
            method="POST",
            headers={"Content-Type": "application/json"},
        )
        with urllib.request.urlopen(req, timeout=5) as r:
            assert json.loads(r.read().decode("utf-8"))["ok"] is True
        assert app_inst.sentinel.preset == "desk_guard"
    finally:
        srv.stop()

    proc = subprocess.run(
        [sys.executable, str(PROJECT_ROOT / "apps" / "pinelockon" / "main.py"), "--dry-run", "--demo-alert"],
        capture_output=True,
        text=True,
        timeout=10,
    )
    assert proc.returncode == 0, proc.stderr
