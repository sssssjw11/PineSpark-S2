"""PineDive（手机版硬件 Skydive / 致敬开源 Freefall）全面单元测试。"""

from __future__ import annotations

import json
import sys
import urllib.error
import urllib.request
from pathlib import Path

import numpy as np
import pytest

ROOT_DIR = Path(__file__).resolve().parent.parent
if str(ROOT_DIR) not in sys.path:
    sys.path.insert(0, str(ROOT_DIR))

from apps.pinedive.action_dsl import (  # noqa: E402
    ActionParseError,
    StreamingActionParser,
    parse_action_line,
    redact_action_for_log,
)
from apps.pinedive.companion_server import (  # noqa: E402
    COMPANION_HTML,
    create_companion_web_server,
    create_mcp_http_server,
)
from apps.pinedive.decider_planner import BigPlanner, FastDecider  # noqa: E402
from apps.pinedive.main import PineDiveApp, build_ui_buttons  # noqa: E402
from apps.pinedive.phone_bridge import PhoneBridge, PhoneGeometry, UiElement  # noqa: E402
from apps.pinedive.privacy_shield import apply_privacy_blackout, detect_sensitive_regions  # noqa: E402
from apps.pinedive.session_brain import DiveMode, DiveState, DoubleTapStopDetector, SessionBrain  # noqa: E402
from pinecore.ui import SCREEN_HEIGHT, SCREEN_WIDTH  # noqa: E402


def _http_json(url: str, *, method: str = "GET", body=None, headers=None):
    data = json.dumps(body).encode("utf-8") if body is not None else None
    hdrs = dict(headers or {})
    if data is not None:
        hdrs.setdefault("Content-Type", "application/json")
    req = urllib.request.Request(url, data=data, method=method, headers=hdrs)
    try:
        with urllib.request.urlopen(req, timeout=5.0) as resp:
            return resp.status, json.loads(resp.read().decode("utf-8"))
    except urllib.error.HTTPError as exc:
        return exc.code, json.loads(exc.read().decode("utf-8"))


def test_action_dsl_streaming_clamp_and_redaction():
    a_tap = parse_action_line("tap 1200 -5")
    assert a_tap is not None and a_tap.norm_x == 1000 and a_tap.norm_y == 0

    a_press = parse_action_line("press #6")
    assert a_press is not None and a_press.target_element == 6

    a_pw = parse_action_line('type #2 "123456"')
    assert a_pw is not None
    assert "***" in redact_action_for_log(a_pw, is_password_target=True)

    with pytest.raises(ActionParseError):
        parse_action_line("exec_shell rm -rf /")

    parser = StreamingActionParser()
    assert parser.feed('point #2 "订阅"') == []
    got1 = parser.feed('\narrow 500 500 800 120\nbad_verb 1 2\n')
    assert [a.verb for a in got1] == ["point", "arrow"]
    assert parser.rejected_lines == ["bad_verb 1 2"]
    tail = parser.flush()
    assert tail == []


def test_privacy_shield_blackout_regions():
    blank = np.full((640, 360, 3), 200, dtype=np.uint8)
    # 密码管理器必须整帧涂黑
    pm_regs = detect_sensitive_regions((), 360, 640, current_package="com.bitwarden.mobile")
    res_pm = apply_privacy_blackout(blank, pm_regs)
    assert res_pm.redaction_count == 1
    assert np.mean(res_pm.masked_image[10:200, 10:200]) < 1.0

    # 普通 App 中的密码框 + 底部 35% 软键盘区遮罩
    pw_el = UiElement(2, "支付密码", "", "id/pw", (24, 234, 336, 294), (500, 412), is_password=True)
    regs = detect_sensitive_regions([pw_el], 360, 640, current_package="com.example.bank", mask_keyboard_zone=True)
    res = apply_privacy_blackout(blank, regs)
    assert res.redaction_count == 2
    assert np.mean(res.masked_image[242:250, 150:220]) == 0.0
    assert np.mean(res.masked_image[500:600, 100:250]) == 0.0
    # 原图不可被原地篡改
    assert int(blank[245, 180, 0]) == 200


def test_phone_geometry_and_synthetic_screen():
    for w, h in ((1080, 2400), (2208, 1768)):
        geom = PhoneGeometry(width=w, height=h)
        px, py = geom.norm_to_px(500, 750)
        nx, ny = geom.px_to_norm(px, py)
        assert abs(nx - 500) <= 2 and abs(ny - 750) <= 2

    bridge = PhoneBridge(dry_run=True)
    obs = bridge.capture_observation(scene_hint="bank_login")
    assert obs.source == "demo_phone" and obs.bgr_image.shape == (640, 360, 3)
    assert any(el.is_password for el in obs.elements)


def test_decider_and_planner_split():
    decider = FastDecider()
    assert decider.is_addressed_to_agent("嗯")[0] is False
    assert decider.is_addressed_to_agent("帮我关掉自动续费")[0] is True

    pw_el = UiElement(2, "密码", "", "id/pw", (0, 0, 10, 10), (50, 50), is_password=True)
    send_el = UiElement(6, "发送", "Send", "id/send", (0, 0, 10, 10), (50, 50))
    assert decider.assess_action_risk(parse_action_line("press #2"), [pw_el])[0] == "confirm"
    assert decider.assess_action_risk(parse_action_line("press #6"), [send_el])[0] == "confirm"
    assert decider.assess_action_risk(parse_action_line('open "alipays://pay"'), [])[0] == "confirm"
    assert decider.assess_action_risk(parse_action_line("arrow 0 0 100 100"), [])[0] == "safe"

    img_a = np.zeros((100, 100, 3), dtype=np.uint8)
    img_b = np.full((100, 100, 3), 255, dtype=np.uint8)
    chg1, g1 = decider.is_frame_changed(None, img_a)
    chg2, g2 = decider.is_frame_changed(g1, img_a)
    chg3, _ = decider.is_frame_changed(g2, img_b)
    assert chg1 is True and chg2 is False and chg3 is True

    # Mock MapClient 验证 enable_thinking=False
    seen = {}

    class _FakeMap:
        def chat_vision(self, jpeg, prompt, **kwargs):
            seen.update(kwargs)
            return 'point #2 "订阅"\nsay "点第2项"'

    planner = BigPlanner(_FakeMap())
    lines = list(planner.stream_plan(b"\xff\xd8\xff\xd9", "订阅", [], "guide"))
    assert seen.get("enable_thinking") is False
    assert any("point #2" in ln for ln in lines)


def test_session_brain_four_modes_and_triple_stop():
    flashed = []
    brain = SessionBrain(PhoneBridge(dry_run=True), initial_mode=DiveMode.GUIDE, fill_light_fn=lambda: flashed.append(True))

    # DRIVE 未解锁必须拒切
    assert brain.set_mode(DiveMode.DRIVE)["ok"] is False
    brain.set_allow_drive(True)
    assert brain.set_mode(DiveMode.DRIVE)["ok"] is True

    # GUIDE 模式只画不点：操控动作必须被拒
    brain.set_mode(DiveMode.GUIDE)
    brain.run_utterance("", demo_key="wechat_send", force_demo=True)
    snap_g = brain.snapshot()
    assert snap_g.rejected_count >= 1 and snap_g.state == DiveState.GUIDING

    # BACKGROUND 模式遇微信“发送”必须挂起强确认
    brain.set_mode(DiveMode.BACKGROUND)
    res_wait = brain.run_utterance("", demo_key="wechat_send", force_demo=True)
    assert res_wait.get("awaiting_confirmation") is True
    assert brain.state == DiveState.AWAITING_CONFIRM
    assert brain.confirm(approved=True)["ok"] is True

    # 隐私网银场景必产生 >=1 个涂黑区域
    brain.run_utterance("", demo_key="privacy_guard", force_demo=True)
    assert brain.snapshot().privacy_redactions >= 1

    # Esc×2 / Fn×2（1s 窗）双按急停
    dt = DoubleTapStopDetector(1.0)
    assert dt.tap(10.0) is False
    assert dt.tap(10.6) is True
    assert dt.tap(12.5) is False

    # IMU 甩机急停 + B25 闪灯
    assert brain.feed_imu((0.0, 0.0, 1.0), (0.0, 0.0, 0.0), 1.0) is False
    assert brain.feed_imu((2.9, 0.0, 0.0), (0.0, 0.0, 0.0), 1.1) is False
    assert brain.feed_imu((2.9, 0.0, 0.0), (0.0, 0.0, 0.0), 1.25) is True
    assert brain.state == DiveState.STOPPED and len(flashed) == 1


def test_companion_web_and_mcp_servers():
    # 零外网 CDN 红线（仅允许标准本地 W3C SVG 命名空间标识）
    scrubbed_html = COMPANION_HTML.replace("http://www.w3.org/2000/svg", "")
    assert "http://" not in scrubbed_html and "https://" not in scrubbed_html
    assert "innerHTML" not in COMPANION_HTML

    brain = SessionBrain(PhoneBridge(dry_run=True), initial_mode=DiveMode.BACKGROUND)
    web = create_companion_web_server(brain, host="127.0.0.1", port=0)
    mcp = create_mcp_http_server(brain, host="127.0.0.1", port=0, auth_token="pd-tok")
    with web, mcp:
        # :8786 伴侣控制台
        with urllib.request.urlopen(f"http://127.0.0.1:{web.port}/", timeout=5.0) as r:
            assert r.status == 200 and "PineDive" in r.read().decode("utf-8")
        with urllib.request.urlopen(f"http://127.0.0.1:{web.port}/api/screen.jpg", timeout=5.0) as r:
            jpg = r.read()
            assert r.status == 200 and jpg.startswith(b"\xff\xd8")
        code, tk = _http_json(f"http://127.0.0.1:{web.port}/api/task", method="POST", body={"demo_key": "wechat_send"})
        assert code == 200 and tk["awaiting_confirmation"] is True
        code, bad = _http_json(f"http://127.0.0.1:{web.port}/api/confirm", method="POST", body={"approved": "false"})
        assert code == 400 and "invalid_bool" in bad["error"]
        code, ok = _http_json(f"http://127.0.0.1:{web.port}/api/confirm", method="POST", body={"approved": True})
        assert code == 200 and ok["ok"] is True

        # :18786 MCP HTTP Server
        code, _ = _http_json(f"http://127.0.0.1:{mcp.port}/pinedive/status")
        assert code == 401
        hdr = {"Authorization": "Bearer pd-tok"}
        code, st = _http_json(f"http://127.0.0.1:{mcp.port}/pinedive/status", headers=hdr)
        assert code == 200 and st["ok"] is True
        code, pt = _http_json(f"http://127.0.0.1:{mcp.port}/pinedive/point", method="POST", body={"x": 500, "y": 500, "label": "点这里"}, headers=hdr)
        assert code == 200 and pt["ok"] is True
        code, sp = _http_json(f"http://127.0.0.1:{mcp.port}/pinedive/stop", method="POST", body={}, headers=hdr)
        assert code == 200 and sp["stopped"] is True


def test_pinedive_layout_and_dry_run():
    mid, bot = build_ui_buttons()
    all_b = mid + bot
    assert len(mid) == 5 and len(bot) == 4
    for i, a in enumerate(all_b):
        assert 0 <= a.x < a.x2 <= SCREEN_WIDTH and 0 <= a.y < a.y2 <= SCREEN_HEIGHT
        for b in all_b[i + 1 :]:
            assert a.x2 <= b.x or b.x2 <= a.x or a.y2 <= b.y or b.y2 <= a.y

    app_inst = PineDiveApp(dry_run=True, mode="guide", demo_key="guide_renew", smoke_sec=0.1, enable_http=False, enable_web=False)
    assert app_inst.run() == 0
    app_inst.handle_action("next_demo")
    app_inst.handle_action("mode_bg")
    app_inst.handle_action("stop")
    assert app_inst.brain.state == DiveState.STOPPED
