"""PineHome / pinecore.mijia_bridge / pinecore.qr_matrix / PineSketch 联动米家 完整单测套件。"""

from __future__ import annotations

import base64
import email.message
import json
import re
import subprocess
import sys
import tempfile
import urllib.parse
import urllib.request
from pathlib import Path
from typing import Any, Dict, List

import cv2
import numpy as np
import pytest

PROJECT_ROOT = Path(__file__).resolve().parent.parent
if str(PROJECT_ROOT) not in sys.path:
    sys.path.insert(0, str(PROJECT_ROOT))

from apps.pinehome.home_server import HOME_HTML, PineHomeServer  # noqa: E402
from apps.pinehome.main import HomeMode, PineHomeApp  # noqa: E402
from apps.pinehome.vision_matcher import VisionDeviceMatcher, parse_match_response  # noqa: E402
from apps.pinesketch.main import PineSketchApp, SketchMode  # noqa: E402
from apps.pinesketch.ui_compiler import ALLOWED_ACTIONS, parse_compiled_ui  # noqa: E402
from pinecore.mijia_bridge import (  # noqa: E402
    MijiaBridge,
    MijiaSafetyGuard,
    MijiaSession,
    MiotSpecResolver,
    build_enc_params,
    compute_client_sign,
    decrypt_enc_response,
    generate_nonce,
    generate_signed_nonce,
    rc4_crypt,
    strip_xiaomi_json_prefix,
)
from pinecore.qr_matrix import encode_qr_matrix, render_qr_svg, render_qr_to_gray  # noqa: E402


# ---------------------------------------------------------------------------
# 1. 二维码底座 ISO/IEC 18004 Version 1..12 全量解码校验
# ---------------------------------------------------------------------------


@pytest.mark.parametrize(
    "ecc,payload",
    [
        ("M", "http://192.168.31.108:8785"),
        ("M", "http://192.168.31.108:8787"),
        ("M", "https://ak.account.xiaomi.com/longPolling/login?ticket=" + "a1b2c3d4" * 10 + "&sid=xiaomiio"),  # ~138B -> V8-M
        ("L", "https://ak.account.xiaomi.com/longPolling/login?ticket=" + "x9y8z7w6" * 10 + "&sid=xiaomiio"),  # ~138B -> V7-L
        ("M", "https://example.com/v9?session=" + "9a8b7c6d5e4f3210" * 8 + "&room=living"),    # 171B -> V9-M
        ("M", "https://example.com/v10?p=" + "z1y2x3w4v5u6t7s8" * 11 + "&v=10"),             # 206B -> V10-M (16-bit 长度!)
        ("M", "https://example.com/v12?q=" + "m9n8b7v6c5x4z3a2" * 15 + "&m=12"),             # 271B -> V12-M
        ("L", "https://example.com/l12?r=" + "n1m2k3j4h5g6f7d8" * 19 + "&l=12"),             # 335B -> V12-L
    ],
)
def test_qr_matrix_versions_1_to_12_opencv_roundtrip(ecc: str, payload: str) -> None:
    mat = encode_qr_matrix(payload, ecc=ecc)
    assert len(mat) == len(mat[0])
    img = render_qr_to_gray(mat, module_px=6, quiet_modules=4)
    detector = cv2.QRCodeDetector()
    decoded, pts, _ = detector.detectAndDecode(img)
    assert pts is not None, f"未能定位二维码 (ecc={ecc}, len={len(payload)}, dim={len(mat)})"
    assert decoded == payload


def test_qr_matrix_svg_and_pinelink_reexport() -> None:
    from apps.pinelink.qr_matrix import encode_qr_matrix as reexport_encode

    mat = reexport_encode("http://192.168.31.108:8785")
    svg = render_qr_svg(mat)
    assert svg.startswith('<svg xmlns="http://www.w3.org/2000/svg"')
    assert "<path d=\"M" in svg
    assert "cdn" not in svg.lower()


# ---------------------------------------------------------------------------
# 2. RC4-drop1024 / 协议签名 / 扫码登录 / 续期 / 云端调用 校验
# ---------------------------------------------------------------------------


def test_rc4_matches_pycryptodome_and_enc_roundtrip() -> None:
    key = b"unit-test-ssecurity-key"
    plain = '{"params":[{"did":"123","siid":2,"piid":1,"value":true}]}'.encode("utf-8")

    enc_ours = rc4_crypt(key, plain, drop=1024)
    assert rc4_crypt(key, enc_ours, drop=1024) == plain

    try:
        from Crypto.Cipher import ARC4  # type: ignore

        c = ARC4.new(key)
        c.encrypt(bytes(1024))
        assert c.encrypt(plain) == enc_ours
    except ImportError:
        pass

    ssec = base64.b64encode(b"0123456789abcdef").decode("ascii")
    nonce = generate_nonce(now_ts=1700000000.0)
    signed = generate_signed_nonce(ssec, nonce)
    uri = "https://api.io.mi.com/app/miotspec/prop/set"
    params = build_enc_params(uri, "POST", ssec, nonce, {"data": plain.decode("utf-8")})
    for req_key in ("data", "rc4_hash__", "signature", "ssecurity", "_nonce"):
        assert req_key in params

    # 验证加密后的响应体可原样解密
    resp_plain = json.dumps({"code": 0, "result": [{"did": "123", "code": 0}]})
    resp_b64 = base64.b64encode(rc4_crypt(base64.b64decode(signed), resp_plain.encode("utf-8"), drop=1024)).decode("ascii")
    assert decrypt_enc_response(signed, resp_b64)["code"] == 0
    assert compute_client_sign(123456789, ssec)
    assert strip_xiaomi_json_prefix('&&&START&&&{"code":0,"ok":true}') == {"code": 0, "ok": True}


class _FakeResp:
    def __init__(self, body: bytes, headers: Dict[str, Any] | None = None, status: int = 200) -> None:
        self._body = body
        self.status = status
        msg = email.message.Message()
        for k, v in (headers or {}).items():
            if isinstance(v, list):
                for item in v:
                    msg[k] = item
            else:
                msg[k] = v
        self.headers = msg

    def read(self) -> bytes:
        return self._body

    def __enter__(self) -> "_FakeResp":
        return self

    def __exit__(self, *_args: Any) -> None:
        return None


def test_mijia_qr_login_sync_control_and_refresh(tmp_path: Path) -> None:
    ssec = base64.b64encode(b"fake-ssecurity-1").decode("ascii")
    ssec2 = base64.b64encode(b"fake-ssecurity-2").decode("ascii")
    lp_calls = {"n": 0}
    prop_calls: List[Dict[str, Any]] = []
    sent_refresh = {"n": 0}

    def fake_opener(req: urllib.request.Request, timeout: float = 10.0) -> _FakeResp:
        url = req.full_url
        if "longPolling/loginUrl" in url:
            payload = {
                "code": 0,
                "loginUrl": "https://ak.account.xiaomi.com/longPolling/login?ticket=fake_demo_ticket",
                "lp": "https://ak.lp.account.xiaomi.com/lp/s?k=fake_lp",
                "timeout": 300,
            }
            return _FakeResp(("&&&START&&&" + json.dumps(payload)).encode("utf-8"))
        if "lp.account.xiaomi.com" in url:
            lp_calls["n"] += 1
            if lp_calls["n"] == 1:
                return _FakeResp(("&&&START&&&" + json.dumps({"code": 70016, "desc": "timeout"})).encode("utf-8"))
            return _FakeResp(
                (
                    "&&&START&&&"
                    + json.dumps(
                        {
                            "code": 0,
                            "userId": "1234567890",
                            "cUserId": "c_fake_uid",
                            "ssecurity": ssec,
                            "passToken": "fake_pass_token_placeholder",
                            "location": "https://sts.api.io.mi.com/sts?d=1",
                            "nonce": 987654321,
                        }
                    )
                ).encode("utf-8")
            )
        if "sts.api.io.mi.com/sts" in url:
            assert "clientSign=" in url
            tok = "fake_svc_tok_v2" if sent_refresh["n"] > 0 else "fake_svc_tok_v1"
            return _FakeResp(b"ok", headers={"Set-Cookie": f"serviceToken={tok}; Path=/; HttpOnly"})
        if "pass/serviceLogin" in url:
            sent_refresh["n"] += 1
            return _FakeResp(
                (
                    "&&&START&&&"
                    + json.dumps(
                        {
                            "code": 0,
                            "ssecurity": ssec2,
                            "location": "https://sts.api.io.mi.com/sts?d=2",
                            "nonce": 111222333,
                            "passToken": "fake_pass_token_v2",
                        }
                    )
                ).encode("utf-8")
            )
        if "/v2/homeroom/gethome" in url:
            return _FakeResp(
                json.dumps(
                    {
                        "code": 0,
                        "result": {
                            "homelist": [
                                {
                                    "id": "1001",
                                    "roomlist": [{"name": "客厅", "dids": ["d_light", "d_lock"]}],
                                }
                            ]
                        },
                    }
                ).encode("utf-8")
            )
        if "/v2/home/home_device_list" in url:
            return _FakeResp(
                json.dumps(
                    {
                        "code": 0,
                        "result": {
                            "list": [
                                {"did": "d_light", "name": "客厅吸顶灯", "model": "yeelink.light.ceiling10", "isOnline": True},
                                {"did": "d_lock", "name": "入户智能门锁", "model": "xiaomi.lock.pro", "isOnline": True},
                            ]
                        },
                    }
                ).encode("utf-8")
            )
        if "GetCommonUsedSceneList" in url:
            return _FakeResp(
                json.dumps(
                    {
                        "code": 0,
                        "result": {
                            "scene_info_list": [
                                {"scene_id": "2001", "name": "观影模式"},
                                {"scene_id": "2002", "name": "离家全关"},
                            ]
                        },
                    }
                ).encode("utf-8")
            )
        if "/miotspec/prop/set" in url:
            raw_body = (req.data or b"").decode("utf-8")
            form = urllib.parse.parse_qs(raw_body)
            signed = generate_signed_nonce(form["ssecurity"][0], form["_nonce"][0])
            plain_data = rc4_crypt(base64.b64decode(signed), base64.b64decode(form["data"][0]), drop=1024).decode("utf-8")
            parsed_data = json.loads(plain_data)
            prop_calls.append(parsed_data)
            if len(prop_calls) == 1:
                # 模拟 token 过期触发一次自动静默续期重试
                return _FakeResp(json.dumps({"code": 401}).encode("utf-8"))
            enc_resp = base64.b64encode(
                rc4_crypt(base64.b64decode(signed), json.dumps({"code": 0, "result": []}).encode("utf-8"), drop=1024)
            ).decode("ascii")
            return _FakeResp(enc_resp.encode("utf-8"))
        raise AssertionError(f"未预期 URL: {url}")

    auth_file = tmp_path / "mijia_auth.json"
    bridge = MijiaBridge(auth_path=auth_file, auto_load_session=False, opener=fake_opener)
    assert bridge.mode == "demo"

    tk = bridge.start_qr_login()
    assert bridge.poll_qr_login(tk) == "pending"
    assert bridge.poll_qr_login(tk) == "success"
    assert bridge.is_live
    assert auth_file.is_file()

    safe = bridge.session.safe_summary()  # type: ignore[union-attr]
    assert "fake_svc_tok_v1" not in json.dumps(safe)
    assert safe["user_id_masked"].startswith("12") and "*" in safe["user_id_masked"]

    devs, scs = bridge.sync_home(fetch_specs=False)
    assert len(devs) == 2 and len(scs) == 2
    lock_dev = bridge.get_device("d_lock")
    assert lock_dev is not None and lock_dev.risk_level == "blocked"

    # 控制客厅吸顶灯（首次 401 自动续期后第 2 次成功）
    res = bridge.control_device("d_light", "power_on", source="touch")
    assert res.ok
    assert sent_refresh["n"] == 1
    assert len(prop_calls) == 2
    assert bridge.session.service_token == "fake_svc_tok_v2"  # type: ignore[union-attr]

    # 登出后删文件并回到演示模式
    bridge.logout()
    assert not bridge.is_live
    assert not auth_file.exists()


def test_miot_spec_parser_and_safety_guard() -> None:
    doc = {
        "services": [
            {"iid": 1, "type": "urn:miot-spec-v2:service:device-information:00007801", "properties": []},
            {
                "iid": 2,
                "type": "urn:miot-spec-v2:service:light:00007802",
                "properties": [
                    {"iid": 1, "type": "urn:miot-spec-v2:property:on:00000006", "access": ["read", "write"]},
                    {"iid": 2, "type": "urn:miot-spec-v2:property:brightness:0000000D", "access": ["read", "write"]},
                    {"iid": 3, "type": "urn:miot-spec-v2:property:color-temperature:0000000F", "access": ["read", "write"]},
                ],
            },
        ]
    }
    mapping = MiotSpecResolver.parse_spec_json(doc)
    assert mapping == {"power": (2, 1), "brightness": (2, 2), "color_temp": (2, 3)}

    assert MijiaSafetyGuard.classify_device("入户智能门锁")[0] == "blocked"
    assert MijiaSafetyGuard.classify_device("总空开断路器")[0] == "blocked"
    assert MijiaSafetyGuard.classify_device("燃气阀门")[0] == "blocked"
    assert MijiaSafetyGuard.classify_device("桌面智能插座")[0] == "confirm"
    assert MijiaSafetyGuard.classify_device("客厅吸顶灯")[0] == "safe"
    assert MijiaSafetyGuard.classify_scene("一键开锁")[0] == "blocked"
    assert MijiaSafetyGuard.classify_scene("离家全关")[0] == "confirm"
    assert MijiaSafetyGuard.classify_scene("影院观影")[0] == "safe"

    # 白纸/甩机绝不允许触发高危或敏感
    ok, _m, _nc, blk = MijiaSafetyGuard.evaluate("blocked", confirmed=True, source="pinesketch")
    assert not ok and blk
    ok, _m, nc, _blk = MijiaSafetyGuard.evaluate("confirm", confirmed=True, source="shake")
    assert not ok and nc
    # 人工显式确认放行
    ok, _m, _nc, _blk = MijiaSafetyGuard.evaluate("blocked", confirmed=True, source="touch_confirm")
    assert ok


def test_demo_home_scene_linkage_and_vision_whitelist(tmp_path: Path) -> None:
    bridge = MijiaBridge(auth_path=tmp_path / "none.json", auto_load_session=False)
    assert not bridge.is_live
    # 观影场景自动把客厅灯调到 20%、关窗帘
    res = bridge.run_scene("demo_scene_movie", source="touch")
    assert res.ok
    assert bridge.get_device("demo_living_light").brightness == 20  # type: ignore[union-attr]
    assert bridge.get_device("demo_living_curtain").curtain_open is False  # type: ignore[union-attr]

    # 离家全关需要二次确认
    r_away = bridge.run_scene("demo_scene_away", source="touch")
    assert not r_away.ok and r_away.needs_confirm
    assert bridge.run_scene("demo_scene_away", confirmed=True, source="touch_confirm").ok

    # 视觉匹配防幻觉：伪造 did 必须丢弃
    bad = parse_match_response('{"matched_did":"evil_fake_did","confidence":0.99}', bridge.devices)
    assert bad is None
    good = parse_match_response(
        '```json\n{"matched_did":"demo_living_light","confidence":0.92,"reason":"看到吸顶灯"}\n```',
        bridge.devices,
    )
    assert good is not None and good.matched_did == "demo_living_light"

    # 离线高亮度帧命中灯具
    bright_frame = np.full((240, 320, 3), 230, dtype=np.uint8)
    m = VisionDeviceMatcher(None).match_frame(bright_frame, bridge.devices, prefer_cloud=False)
    assert m is not None and m.category == "light"


# ---------------------------------------------------------------------------
# 3. :8787 伴侣控制台 HTTP 严格契约 + HTML 安全静态审查
# ---------------------------------------------------------------------------


def test_home_server_strict_bool_and_html_safety(tmp_path: Path) -> None:
    assert "innerHTML" not in HOME_HTML
    assert not re.search(r'https?://(?!www\.w3\.org/)', HOME_HTML)

    bridge = MijiaBridge(auth_path=tmp_path / "none.json", auto_load_session=False)
    srv = PineHomeServer(bridge, host="127.0.0.1", port=0)
    base = srv.start()
    try:
        def _req(method: str, path: str, body: Dict[str, Any] | None = None):
            data = json.dumps(body).encode("utf-8") if body is not None else None
            r = urllib.request.Request(
                f"{base}{path}",
                data=data,
                method=method,
                headers={"Content-Type": "application/json"},
            )
            try:
                with urllib.request.urlopen(r, timeout=5) as resp:
                    return resp.status, json.loads(resp.read().decode("utf-8"))
            except urllib.error.HTTPError as exc:
                return exc.code, json.loads(exc.read().decode("utf-8"))

        st_code, state = _req("GET", "/api/state")
        assert st_code == 200 and state["mode"] == "demo" and len(state["devices"]) == 7

        # 门锁未确认 -> 403；传 "false" 字符串也不能绕过
        c1, d1 = _req("POST", "/api/device/control", {"did": "demo_front_lock", "action": "toggle", "confirmed": "false"})
        assert c1 == 403 and d1["blocked"] is True

        # 显式布尔确认 -> 200
        c2, d2 = _req("POST", "/api/device/control", {"did": "demo_front_lock", "action": "toggle", "confirmed": True})
        assert c2 == 200 and d2["ok"] is True

        # 甩机拒绝绑定敏感场景
        c3, _d3 = _req("POST", "/api/shake_scene", {"scene_id": "demo_scene_away"})
        assert c3 == 403
        c4, _d4 = _req("POST", "/api/shake_scene", {"scene_id": "demo_scene_home"})
        assert c4 == 200

        # 执行安全场景
        c5, d5 = _req("POST", "/api/scene/run", {"scene_id": "demo_scene_sleep", "confirmed": False})
        assert c5 == 200 and d5["ok"] is True
    finally:
        srv.stop()


# ---------------------------------------------------------------------------
# 4. PineHome CLI 冒烟 + PineSketch 白纸手绘控米家联动
# ---------------------------------------------------------------------------


def test_pinehome_cli_dry_run_and_app_flow() -> None:
    proc = subprocess.run(
        [sys.executable, str(PROJECT_ROOT / "apps" / "pinehome" / "main.py"), "--dry-run", "--smoke-sec", "0.05", "--mode", "pair", "--demo-qr"],
        capture_output=True,
        text=True,
        timeout=10,
    )
    assert proc.returncode == 0, proc.stderr

    app_inst = PineHomeApp(initial_mode=HomeMode.ROOMS, dry_run=True, demo_qr=True, enable_web=False)
    app_inst.handle_action("dev_toggle:demo_desk_plug")
    assert app_inst.pending_confirm is not None and app_inst.pending_confirm["kind"] == "device"
    app_inst.handle_action("confirm_exec")
    assert app_inst.pending_confirm is None


def test_pinesketch_mijia_whitelist_and_dispatch() -> None:
    assert "mijia_light_toggle" in ALLOWED_ACTIONS
    assert "mijia_lock_toggle" not in ALLOWED_ACTIONS

    raw_vlm = json.dumps(
        {
            "controls": [
                {"label": "台灯", "bbox": [40, 40, 200, 180], "action": "mijia_light_toggle"},
                {"label": "风扇", "bbox": [240, 40, 400, 180], "action": ""},
                {"label": "观影", "bbox": [440, 40, 600, 180], "action": "mijia_scene_movie"},
                {"label": "开锁", "bbox": [40, 220, 200, 360], "action": "unlock_door"},
                {"label": "坏按钮", "bbox": [240, 220, 400, 360], "action": "rm -rf /"},
            ]
        }
    )
    compiled = parse_compiled_ui(raw_vlm, 640, 480)
    aids = [c.action for c in compiled.controls]
    assert aids == ["mijia_light_toggle", "mijia_fan_toggle", "mijia_scene_movie"]
    assert "unlock_door" in compiled.rejected_actions
    assert "rm -rf /" in compiled.rejected_actions

    sketch = PineSketchApp(mode=SketchMode.UI, dry_run=True)
    before_power = sketch.mijia.get_device("demo_living_light").power_on  # type: ignore[union-attr]
    assert sketch._execute_action(ALLOWED_ACTIONS["mijia_light_toggle"]) is True
    assert sketch.mijia.get_device("demo_living_light").power_on is (not before_power)  # type: ignore[union-attr]
