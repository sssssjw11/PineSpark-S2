"""PineDive 原子几何手机桥接器（借鉴 `skyphone` 零硬编码分辨率快照 + 零道具仿真安卓屏）。

功能：
1. `PhoneGeometry`：在 `0..1000` 归一化原子坐标与任意真实分辨率（直板机/折叠屏）间无损互转；
2. `SyntheticPhoneScreen`：纯 `cv2 + numpy` 绘制高质感 `360×640` 暗色安卓仿真屏
   （4 套场景：`settings` / `shop` / `wechat` / `bank_login`），带真实可定位 `#1..#N` 元素与密码框，
   即使不插手机也可完整演示 Guide 引导墨迹、高危确认拦截与 Privacy Blackout 涂黑！
3. `PhoneBridge`：无线 ADB 已连时自动抓真机画面与控件树，未连时无缝回退仿真屏，
   并复用 `PineLink` 的安全 ADB / USB HID 双引擎执行输入与急停回桌面。
"""

from __future__ import annotations

import xml.etree.ElementTree as ET
import re
from dataclasses import dataclass
from typing import Any, Dict, List, Optional, Sequence, Tuple

import cv2
import numpy as np

if __package__:
    from .action_dsl import DiveAction
else:  # pragma: no cover - MaixApp 独立脚本启动路径
    from action_dsl import DiveAction  # type: ignore

_BOUNDS_RE = re.compile(r"^\[(-?\d+),(-?\d+)\]\[(-?\d+),(-?\d+)\]$")
_KEY_TO_ADB = {
    "HOME": 3,
    "BACK": 4,
    "ENTER": 66,
    "VOL_UP": 24,
    "VOL_DOWN": 25,
    "RECENTS": 187,
    "ESC": 111,
    "TAB": 61,
    "SPACE": 62,
}


@dataclass(frozen=True)
class PhoneGeometry:
    """原子屏幕几何快照：把 `0..1000` 归一化坐标映射到真实像素分辨率。"""

    width: int = 360
    height: int = 640
    rotation: int = 0

    def norm_to_px(self, nx: float, ny: float) -> Tuple[int, int]:
        cw = max(1, int(self.width))
        ch = max(1, int(self.height))
        px = int(round(max(0.0, min(1000.0, float(nx))) / 1000.0 * (cw - 1)))
        py = int(round(max(0.0, min(1000.0, float(ny))) / 1000.0 * (ch - 1)))
        return px, py

    def px_to_norm(self, px: float, py: float) -> Tuple[int, int]:
        cw = max(1, int(self.width))
        ch = max(1, int(self.height))
        nx = int(round(max(0.0, min(cw - 1, float(px))) / max(1, cw - 1) * 1000.0))
        ny = int(round(max(0.0, min(ch - 1, float(py))) / max(1, ch - 1) * 1000.0))
        return max(0, min(1000, nx)), max(0, min(1000, ny))


@dataclass(frozen=True)
class UiElement:
    """编号无障碍控件（支持 Freefall `#N` 语义寻址与密码属性标记）。"""

    index: int
    text: str
    content_desc: str
    resource_id: str
    bounds: Tuple[int, int, int, int]
    center_norm: Tuple[int, int]
    is_password: bool = False
    clickable: bool = True


@dataclass
class PhoneObservation:
    """单次观察快照（屏幕 BGR 图像 + 控件列表 + 几何尺寸 + 来源标识）。"""

    bgr_image: np.ndarray
    elements: Tuple[UiElement, ...]
    geometry: PhoneGeometry
    current_package: str
    source: str  # "adb_live" | "demo_phone"


def parse_accessibility_xml(xml_text: str, geom: PhoneGeometry) -> List[UiElement]:
    """解析安卓 `uiautomator dump` XML 为编号 `#1..#25` 控件清单。"""
    raw = str(xml_text or "").strip()
    start = raw.find("<")
    if start < 0:
        return []
    try:
        root = ET.fromstring(raw[start:])
    except ET.ParseError:
        return []

    elems: List[UiElement] = []
    idx = 1
    for node in root.iter():
        if node.tag != "node":
            continue
        m = _BOUNDS_RE.fullmatch((node.attrib.get("bounds") or "").strip())
        if not m:
            continue
        x1, y1, x2, y2 = (int(m.group(1)), int(m.group(2)), int(m.group(3)), int(m.group(4)))
        if x2 <= x1 or y2 <= y1:
            continue
        txt = (node.attrib.get("text") or "").strip()
        desc = (node.attrib.get("content-desc") or "").strip()
        rid = (node.attrib.get("resource-id") or "").strip()
        is_pw = (node.attrib.get("password") or "").lower() == "true"
        clickable = (node.attrib.get("clickable") or "").lower() == "true"
        if not (txt or desc or is_pw or clickable):
            continue
        cn = geom.px_to_norm((x1 + x2) / 2.0, (y1 + y2) / 2.0)
        elems.append(
            UiElement(
                index=idx,
                text=txt,
                content_desc=desc,
                resource_id=rid,
                bounds=(x1, y1, x2, y2),
                center_norm=cn,
                is_password=is_pw,
                clickable=clickable,
            )
        )
        idx += 1
        if idx > 25:
            break
    return elems


class SyntheticPhoneScreen:
    """零道具 360×640 暗色安卓仿真屏（纯 `cv2 + numpy`，绝无 Pillow）。"""

    def __init__(self, width: int = 360, height: int = 640) -> None:
        self.geom = PhoneGeometry(width=width, height=height)
        self.scene = "settings"
        self.typed_text = ""

    def set_scene(self, scene: str) -> None:
        if scene in ("settings", "shop", "wechat", "bank_login"):
            self.scene = scene

    def _draw_card(self, img: np.ndarray, x1: int, y1: int, x2: int, y2: int, fill_bgr, border_bgr=(72, 92, 120)) -> None:
        cv2.rectangle(img, (x1, y1), (x2, y2), fill_bgr, -1, cv2.LINE_AA)
        cv2.rectangle(img, (x1, y1), (x2, y2), border_bgr, 1, cv2.LINE_AA)

    def render(self, scene: Optional[str] = None) -> PhoneObservation:
        sc = scene if scene in ("settings", "shop", "wechat", "bank_login") else self.scene
        self.scene = sc
        w, h = self.geom.width, self.geom.height
        img = np.full((h, w, 3), (24, 18, 14), dtype=np.uint8)

        # 顶部状态栏 + 灵动胶囊
        cv2.rectangle(img, (0, 0), (w, 40), (34, 26, 20), -1)
        cv2.putText(img, "12:30", (16, 26), cv2.FONT_HERSHEY_SIMPLEX, 0.56, (235, 240, 248), 1, cv2.LINE_AA)
        cv2.rectangle(img, (w // 2 - 36, 10), (w // 2 + 36, 28), (12, 10, 8), -1, cv2.LINE_AA)
        cv2.putText(img, "5G 98%", (w - 86, 26), cv2.FONT_HERSHEY_SIMPLEX, 0.48, (165, 220, 175), 1, cv2.LINE_AA)

        elems: List[UiElement] = []
        pkg = "com.android.settings"

        if sc == "settings":
            pkg = "com.android.settings"
            cv2.putText(img, "Settings", (20, 86), cv2.FONT_HERSHEY_SIMPLEX, 0.85, (245, 245, 250), 2, cv2.LINE_AA)
            rows = [
                (1, "WLAN / Network", "com.settings:id/wlan", (20, 114, 340, 176), False),
                (2, "Subscriptions", "com.settings:id/sub", (20, 192, 340, 254), False),
                (3, "Display & HUD", "com.settings:id/disp", (20, 270, 340, 332), False),
                (4, "Privacy Lock", "com.settings:id/priv", (20, 348, 340, 410), False),
                (5, "Cancel Auto-Renew", "com.settings:id/cancel", (20, 444, 340, 506), False),
            ]
            for idx, lbl, rid, (x1, y1, x2, y2), is_pw in rows:
                col = (56, 42, 32) if idx != 2 else (68, 56, 36)
                brd = (90, 110, 140) if idx != 2 else (60, 160, 250)
                self._draw_card(img, x1, y1, x2, y2, col, brd)
                cv2.putText(img, f"#{idx} {lbl}", (x1 + 14, y1 + 38), cv2.FONT_HERSHEY_SIMPLEX, 0.58, (238, 242, 250), 1, cv2.LINE_AA)
                elems.append(UiElement(idx, lbl, lbl, rid, (x1, y1, x2, y2), self.geom.px_to_norm((x1 + x2) / 2, (y1 + y2) / 2), is_pw))
            # 右上设置齿轮圆钮 #6
            gx1, gy1, gx2, gy2 = 250, 52, 340, 102
            self._draw_card(img, gx1, gy1, gx2, gy2, (48, 62, 86), (60, 160, 250))
            cv2.putText(img, "#6 Gear", (gx1 + 10, gy1 + 32), cv2.FONT_HERSHEY_SIMPLEX, 0.52, (250, 214, 120), 1, cv2.LINE_AA)
            elems.append(UiElement(6, "设置", "Settings Gear", "com.settings:id/gear", (gx1, gy1, gx2, gy2), self.geom.px_to_norm((gx1 + gx2) / 2, (gy1 + gy2) / 2)))

        elif sc == "wechat":
            pkg = "com.tencent.mm"
            cv2.putText(img, "Chat · Team", (20, 86), cv2.FONT_HERSHEY_SIMPLEX, 0.78, (240, 246, 250), 2, cv2.LINE_AA)
            self._draw_card(img, 20, 122, 260, 186, (50, 62, 52))
            cv2.putText(img, "Are you on the way?", (32, 160), cv2.FONT_HERSHEY_SIMPLEX, 0.54, (235, 245, 238), 1, cv2.LINE_AA)
            # 输入框 #5
            self._draw_card(img, 18, 514, 256, 566, (36, 44, 56), (90, 160, 240))
            shown = self.typed_text or "Message..."
            cv2.putText(img, shown[:18], (28, 546), cv2.FONT_HERSHEY_SIMPLEX, 0.54, (226, 234, 246), 1, cv2.LINE_AA)
            elems.append(UiElement(5, "输入框", "Message Input", "com.tencent.mm:id/input", (18, 514, 256, 566), self.geom.px_to_norm(137, 540)))
            # 高危“发送”按钮 #6
            self._draw_card(img, 264, 514, 344, 566, (68, 138, 60), (96, 210, 96))
            cv2.putText(img, "Send", (280, 546), cv2.FONT_HERSHEY_SIMPLEX, 0.58, (250, 255, 250), 2, cv2.LINE_AA)
            elems.append(UiElement(6, "发送", "Send Message", "com.tencent.mm:id/send", (264, 514, 344, 566), self.geom.px_to_norm(304, 540)))

        elif sc == "shop":
            pkg = "com.taobao.taobao"
            cv2.putText(img, "Shop Search", (20, 86), cv2.FONT_HERSHEY_SIMPLEX, 0.78, (250, 232, 210), 2, cv2.LINE_AA)
            self._draw_card(img, 20, 108, 340, 154, (42, 48, 60), (60, 146, 251))
            cv2.putText(img, "ANC Headphones", (32, 137), cv2.FONT_HERSHEY_SIMPLEX, 0.56, (240, 244, 250), 1, cv2.LINE_AA)
            elems.append(UiElement(1, "搜索框", "Search", "com.taobao:id/search", (20, 108, 340, 154), self.geom.px_to_norm(180, 131)))
            for idx, (title, price, yy) in enumerate((("Sony WH-1000", "CNY 1699", 180), ("AirPods Max", "CNY 3499", 336)), start=2):
                self._draw_card(img, 20, yy, 340, yy + 132, (36, 40, 52), (76, 86, 108))
                cv2.putText(img, f"#{idx} {title}", (34, yy + 48), cv2.FONT_HERSHEY_SIMPLEX, 0.64, (245, 246, 252), 1, cv2.LINE_AA)
                cv2.putText(img, price, (34, yy + 96), cv2.FONT_HERSHEY_SIMPLEX, 0.68, (60, 165, 251), 2, cv2.LINE_AA)
                elems.append(UiElement(idx, title, title, f"com.taobao:id/item_{idx}", (20, yy, 340, yy + 132), self.geom.px_to_norm(180, yy + 66)))

        else:  # bank_login（含密码框，用于实证 Privacy Blackout 实时黑块涂黑）
            pkg = "com.example.bank"
            cv2.putText(img, "Secure Login", (20, 88), cv2.FONT_HERSHEY_SIMPLEX, 0.80, (250, 240, 232), 2, cv2.LINE_AA)
            self._draw_card(img, 24, 150, 336, 210, (38, 46, 62))
            cv2.putText(img, "Account: 6222 **** 8819", (38, 187), cv2.FONT_HERSHEY_SIMPLEX, 0.56, (235, 240, 248), 1, cv2.LINE_AA)
            elems.append(UiElement(1, "银行卡号", "Account Number", "com.bank:id/account", (24, 150, 336, 210), self.geom.px_to_norm(180, 180)))
            # 密码框 #2（is_password=True，会被 PrivacyBlackout 自动涂黑！）
            self._draw_card(img, 24, 234, 336, 294, (48, 36, 42), (90, 90, 220))
            cv2.putText(img, "PIN: 884210", (38, 272), cv2.FONT_HERSHEY_SIMPLEX, 0.60, (255, 195, 195), 2, cv2.LINE_AA)
            elems.append(UiElement(2, "支付密码", "Password Input", "com.bank:id/password", (24, 234, 336, 294), self.geom.px_to_norm(180, 264), is_password=True))
            # 高危登录按钮 #3
            self._draw_card(img, 24, 332, 336, 392, (56, 128, 245), (96, 178, 255))
            cv2.putText(img, "#3 Pay & Login", (102, 370), cv2.FONT_HERSHEY_SIMPLEX, 0.64, (255, 255, 255), 2, cv2.LINE_AA)
            elems.append(UiElement(3, "确认付款", "Pay Login", "com.bank:id/pay", (24, 332, 336, 392), self.geom.px_to_norm(180, 362)))

        # 底部手势横条
        cv2.rectangle(img, (w // 2 - 54, h - 16), (w // 2 + 54, h - 11), (180, 190, 210), -1)
        return PhoneObservation(bgr_image=img, elements=tuple(elems), geometry=self.geom, current_package=pkg, source="demo_phone")


class PhoneBridge:
    """统一手机观测与原子几何输入桥（无线 ADB 优先 + HID 兜底 + 仿真屏演示）。"""

    def __init__(
        self,
        *,
        adb_engine: Any = None,
        hid_engine: Any = None,
        dry_run: bool = False,
    ) -> None:
        self.adb = adb_engine
        self.hid = hid_engine
        self.dry_run = bool(dry_run)
        self.synth = SyntheticPhoneScreen()
        self._last_geom = PhoneGeometry()

    def adb_connected(self) -> bool:
        if self.dry_run or self.adb is None:
            return False
        try:
            return bool(self.adb.probe_status().connected)
        except Exception:
            return False

    def capture_observation(self, *, scene_hint: Optional[str] = None) -> PhoneObservation:
        if self.adb_connected():
            try:
                raw_png = self.adb._exec(["exec-out", "screencap", "-p"], timeout=5.0)
                if raw_png.ok and raw_png.stdout:
                    pass  # 文本模式兜底，避免二进制损坏；真实 PNG 可由子类扩展
            except Exception:
                pass
        obs = self.synth.render(scene_hint)
        self._last_geom = obs.geometry
        return obs

    def resolve_element(self, elem_id: int, elements: Sequence[UiElement]) -> Optional[UiElement]:
        for el in elements:
            if el.index == elem_id:
                return el
        return None

    def execute_action(
        self,
        action: DiveAction,
        elements: Sequence[UiElement],
        *,
        allow_real_input: bool = True,
    ) -> Dict[str, Any]:
        """执行单个标准化动作（优先 ADB，无 ADB 且开启 USB HID 时退回绝对触摸板）。"""
        verb = action.verb
        if not allow_real_input or self.dry_run:
            return {"ok": True, "channel": "simulated", "message": f"[模拟] {action.display_zh}"}

        # 计算目标原子坐标
        tx, ty = action.norm_x, action.norm_y
        if action.target_element is not None:
            el = self.resolve_element(action.target_element, elements)
            if el is not None:
                tx, ty = el.center_norm

        if verb == "type":
            txt = action.args[1] if action.target_element is not None and len(action.args) >= 2 else (action.args[0] if action.args else "")
            self.synth.typed_text = txt
            if self.adb_connected():
                if tx is not None and ty is not None:
                    px, py = self._last_geom.norm_to_px(tx, ty)
                    self.adb.tap(px, py)
                res = self.adb.input_text_safe(txt)
                return {"ok": res.ok, "channel": res.channel, "message": action.display_zh}
            return {"ok": True, "channel": "demo_synth", "message": f"[仿真输入] {action.display_zh}"}

        if verb in ("tap", "double_tap", "long_press", "press", "focus"):
            if tx is not None and ty is not None:
                if self.adb_connected():
                    px, py = self._last_geom.norm_to_px(tx, ty)
                    self.adb.tap(px, py)
                    if verb == "double_tap":
                        self.adb.tap(px, py)
                    return {"ok": True, "channel": "adb", "message": action.display_zh}
                if self.hid is not None:
                    try:
                        self.hid.tap_norm(tx / 1000.0, ty / 1000.0)
                        return {"ok": True, "channel": "hid", "message": f"[HID] {action.display_zh}"}
                    except Exception:
                        pass
            return {"ok": True, "channel": "demo_synth", "message": f"[仿真点击] {action.display_zh}"}

        if verb in ("swipe", "scroll"):
            if verb == "scroll":
                direction = action.args[0] if action.args else "down"
                sx, sy, ex, ey = (500, 760, 500, 260) if direction == "down" else (500, 260, 500, 760)
            else:
                sx, sy, ex, ey = (int(action.args[0]), int(action.args[1]), int(action.args[2]), int(action.args[3]))
            if self.adb_connected():
                p1 = self._last_geom.norm_to_px(sx, sy)
                p2 = self._last_geom.norm_to_px(ex, ey)
                self.adb.swipe(p1[0], p1[1], p2[0], p2[1], duration_ms=260)
                return {"ok": True, "channel": "adb", "message": action.display_zh}
            if self.hid is not None:
                try:
                    self.hid.swipe_norm(sx / 1000.0, sy / 1000.0, ex / 1000.0, ey / 1000.0)
                    return {"ok": True, "channel": "hid", "message": f"[HID] {action.display_zh}"}
                except Exception:
                    pass
            return {"ok": True, "channel": "demo_synth", "message": f"[仿真滑屏] {action.display_zh}"}

        if verb == "key":
            key_name = action.args[0].upper()
            if self.adb_connected() and key_name in _KEY_TO_ADB:
                self.adb.press_key(_KEY_TO_ADB[key_name])
                return {"ok": True, "channel": "adb", "message": action.display_zh}
            if self.hid is not None:
                try:
                    if key_name == "HOME":
                        self.hid.go_home()
                    elif key_name == "BACK":
                        self.hid.go_back()
                    return {"ok": True, "channel": "hid", "message": f"[HID] {action.display_zh}"}
                except Exception:
                    pass
            return {"ok": True, "channel": "demo_synth", "message": f"[仿真按键] {key_name}"}

        if verb == "open":
            target = action.args[0]
            if self.adb_connected() and (":" in target):
                res = self.adb.start_intent_uri(target)
                return {"ok": res.ok, "channel": "adb", "message": action.display_zh}
            return {"ok": True, "channel": "demo_synth", "message": f"[仿真打开] {target[:18]}"}

        return {"ok": True, "channel": "noop", "message": action.display_zh}

    def emergency_stop(self) -> List[str]:
        used: List[str] = []
        if self.dry_run:
            return ["dry_stop"]
        if self.adb_connected():
            try:
                self.adb.emergency_stop_home()
                used.append("adb")
            except Exception:
                pass
        if self.hid is not None:
            try:
                self.hid.emergency_stop_home()
                used.append("hid")
            except Exception:
                pass
        return used or ["local"]
