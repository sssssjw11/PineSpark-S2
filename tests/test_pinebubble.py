"""PineBubble（OPPO Bubble 24 合一社区爆改玩法）全面单元测试与安全红线校验。"""

from __future__ import annotations

import ast
import base64
import json
import re
import subprocess
import sys
import urllib.error
import urllib.request
from pathlib import Path
from typing import Any, Dict

import numpy as np
import pytest

PROJECT_ROOT = Path(__file__).resolve().parent.parent
if str(PROJECT_ROOT) not in sys.path:
    sys.path.insert(0, str(PROJECT_ROOT))

from apps.pinebubble.bubble_server import BUBBLE_HTML, PineBubbleServer  # noqa: E402
from apps.pinebubble.camera_fx import (  # noqa: E402
    fx_cyber_edge,
    fx_fisheye,
    fx_matrix,
    fx_pixel_gb,
    fx_thermal,
    make_synthetic_demo_frame,
)
from apps.pinebubble.main import PineBubbleApp  # noqa: E402
from apps.pinebubble.mini_games import BreakoutGame, DodgeGame, FlappyGame, Game2048, SnakeGame  # noqa: E402
from apps.pinebubble.modes_core import (  # noqa: E402
    BUBBLE_CATEGORIES,
    BUBBLE_MODES,
    MODE_MAP,
    BadgeGallery,
    BreathMetronomeEngine,
    BubblePetState,
    DanmakuEngine,
    DeskMonitorState,
    FoodWheelEngine,
    MouthpieceDeck,
    MuyuEngine,
    PomodoroTimer,
    QrCardWall,
    StockTickerState,
    TeleprompterEngine,
    TranslatorEngine,
    modes_in_category,
)
from pinecore.ui import APP_ACCENTS  # noqa: E402
from tools.deploy_board import KNOWN_APPS, validate_app_dir  # noqa: E402


def test_bubble_registry_and_manifest() -> None:
    assert len(BUBBLE_MODES) == 24
    assert len(MODE_MAP) == 24
    assert "pinebubble" in APP_ACCENTS
    assert "pinebubble" in KNOWN_APPS
    total_cat = sum(len(modes_in_category(cid)) for cid, _, _ in BUBBLE_CATEGORIES)
    assert total_cat == 24
    meta = validate_app_dir(PROJECT_ROOT / "apps" / "pinebubble")
    assert meta["id"] == "pinespark_bubble"
    assert (PROJECT_ROOT / "apps" / "pinebubble" / "icon.png").is_file()


def test_core_engines_behavior(tmp_path: Path) -> None:
    # 1. 泡泡萌宠
    pet = BubblePetState(affection=10, hunger=50)
    pet.pet_head(now=1.0)
    assert pet.affection == 12 and pet.mood == "happy" and len(pet.particles) == 3
    pet.feed(now=1.5)
    assert pet.hunger == 68 and pet.mood == "eat"
    pet.on_shake(now=2.0)
    assert pet.mood == "dizzy"
    pet.step(0.1, tilt_x=1.0, tilt_y=-0.5, now=2.1)
    assert pet.offset_x > 0.0

    # 2. 电子嘴替
    mp = MouthpieceDeck()
    first = mp.current[0]
    assert mp.next_card()[0] != first
    head, _, _ = mp.set_custom("测试嘴替", "副标题")
    assert head == "测试嘴替" and mp.current[0] == "测试嘴替"

    # 3. 电子吧唧图片上传安全校验
    gal = BadgeGallery(tmp_path / "badges")
    assert len(gal.list_items()) == 4
    with pytest.raises(ValueError):
        gal.save_uploaded_image("evil.png", b"not a real png")
    tiny_png = b"\x89PNG\r\n\x1a\n" + b"\x00" * 32
    res = gal.save_uploaded_image("../hack/oshi.png", tiny_png)
    assert res["ok"] is True and res["total"] == 5
    assert ".." not in res["id"]

    # 4. 提词器语音跟读（开口滚，停顿停）
    tp = TeleprompterEngine("第一行台词测试很长很长很长很长\n第二行台词测试很长很长很长很长")
    tp.voice_follow = True
    s0 = tp.step(0.5, voice_level=0.01, now=1.0)
    assert s0 == 0.0
    s1 = tp.step(0.5, voice_level=0.45, now=1.5)
    assert s1 > 0.0 and tp.is_speaking is True
    s2 = tp.step(0.5, voice_level=0.01, now=3.0)
    assert s2 == s1 and tp.is_speaking is False

    # 5. 双语翻译屏
    tr = TranslatorEngine()
    assert tr.toggle_lang() == "ja"
    src, dst = tr.push_translation("你好咖啡")
    assert src == "你好咖啡" and "Hello" in dst

    # 6. 桌面效率副屏 & 盯盘
    dm = DeskMonitorState()
    dm.update_pc_stats({"cpu_pct": 62.5, "gpu_temp_c": 58.0, "host_name": "WorkPC"}, now=10.0)
    assert dm.is_pc_fresh(now=15.0) is True
    assert dm.is_pc_fresh(now=30.0) is False
    tk = StockTickerState()
    tk.upsert_quote("TSLA", 380.5, 4.2, "特斯拉")
    assert tk.current.symbol == "TSLA" and tk.trend_color(4.2) == (239, 68, 68)
    tk.cn_color = False
    assert tk.trend_color(4.2) == (34, 197, 94)

    # 7. 番茄钟 / 4-7-8 呼吸灯 / 节拍器
    pm = PomodoroTimer()
    pm.total_sec = 2.0
    pm.remaining_sec = 2.0
    pm.toggle()
    assert pm.step(1.0) is False
    assert pm.step(1.2) is True and pm.completed == 1

    br = BreathMetronomeEngine()
    b1 = None
    for _ in range(8):
        b1 = br.step(0.25)
    assert b1 is not None and b1["submode"] == "breath" and b1["phase"] == "深吸气" and 0.4 < b1["level"] < 0.7
    br.toggle_submode()
    assert br.adjust_bpm(200) == 200
    m1 = br.step(0.05)
    assert m1["submode"] == "metronome" and m1["beat_pulse"] is True

    # 8. 电子木鱼连击暴击
    my = MuyuEngine(merit=0)
    for i in range(4):
        d, crit = my.strike(now=1.0 + i * 0.2)
        assert d == 1 and crit is False
    d5, crit5 = my.strike(now=1.9)
    assert d5 == 2 and crit5 is True and my.merit == 6

    # 9. 今天吃什么物理转盘
    fw = FoodWheelEngine(["火锅", "烤肉", "拉面"])
    fw.spin(boost=420.0)
    stopped = False
    for _ in range(120):
        if fw.step(0.05):
            stopped = True
            break
    assert stopped and fw.selected in {"火锅", "烤肉", "拉面"}

    # 10. 弹幕 & 二维码墙
    dm_eng = DanmakuEngine()
    x0 = dm_eng.offset_x
    assert dm_eng.step(0.1) < x0
    qr = QrCardWall("http://192.168.31.108:8789/")
    c = qr.set_custom_card("测试码", "https://example.com/u/1")
    assert c["title"] == "测试码" and qr.current["payload"] == "https://example.com/u/1"


def test_five_mini_games() -> None:
    # 1. Flappy
    fl = FlappyGame(seed=7)
    fl.flap()
    assert fl.bird_vy < 0
    for _ in range(10):
        fl.step(0.03)
    assert fl.bird_x > 0

    # 2. Snake（禁 180 度掉头 + 体感倾角）
    sn = SnakeGame(seed=7)
    sn.set_direction(-1, 0)  # 反方向应忽略
    sn.step(0.2)
    assert sn.direction == (1, 0)
    sn.apply_tilt(0.0, 0.8)
    sn.step(0.2)
    assert sn.direction == (0, 1)

    # 3. Breakout
    bk = BreakoutGame()
    old_x = bk.paddle_x
    bk.step(0.05, tilt_x=0.8)
    assert bk.paddle_x > old_x

    # 4. Dodge
    dg = DodgeGame(seed=3)
    for _ in range(25):
        dg.step(0.04, tilt_x=0.2)
    assert dg.score > 0 and len(dg.meteors) > 0

    # 5. 2048
    g2 = Game2048(seed=1)
    g2.grid = [
        [2, 2, 4, 0],
        [0, 0, 0, 0],
        [0, 0, 0, 0],
        [0, 0, 0, 0],
    ]
    assert g2.move("left") is True
    assert g2.grid[0][0] == 4 and g2.grid[0][1] == 4 and g2.score == 4


def test_camera_fx_filters() -> None:
    frame = make_synthetic_demo_frame(160, 120, tick=1.2)
    assert frame.shape == (120, 160, 3) and frame.dtype == np.uint8

    thermal, info = fx_thermal(frame)
    assert thermal.shape == frame.shape and thermal.dtype == np.uint8
    assert "hot_xy" in info and info["hot_idx"] >= info["cold_idx"]

    for out in (fx_matrix(frame, tick=2.0), fx_cyber_edge(frame), fx_pixel_gb(frame), fx_fisheye(frame)):
        assert out.shape == frame.shape and out.dtype == np.uint8


def test_bubble_server_api_and_security(tmp_path: Path) -> None:
    app = PineBubbleApp(
        initial_mode="hub",
        enable_web=False,
        dry_run=True,
        state_path=tmp_path / "state.json",
        photo_dir=tmp_path / "badges",
    )
    srv = PineBubbleServer(on_status=app.get_status_dict, on_command=app.handle_web_command, host="127.0.0.1", port=0)
    port = srv.start()
    try:
        base = f"http://127.0.0.1:{port}"
        with urllib.request.urlopen(f"{base}/", timeout=5) as r:
            html = r.read().decode("utf-8")
            assert "PineBubble" in html
        with urllib.request.urlopen(f"{base}/api/status", timeout=5) as r:
            st = json.loads(r.read().decode("utf-8"))
            assert st["ok"] is True and len(st["modes"]) == 24

        def _post(path: str, payload: Dict[str, Any]) -> Dict[str, Any]:
            req = urllib.request.Request(
                f"{base}{path}",
                data=json.dumps(payload).encode("utf-8"),
                headers={"Content-Type": "application/json"},
                method="POST",
            )
            with urllib.request.urlopen(req, timeout=5) as r:
                return json.loads(r.read().decode("utf-8"))

        assert _post("/api/mode", {"mode": "cam_thermal"})["ok"] is True
        assert app.mode == "cam_thermal"
        assert _post("/api/action", {"action": "muyu_strike"})["merit"] == 1
        assert _post("/api/mouthpiece", {"headline": "全栈爆改"})["ok"] is True
        assert _post("/api/danmaku", {"text": "松果YYDS"})["ok"] is True
        assert _post("/api/teleprompter", {"script": "测试台词一\n测试台词二"})["ok"] is True
        assert _post("/api/translate", {"source": "谢谢"})["ok"] is True
        assert _post("/api/food", {"options": ["寿司", "披萨", "烤串"]})["ok"] is True
        assert _post("/api/qrcode", {"title": "名片", "payload": "https://github.com/sssssjw11/PineSpark-S2"})["ok"] is True
        assert _post("/api/pc_stats", {"cpu_pct": 44, "gpu_temp_c": 52, "host_name": "DevBox"})["ok"] is True
        assert _post("/api/ticker", {"symbol": "AMD", "price": 162.5, "change_pct": 2.3})["ok"] is True

        # 上传合法 PNG 成功
        png_b64 = base64.b64encode(b"\x89PNG\r\n\x1a\n" + b"\x00" * 40).decode("ascii")
        assert _post("/api/badge/upload", {"filename": "oshi.png", "data_b64": png_b64})["ok"] is True

        # 上传伪造文件应被 400 拦截
        bad_req = urllib.request.Request(
            f"{base}/api/badge/upload",
            data=json.dumps({"filename": "x.png", "data_b64": base64.b64encode(b"FAKE").decode("ascii")}).encode("utf-8"),
            headers={"Content-Type": "application/json"},
            method="POST",
        )
        with pytest.raises(urllib.error.HTTPError) as ei:
            urllib.request.urlopen(bad_req, timeout=5)
        assert ei.value.code == 400
    finally:
        srv.stop()


def test_bubble_html_zero_cdn_no_innerhtml_and_node_check(tmp_path: Path) -> None:
    assert not re.search(r"https?://", BUBBLE_HTML, re.IGNORECASE)
    assert "innerHTML" not in BUBBLE_HTML
    scripts = re.findall(r"<script>(.*?)</script>", BUBBLE_HTML, flags=re.S)
    assert scripts
    js_path = tmp_path / "bubble_check.js"
    js_path.write_text("\n".join(scripts), encoding="utf-8")
    res = subprocess.run(["node", "--check", str(js_path)], capture_output=True, text=True)
    assert res.returncode == 0, res.stderr


def test_pinebubble_ast_redlines_and_all_24_modes_dry_run(tmp_path: Path) -> None:
    bubble_dir = PROJECT_ROOT / "apps" / "pinebubble"
    for py in bubble_dir.glob("*.py"):
        src = py.read_text(encoding="utf-8")
        assert "calib_gyro" not in src, f"{py.name} 严禁误拼 calib_gyro"
        tree = ast.parse(src, filename=str(py))
        for node in ast.walk(tree):
            if isinstance(node, ast.Import):
                for alias in node.names:
                    assert not alias.name.startswith("PIL"), f"{py.name} 严禁导入 PIL"
            elif isinstance(node, ast.ImportFrom):
                mod = node.module or ""
                assert not mod.startswith("PIL"), f"{py.name} 严禁导入 PIL"
                if mod == "maix":
                    for alias in node.names:
                        assert alias.name != "imu", f"{py.name} 严禁 from maix import imu"

    app = PineBubbleApp(
        initial_mode="hub",
        enable_web=False,
        dry_run=True,
        state_path=tmp_path / "s.json",
        photo_dir=tmp_path / "b",
    )
    # 遍历 hub + 全部 24 种模式渲染与侧键/摇机回调均零异常
    for idx, mode_id in enumerate(["hub"] + [m.mode_id for m in BUBBLE_MODES]):
        app.mode = mode_id
        app.render(None, dt=0.04, now=10.0 + idx * 0.1, roll_deg=6.0, pitch_deg=-3.0, acc_g=1.02)
        app.on_fn_press(now=10.0 + idx * 0.1)
        app.on_shake(now=10.0 + idx * 0.1)

    res = app.run(smoke_sec=0.12)
    assert res["frames"] >= 2
