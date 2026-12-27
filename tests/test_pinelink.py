"""PineLink（松果安卓跨端 AI 语音副驾）全面单元测试。"""

from __future__ import annotations

import base64
import json
import sys
import urllib.error
import urllib.request
from pathlib import Path
from types import SimpleNamespace
from urllib.parse import quote

import pytest

ROOT_DIR = Path(__file__).resolve().parent.parent
if str(ROOT_DIR) not in sys.path:
    sys.path.insert(0, str(ROOT_DIR))

from apps.pinelink.adb_engine import (  # noqa: E402
    KEYCODE_BACK,
    KEYCODE_HOME,
    WirelessAdbEngine,
    find_node,
    parse_ui_xml,
    safe_join_under,
    validate_host_port,
    validate_intent_uri,
    validate_media_filename,
    validate_pair_code,
)
from apps.pinelink.hid_engine import (  # noqa: E402
    AndroidHidEngine,
    BleHidStatusProbe,
    DualPhoneTransport,
    probe_usb_udc_attached,
)
from apps.pinelink.main import PineLinkApp, build_ui_buttons  # noqa: E402
from apps.pinelink.o5_tools import create_link_o5_server  # noqa: E402
from apps.pinelink.safety_guard import LinkState, SafetyGuard, audit_step  # noqa: E402
from apps.pinelink.voice_planner import (  # noqa: E402
    DEMO_SCENARIOS,
    PhoneActionStep,
    VoiceVisionPlanner,
    build_demo_plan,
    filter_plan_dict,
    plan_offline,
)
from pinecore.hid_bridge import (  # noqa: E402
    BTN_LEFT,
    HidBridge,
    RecordingTransport,
    decode_keyboard_report,
    decode_touchpad_report,
)
from pinecore.ui import SCREEN_HEIGHT, SCREEN_WIDTH  # noqa: E402


class _FakeRunner:
    def __init__(self, handler=None) -> None:
        self.calls = []
        self._handler = handler

    def __call__(self, argv, timeout=12.0):
        self.calls.append(list(argv))
        if self._handler is not None:
            return self._handler(argv)
        return SimpleNamespace(returncode=0, stdout="ok", stderr="")


def _http_json(url: str, *, method: str = "GET", body=None, headers=None):
    data = json.dumps(body).encode("utf-8") if body is not None else None
    req_headers = dict(headers or {})
    if data is not None:
        req_headers.setdefault("Content-Type", "application/json")
    req = urllib.request.Request(url, data=data, method=method, headers=req_headers)
    try:
        with urllib.request.urlopen(req, timeout=5.0) as resp:
            return resp.status, json.loads(resp.read().decode("utf-8"))
    except urllib.error.HTTPError as exc:
        return exc.code, json.loads(exc.read().decode("utf-8"))


# ---------------- ADB 引擎测试 ----------------

def test_adb_validation_and_injection_guards():
    assert validate_host_port("192.168.31.88:37123") == ("192.168.31.88", 37123)
    assert validate_host_port("phone.local:5555") == ("phone.local", 5555)
    for bad in ("-s:5555", "192.168.1.1;id:5555", "192.168.1.1:0", "192.168.1.1:70000", "bad host:5555", "192.168.1.1"):
        with pytest.raises(ValueError):
            validate_host_port(bad)

    assert validate_pair_code("123456") == "123456"
    for bad_code in ("12345", "abcdef", "1234567", "12 345"):
        with pytest.raises(ValueError):
            validate_pair_code(bad_code)

    assert validate_intent_uri("https://s.m.taobao.com/h5?q=abc").startswith("https://")
    for bad_uri in ("file:///etc/passwd", "javascript:alert(1)", "intent://foo\nbar", "noscheme"):
        with pytest.raises(ValueError):
            validate_intent_uri(bad_uri)

    assert validate_media_filename("IMG_2026.jpg") == "IMG_2026.jpg"
    for bad_name in ("../evil.jpg", "a/b.jpg", "a\\b.jpg", ".hidden.jpg", "shell.sh", ""):
        with pytest.raises(ValueError):
            validate_media_filename(bad_name)


def test_adb_pair_connect_persist_and_intents(tmp_path):
    state_file = tmp_path / "adb_state.json"

    def fake_handler(argv):
        if "connect" in argv:
            return SimpleNamespace(returncode=0, stdout="connected to 192.168.31.99:41234", stderr="")
        if "devices" in argv:
            return SimpleNamespace(returncode=0, stdout="List of devices attached\n192.168.31.99:41234\tdevice\n", stderr="")
        return SimpleNamespace(returncode=0, stdout="Starting: Intent", stderr="")

    runner = _FakeRunner(fake_handler)
    eng = WirelessAdbEngine(runner=runner, which_fn=lambda _b: "/usr/bin/adb", state_path=state_file)
    assert eng.pair("192.168.31.99:37000", "654321").ok
    assert eng.connect("192.168.31.99:41234").ok
    saved = json.loads(state_file.read_text(encoding="utf-8"))
    assert saved == {"last_target": "192.168.31.99:41234"}
    assert "654321" not in state_file.read_text(encoding="utf-8")

    st = eng.probe_status()
    assert st.installed and st.connected and st.target == "192.168.31.99:41234"

    # 中文淘宝、导航、名片、短信、双通道输入
    r_tb = eng.open_taobao_search("机械键盘")
    assert r_tb.ok and quote("机械键盘", safe="") in " ".join(r_tb.cmd)
    r_nav = eng.open_navigation("中关村软件园")
    assert r_nav.ok and "geo:0,0?q=" in " ".join(r_nav.cmd)
    r_ct = eng.open_insert_contact("林致远", "138-0013-8000", company="PineSpark")
    assert r_ct.ok and "13800138000" in " ".join(r_ct.cmd)
    r_sms = eng.open_sms_compose("13900139000", "取件码 4-2-8819")
    assert r_sms.ok and "smsto:13900139000" in " ".join(r_sms.cmd)

    r_asc = eng.input_text_safe("hello world")
    assert r_asc.channel == "adb_ascii" and "hello%sworld" in " ".join(r_asc.cmd)
    r_zh = eng.input_text_safe("你好松果")
    expected_b64 = base64.b64encode("你好松果".encode("utf-8")).decode("ascii")
    assert r_zh.channel == "adb_b64" and expected_b64 in " ".join(r_zh.cmd)

    stops = eng.emergency_stop_home()
    assert len(stops) == 2
    assert str(KEYCODE_BACK) in stops[0].cmd
    assert str(KEYCODE_HOME) in stops[1].cmd


def test_adb_ui_xml_and_photo_sync_guards(tmp_path):
    xml = (
        "UI hierchary dumped to: /dev/tty\n"
        '<hierarchy rotation="0">'
        '<node text="立即购买" content-desc="" resource-id="com.app:id/buy" bounds="[100,200][500,320]" />'
        '<node text="" content-desc="确认支付" resource-id="com.app:id/pay" bounds="[10,10][90,90]" />'
        '<node text="坏节点" bounds="invalid" />'
        "</hierarchy>"
    )
    nodes = parse_ui_xml(xml)
    assert len(nodes) == 2
    hit = find_node(nodes, "立即购买")
    assert hit is not None and hit.center == (300, 260)
    assert find_node(nodes, "pay") is not None

    # 防路径穿越
    backup_dir = tmp_path / "photos"
    backup_dir.mkdir()
    assert safe_join_under(backup_dir, "ok.jpg").parent == backup_dir.resolve()
    with pytest.raises(ValueError):
        safe_join_under(backup_dir, "../escape.jpg")

    def sync_handler(argv):
        if "shell" in argv and "ls -1t" in argv[-1]:
            return SimpleNamespace(returncode=0, stdout="GOOD_1.jpg\n../EVIL.jpg\nnotes.txt\nGOOD_2.png\n", stderr="")
        return SimpleNamespace(returncode=0, stdout="ok", stderr="")

    eng = WirelessAdbEngine(runner=_FakeRunner(sync_handler), which_fn=lambda _b: "/usr/bin/adb", state_path=None)
    res_bak = eng.backup_recent_photos(backup_dir, limit=5)
    assert res_bak.ok and res_bak.files == ("GOOD_1.jpg", "GOOD_2.png")

    # 推送根目录外文件必须被拒
    outside = tmp_path / "outside.jpg"
    outside.write_bytes(b"fake")
    res_bad = eng.push_photo_to_phone(outside, backup_dir)
    assert not res_bad.ok and "越界" in res_bad.message

    inside = backup_dir / "shot.jpg"
    inside.write_bytes(b"fake")
    res_ok = eng.push_photo_to_phone(inside, backup_dir)
    assert res_ok.ok and res_ok.files == ("shot.jpg",)


# ---------------- HID 与双引擎路由测试 ----------------

def test_hid_engine_and_ble_probe(tmp_path):
    # UDC 探针
    udc_dir = tmp_path / "udc" / "gadget0"
    udc_dir.mkdir(parents=True)
    (udc_dir / "state").write_text("configured\n", encoding="utf-8")
    assert probe_usb_udc_attached(tmp_path / "udc") is True
    (udc_dir / "state").write_text("not attached\n", encoding="utf-8")
    assert probe_usb_udc_attached(tmp_path / "udc") is False

    # 蓝牙探针正常与降级
    def bt_handler(argv, timeout=2.5):
        if argv[1] == "show":
            return SimpleNamespace(returncode=0, stdout="Controller CC:82:7B:33:81:3D (public)\n\tPowered: yes\n")
        return SimpleNamespace(returncode=0, stdout="Device AA:BB:CC:DD:EE:FF Pixel 9\n")

    bt_st = BleHidStatusProbe(runner=bt_handler, which_fn=lambda _x: "/usr/bin/bluetoothctl").probe()
    assert bt_st.adapter_present and bt_st.powered and bt_st.mac_address == "CC:82:7B:33:81:3D"
    assert bt_st.paired_devices == ("Pixel 9",)

    bt_missing = BleHidStatusProbe(which_fn=lambda _x: None).probe()
    assert not bt_missing.adapter_present and "降级" in bt_missing.detail

    # HID 帧合法性
    rec = RecordingTransport()
    hid = AndroidHidEngine(bridge=HidBridge(transport=rec, dry_run=True), dry_run=True)
    hid.go_home()
    hid.go_back()
    hid.media_next()
    hid.emergency_stop_home()
    assert len(rec.keyboard_reports) >= 8
    for rep in rec.keyboard_reports:
        mod, keys = decode_keyboard_report(rep)
        assert 0 <= mod <= 0xFF and len(keys) <= 6

    frames = hid.swipe_norm(0.5, 0.8, 0.5, 0.2, steps=5)
    assert frames == 8  # start(0) + down + 5 move + up
    assert len(rec.touchpad_reports) == 8
    btn_down, _x, y_down, _w = decode_touchpad_report(rec.touchpad_reports[1])
    btn_up, _x2, y_up, _w2 = decode_touchpad_report(rec.touchpad_reports[-1])
    assert btn_down == BTN_LEFT and btn_up == 0 and y_down > y_up


def test_dual_transport_routing_and_degrade():
    # ADB 未安装时 auto 模式自动降级至 HID
    adb = WirelessAdbEngine(which_fn=lambda _x: None, state_path=None)
    rec = RecordingTransport()
    hid = AndroidHidEngine(bridge=HidBridge(transport=rec, dry_run=True), dry_run=True)
    bt = BleHidStatusProbe(which_fn=lambda _x: None)
    dual = DualPhoneTransport(adb, hid, ble_probe=bt, mode="auto", udc_probe_fn=lambda: True)

    lbl, _tone = dual.active_engine_label()
    assert lbl == "HID降级"
    r1 = dual.execute_step(PhoneActionStep("swipe_up", "上滑", {}, preferred_engine="adb"))
    assert r1["ok"] and r1["channel"] == "hid"
    r2 = dual.execute_step(PhoneActionStep("taobao_search", "搜同款", {"query": "耳机"}, preferred_engine="adb"))
    assert not r2["ok"] and "ADB" in r2.get("degraded_hint", "")
    assert dual.cycle_mode() == "adb"
    assert dual.cycle_mode() == "hid"
    assert dual.cycle_mode() == "auto"


# ---------------- 规划器与安全门控测试 ----------------

def test_voice_planner_offline_demo_and_whitelist():
    for sc in DEMO_SCENARIOS:
        p = build_demo_plan(sc)
        assert p.is_demo and len(p.steps) >= 1

    assert plan_offline("淘宝搜同款蓝牙音箱").steps[0].action == "taobao_search"
    assert plan_offline("导航到首都机场").steps[0].action == "navigate"
    assert plan_offline("转发取件码 3-1-2244 给 13800138001").steps[0].action == "send_sms"
    assert plan_offline("存名片 叫张三 13912345678").steps[0].action == "insert_contact"
    assert plan_offline("打开微信付款码").steps[0].action == "open_payment"
    assert plan_offline("下一首").steps[0].action == "media_next"
    assert plan_offline("拍照").steps[0].action == "camera_shutter"
    assert plan_offline("备份最近相册").steps[0].action == "backup_photos"

    # VLM 恶意越权动作必须被剔除
    filtered = filter_plan_dict(
        {
            "title": "测试",
            "steps": [
                {"action": "rm_rf_system", "label": "恶意指令", "params": {}},
                {"action": "go_home", "label": "回桌面", "params": {}, "preferred_engine": "hid"},
            ],
        }
    )
    assert filtered.rejected_actions == ("rm_rf_system",)
    assert [s.action for s in filtered.steps] == ["go_home"]

    # Mock MapClient 验证 enable_thinking=False
    seen = {}

    class _FakeMap:
        def chat_vision(self, jpeg, prompt, **kwargs):
            seen.update(kwargs)
            return '```json\n{"intent_name":"nav","title":"路牌导航","detected_object":"路牌","steps":[{"action":"navigate","label":"去园区","params":{"destination":"软件园"}}]}\n```'

    planner = VoiceVisionPlanner(_FakeMap())
    vp = planner.plan_from_vision(b"\xff\xd8\xff\xd9", utterance="帮我导航")
    assert seen.get("enable_thinking") is False
    assert vp.source == "vision" and vp.steps[0].action == "navigate"


def test_safety_guard_high_risk_and_imu_shake():
    adb = WirelessAdbEngine(dry_run=True, state_path=None)
    hid = AndroidHidEngine(dry_run=True)
    dual = DualPhoneTransport(adb, hid, ble_probe=BleHidStatusProbe(which_fn=lambda _x: None), dry_run=True)
    flashed = []
    guard = SafetyGuard(dual, dry_run=True, fill_light_fn=lambda: flashed.append(True))

    # 即使伪造 low/False，敏感词或高危动作仍必须强制确认
    sneaky = audit_step(PhoneActionStep("open_url", "查看账单", {"note": "输入银行卡密码"}, risk_level="low", requires_confirm=False))
    assert sneaky.risk_level == "high" and sneaky.requires_confirm is True

    guard.submit_plan(build_demo_plan("pickup"))
    assert guard.state == LinkState.CONFIRM_REQUIRED
    blocked = guard.execute(confirmed=False)
    assert not blocked["ok"] and blocked["awaiting_confirmation"] is True

    done = guard.execute(confirmed=True)
    assert done["ok"] and guard.state == LinkState.DONE

    # IMU 两次强震动触发甩机急停 + 补光灯短闪
    assert guard.feed_imu((0.0, 0.0, 1.0), (0.0, 0.0, 0.0), 1.0) is False
    assert guard.feed_imu((2.8, 0.0, 0.0), (0.0, 0.0, 0.0), 1.1) is False
    assert guard.feed_imu((2.9, 0.0, 0.0), (0.0, 0.0, 0.0), 1.25) is True
    assert guard.state == LinkState.ABORTED and len(flashed) == 1


# ---------------- O5 HTTP Tool Server 测试 ----------------

def test_o5_http_endpoints_strict_bool_and_auth():
    adb = WirelessAdbEngine(dry_run=True, state_path=None)
    hid = AndroidHidEngine(dry_run=True)
    dual = DualPhoneTransport(adb, hid, ble_probe=BleHidStatusProbe(which_fn=lambda _x: None), dry_run=True)
    guard = SafetyGuard(dual, dry_run=True)
    srv = create_link_o5_server(guard, host="127.0.0.1", port=0, auth_token="secret-tok")
    with srv:
        base = srv.base_url
        # 鉴权失败 401
        code, _ = _http_json(f"{base}/pinelink/status")
        assert code == 401

        auth = {"Authorization": "Bearer secret-tok"}
        code, st = _http_json(f"{base}/pinelink/status", headers=auth)
        assert code == 200 and st["ok"] is True

        # 方法错误 405
        code, _ = _http_json(f"{base}/pinelink/status", method="POST", body={}, headers=auth)
        assert code == 405

        # 高危剧本入单
        code, vc = _http_json(f"{base}/pinelink/vision_command", method="POST", body={"demo": True, "scenario": "contact"}, headers=auth)
        assert code == 200 and vc["state"] == "confirm_required"

        # 字符串 "false" 严禁绕过确认！
        code, bad_bool = _http_json(f"{base}/pinelink/confirm", method="POST", body={"confirmed": "false"}, headers=auth)
        assert code == 400 and "invalid_bool" in bad_bool["error"]

        # confirmed: false 必须拦截返回 409
        code, wait = _http_json(f"{base}/pinelink/confirm", method="POST", body={"confirmed": False}, headers=auth)
        assert code == 409 and wait["awaiting_confirmation"] is True

        # confirmed: true 放行
        code, ok_res = _http_json(f"{base}/pinelink/confirm", method="POST", body={"confirmed": True}, headers=auth)
        assert code == 200 and ok_res["ok"] is True

        # quick_action 低危自动执行
        code, qa = _http_json(f"{base}/pinelink/quick_action", method="POST", body={"utterance": "下一首", "execute": True}, headers=auth)
        assert code == 200 and qa["ok"] is True

        # sync_photos
        code, sp = _http_json(f"{base}/pinelink/sync_photos", method="POST", body={"direction": "backup", "limit": 2}, headers=auth)
        assert code == 200 and sp["ok"] is True

        # abort
        code, ab = _http_json(f"{base}/pinelink/abort", method="POST", body={"reason": "test"}, headers=auth)
        assert code == 200 and ab["aborted"] is True


# ---------------- UI 排版与主程序干跑测试 ----------------

def test_ui_layout_no_overlap_and_app_dry_run():
    mid, bot = build_ui_buttons()
    all_btns = mid + bot
    assert len(mid) == 5 and len(bot) == 4
    for i, b1 in enumerate(all_btns):
        assert 0 <= b1.x < b1.x2 <= SCREEN_WIDTH
        assert 0 <= b1.y < b1.y2 <= SCREEN_HEIGHT
        for b2 in all_btns[i + 1 :]:
            overlap = not (b1.x2 <= b2.x or b2.x2 <= b1.x or b1.y2 <= b2.y or b2.y2 <= b1.y)
            assert not overlap, f"按钮重叠: {b1} vs {b2}"

    app_inst = PineLinkApp(dry_run=True, smoke_sec=0.12, port=0, enable_http=True, enable_web=False)
    assert app_inst.run() == 0
    app_inst.handle_action("demo_taobao")
    assert app_inst.guard.state == LinkState.REVIEW
    app_inst.handle_action("demo_contact")
    assert app_inst.guard.state == LinkState.CONFIRM_REQUIRED
    app_inst.handle_action("cycle_engine")
    app_inst.handle_action("quick_macro")
    app_inst.handle_action("sync_photos")
    app_inst.handle_action("abort")
    assert app_inst.guard.state == LinkState.ABORTED


# ---------------- PineLink 2.0：QR 矩阵 + SkyDrive + :8785 控制台测试 ----------------

def test_qr_matrix_opencv_roundtrip_decode():
    cv2 = pytest.importorskip("cv2")
    from apps.pinelink.qr_matrix import encode_qr_matrix, render_qr_to_gray

    det = cv2.QRCodeDetector()
    samples = (
        "http://192.168.31.108:8785",   # Version 2 (25x25)
        "http://10.0.0.1:8795/up",      # Version 2 (25x25)
        "hi",                           # Version 1 (21x21)
        "http://192.168.31.108:8785/api/download/20261226_123456_demo.jpg",  # Version 4 (33x33) 2-block RS
        "https://pinespark.local/skydrive?room=studio&token=demo_check_1234567890",  # Version 5 (37x37)
    )
    for text in samples:
        mat = encode_qr_matrix(text)
        gray = render_qr_to_gray(mat, module_px=8, quiet_modules=4)
        decoded, _pts, _straight = det.detectAndDecode(gray)
        assert decoded == text, f"QR 解码不一致: expected={text!r}, got={decoded!r}"

    with pytest.raises(ValueError):
        encode_qr_matrix("")
    # 共享 qr_matrix 已升级至 Version 12 ECC-M（容量约 287 B），此处校验超上限仍严格抛错
    with pytest.raises(ValueError):
        encode_qr_matrix("a" * 300)


def test_skydrive_vault_dedup_security_and_ai_tag(tmp_path):
    import io
    from apps.pinelink.skydrive_hub import SkyDriveVault, safe_vault_path

    vault = SkyDriveVault(tmp_path / "vault")
    raw_jpg = b"\xff\xd8\xff\xe0" + b"pinespark-photo-data" + b"\xff\xd9"

    item1, dedup1 = vault.ingest_stream(io.BytesIO(raw_jpg), "../../trip.jpg", content_length=len(raw_jpg))
    assert not dedup1 and item1.display_name == "trip.jpg" and item1.category == "photo"

    # 同字节重复上传命中 SHA-256 秒传去重
    item2, dedup2 = vault.ingest_stream(io.BytesIO(raw_jpg), "copy.jpg", content_length=len(raw_jpg))
    assert dedup2 and item2.item_id == item1.item_id

    # 非法后缀与路径穿越硬拒绝
    with pytest.raises(ValueError):
        vault.ingest_stream(io.BytesIO(b"#!/bin/sh"), "evil.sh")
    with pytest.raises(ValueError):
        safe_vault_path(vault.vault_dir, "../escape.jpg")

    # 摄像头远程实拍 + AI 打标签（校验 enable_thinking=False）
    snap = vault.save_camera_capture(b"\xff\xd8\xff\xe0snap\xff\xd9", note="测试实拍")
    assert snap.category == "capture" and snap.source == "cam_snap"

    seen = {}

    class _FakeMap:
        def chat_vision(self, jpeg, prompt, **kwargs):
            seen.update(kwargs)
            return '{"tags":["桌面","耳机"],"summary":"桌上白色降噪耳机特写"}'

    tagged = vault.analyze_item_ai(item1.item_id, map_client=_FakeMap())
    assert tagged is not None and seen.get("enable_thinking") is False
    assert "耳机" in tagged.tags
    assert len(vault.list_items(query="耳机")) == 1
    assert len(vault.list_items(category="capture")) == 1

    # 删除
    assert vault.delete_item(item1.item_id) is True
    assert vault.delete_item(item1.item_id) is False


def test_skydrive_web_server_full_api(tmp_path):
    from apps.pinelink.skydrive_hub import SKYDRIVE_HTML, SkyDriveVault, create_skydrive_server

    # 零外网 CDN 红线
    assert "http://" not in SKYDRIVE_HTML and "https://" not in SKYDRIVE_HTML
    assert "innerHTML" not in SKYDRIVE_HTML

    vault = SkyDriveVault(tmp_path / "web_vault")
    adb = WirelessAdbEngine(dry_run=True, state_path=None)
    hid = AndroidHidEngine(dry_run=True)
    dual = DualPhoneTransport(adb, hid, ble_probe=BleHidStatusProbe(which_fn=lambda _x: None), dry_run=True)
    guard = SafetyGuard(dual, dry_run=True)
    srv = create_skydrive_server(
        vault,
        guard,
        host="127.0.0.1",
        port=0,
        capture_jpeg_fn=lambda: b"\xff\xd8\xff\xe0webcap\xff\xd9",
    )
    with srv:
        base = f"http://127.0.0.1:{srv.port}"
        with urllib.request.urlopen(f"{base}/", timeout=5.0) as resp:
            assert resp.status == 200 and "PineLink" in resp.read().decode("utf-8")

        code, st = _http_json(f"{base}/api/status")
        assert code == 200 and st["ok"] is True and "quota" in st

        # 原始流上传
        req = urllib.request.Request(
            f"{base}/api/upload",
            data=b"hello-skydrive",
            method="POST",
            headers={"X-Filename": "note.txt", "Content-Length": "14"},
        )
        with urllib.request.urlopen(req, timeout=5.0) as resp:
            up = json.loads(resp.read().decode("utf-8"))
        assert up["ok"] is True and up["deduplicated"] is False
        stored_name = up["item"]["stored_name"]
        item_id = up["item"]["item_id"]

        # multipart 上传
        boundary = "----PineBoundary"
        mp_body = (
            f"--{boundary}\r\n"
            f'Content-Disposition: form-data; name="file"; filename="mp.txt"\r\n'
            f"Content-Type: text/plain\r\n\r\nmultipart-content\r\n--{boundary}--\r\n"
        ).encode("utf-8")
        mp_req = urllib.request.Request(
            f"{base}/api/upload",
            data=mp_body,
            method="POST",
            headers={"Content-Type": f"multipart/form-data; boundary={boundary}", "Content-Length": str(len(mp_body))},
        )
        with urllib.request.urlopen(mp_req, timeout=5.0) as resp:
            mp = json.loads(resp.read().decode("utf-8"))
        assert mp["ok"] is True and mp["item"]["display_name"] == "mp.txt"

        # 远程拍图入库 + AI 标签 + 下载 + 列表
        code, cap = _http_json(f"{base}/api/capture", method="POST")
        assert code == 200 and cap["item"]["source"] == "cam_snap"
        code, ai = _http_json(f"{base}/api/ai_tag", method="POST", body={"item_id": item_id})
        assert code == 200 and ai["ok"] is True
        code, files = _http_json(f"{base}/api/files?cat=all")
        assert code == 200 and len(files["items"]) == 3
        with urllib.request.urlopen(f"{base}/api/download/{stored_name}", timeout=5.0) as resp:
            assert resp.read() == b"hello-skydrive"

        # ADB 配对 / 连接 / 语音指令 / 删除
        code, pr = _http_json(f"{base}/api/adb/pair", method="POST", body={"host_port": "192.168.31.88:37123", "code": "654321"})
        assert code == 200 and pr["ok"] is True
        code, cn = _http_json(f"{base}/api/adb/connect", method="POST", body={"host_port": "192.168.31.88:41234"})
        assert code == 200 and cn["ok"] is True
        code, cmd_hi = _http_json(f"{base}/api/command", method="POST", body={"utterance": "打开支付宝付款码"})
        assert code == 200 and cmd_hi["awaiting_confirmation"] is True
        del_req = urllib.request.Request(f"{base}/api/files/{item_id}", method="DELETE")
        with urllib.request.urlopen(del_req, timeout=5.0) as resp:
            assert json.loads(resp.read().decode("utf-8"))["ok"] is True


def test_pinelink_skydrive_view_and_voice_rules(tmp_path):
    assert plan_offline("打开云盘").steps[0].action == "open_skydrive"
    assert plan_offline("拍一张存云盘").steps[0].action == "snap_to_skydrive"

    mid_sd, bot_sd = build_ui_buttons("skydrive")
    assert len(mid_sd) == 5 and len(bot_sd) == 4
    assert bot_sd[0].action == "snap_vault" and bot_sd[2].action == "view_control"

    app_inst = PineLinkApp(
        dry_run=True,
        view_mode="skydrive",
        vault_dir=tmp_path / "app_vault",
        smoke_sec=0.1,
        port=0,
        web_port=0,
        enable_http=True,
        enable_web=True,
    )
    assert app_inst.run() == 0
    assert app_inst._qr_matrix is not None
    app_inst.handle_action("snap_vault")
    assert len(app_inst.vault.list_items()) == 1
    app_inst.handle_action("toggle_skydrive")
    assert app_inst.view_mode == "control"
    app_inst.handle_action("toggle_skydrive")
    assert app_inst.view_mode == "skydrive"

