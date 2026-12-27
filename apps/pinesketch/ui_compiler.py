"""PineSketch 模式 A：白纸即真实控制器（VLM 控件编译 + 动作白名单 + 食指单应性戳控）。

安全与硬件红线：
1. 严格动作白名单 `ALLOWED_ACTIONS`：绝不允许 VLM 输出任意 shell 命令或未授权按键！
2. HID 快捷键全部使用真实 8B Boot Keyboard Usage ID（对齐 `pinecore.hid_bridge`）。
3. `extract_index_fingertip_2d` 严格跳过 `nn.HandLandmarks` 扁平 `obj.points` 前 8 个角点，
   只取 2D `(x, y)` 像素，绝不读取手部相对深度分量。
4. 悬停/轻戳超过 `350ms` 触发真实物理执行 + 冷却防连击 + 涟漪反馈 + B25 确认闪灯。
"""

from __future__ import annotations

import json
import math
import re
from dataclasses import dataclass, field
from typing import Any, Callable, Dict, List, Optional, Sequence, Tuple

import numpy as np

try:
    import cv2  # type: ignore

    HAS_CV2 = True
except Exception:  # pragma: no cover
    cv2 = None  # type: ignore
    HAS_CV2 = False

try:
    from pinecore.config import MAP_MODELS
    from pinecore.hid_bridge import (
        ASCII_KEYMAP,
        KEY_DOWN,
        KEY_ENTER,
        KEY_ESC,
        KEY_F5,
        KEY_LEFT,
        KEY_PAGEDOWN,
        KEY_PAGEUP,
        KEY_RIGHT,
        KEY_SPACE,
        KEY_UP,
        MOD_LCTRL,
        MOD_LGUI,
        MOD_LSHIFT,
        MOD_NONE,
    )
except ImportError:  # pragma: no cover
    raise RuntimeError("PineSketch 依赖 pinecore 底座，请确认部署包内包含 pinecore/")


@dataclass(frozen=True)
class ActionSpec:
    """经过安全审查的固定动作映射（严禁动态命令执行）。"""

    action_id: str
    target: str               # "hid" | "lx04" | "mijia"
    label: str
    modifiers: int = 0
    keycode: int = 0
    lx04_action: str = ""
    lx04_text: str = ""
    mijia_shortcut: str = ""


# 严格动作白名单（对齐标准 8B Boot Keyboard Page 0x07 与 LX04 桥接动作）
ALLOWED_ACTIONS: Dict[str, ActionSpec] = {
    "play_pause": ActionSpec("play_pause", "hid", "播放/暂停", MOD_NONE, KEY_SPACE),
    "next_track": ActionSpec("next_track", "hid", "下一曲", MOD_LCTRL, KEY_RIGHT),
    "prev_track": ActionSpec("prev_track", "hid", "上一曲", MOD_LCTRL, KEY_LEFT),
    "screenshot": ActionSpec("screenshot", "hid", "截图", MOD_LGUI | MOD_LSHIFT, ASCII_KEYMAP["s"][1]),
    "page_next": ActionSpec("page_next", "hid", "下一页", MOD_NONE, KEY_PAGEDOWN),
    "page_prev": ActionSpec("page_prev", "hid", "上一页", MOD_NONE, KEY_PAGEUP),
    "undo": ActionSpec("undo", "hid", "撤销", MOD_LCTRL, ASCII_KEYMAP["z"][1]),
    "copy": ActionSpec("copy", "hid", "复制", MOD_LCTRL, ASCII_KEYMAP["c"][1]),
    "paste": ActionSpec("paste", "hid", "粘贴", MOD_LCTRL, ASCII_KEYMAP["v"][1]),
    "vol_up": ActionSpec("vol_up", "hid", "音量加", MOD_NONE, KEY_UP),
    "vol_down": ActionSpec("vol_down", "hid", "音量减", MOD_NONE, KEY_DOWN),
    "mute": ActionSpec("mute", "hid", "静音", MOD_NONE, ASCII_KEYMAP["m"][1]),
    "slideshow": ActionSpec("slideshow", "hid", "放映", MOD_NONE, KEY_F5),
    "enter": ActionSpec("enter", "hid", "确认", MOD_NONE, KEY_ENTER),
    "esc": ActionSpec("esc", "hid", "返回", MOD_NONE, KEY_ESC),
    # 联动桌上小爱音箱 LX04（需配置 PINESPARK_LX04_URL）
    "lx04_play_pause": ActionSpec("lx04_play_pause", "lx04", "小爱播停", lx04_action="play_pause"),
    "lx04_next": ActionSpec("lx04_next", "lx04", "小爱下首", lx04_action="next_track"),
    "lx04_prev": ActionSpec("lx04_prev", "lx04", "小爱上首", lx04_action="prev_track"),
    "lx04_vol_up": ActionSpec("lx04_vol_up", "lx04", "小爱加音", lx04_action="vol_up"),
    "lx04_vol_down": ActionSpec("lx04_vol_down", "lx04", "小爱减音", lx04_action="vol_down"),
    "lx04_tts_ready": ActionSpec("lx04_tts_ready", "lx04", "小爱播报", lx04_action="tts", lx04_text="白纸遥控器已触发"),
    # 联动米家 MIoT（严格仅限安全环境/照明/窗帘/场景动作，严禁门锁/断路器/安防）
    "mijia_light_toggle": ActionSpec("mijia_light_toggle", "mijia", "米家灯光", mijia_shortcut="light_toggle"),
    "mijia_fan_toggle": ActionSpec("mijia_fan_toggle", "mijia", "米家风扇", mijia_shortcut="fan_toggle"),
    "mijia_ac_toggle": ActionSpec("mijia_ac_toggle", "mijia", "米家空调", mijia_shortcut="ac_toggle"),
    "mijia_curtain_toggle": ActionSpec("mijia_curtain_toggle", "mijia", "米家窗帘", mijia_shortcut="curtain_toggle"),
    "mijia_scene_home": ActionSpec("mijia_scene_home", "mijia", "回家场景", mijia_shortcut="scene_home"),
    "mijia_scene_movie": ActionSpec("mijia_scene_movie", "mijia", "观影场景", mijia_shortcut="scene_movie"),
}

# 手写中英文标签到白名单动作的受控别名表（仅映射到 ALLOWED_ACTIONS 内条目）
_LABEL_ALIASES: Tuple[Tuple[str, str], ...] = (
    ("小爱下一", "lx04_next"),
    ("小爱上一", "lx04_prev"),
    ("小爱暂停", "lx04_play_pause"),
    ("小爱播放", "lx04_play_pause"),
    ("播放", "play_pause"),
    ("暂停", "play_pause"),
    ("play", "play_pause"),
    ("下一", "next_track"),
    ("切歌", "next_track"),
    ("next", "next_track"),
    ("上一", "prev_track"),
    ("prev", "prev_track"),
    ("截图", "screenshot"),
    ("shot", "screenshot"),
    ("翻页", "page_next"),
    ("下页", "page_next"),
    ("page", "page_next"),
    ("上页", "page_prev"),
    ("撤销", "undo"),
    ("undo", "undo"),
    ("复制", "copy"),
    ("copy", "copy"),
    ("粘贴", "paste"),
    ("paste", "paste"),
    ("静音", "mute"),
    ("mute", "mute"),
    ("放映", "slideshow"),
    ("音量+", "vol_up"),
    ("音量-", "vol_down"),
    ("吸顶灯", "mijia_light_toggle"),
    ("台灯", "mijia_light_toggle"),
    ("开灯", "mijia_light_toggle"),
    ("关灯", "mijia_light_toggle"),
    ("lamp", "mijia_light_toggle"),
    ("light", "mijia_light_toggle"),
    ("风扇", "mijia_fan_toggle"),
    ("fan", "mijia_fan_toggle"),
    ("空调", "mijia_ac_toggle"),
    ("ac", "mijia_ac_toggle"),
    ("窗帘", "mijia_curtain_toggle"),
    ("curtain", "mijia_curtain_toggle"),
    ("回家", "mijia_scene_home"),
    ("scene", "mijia_scene_home"),
    ("观影", "mijia_scene_movie"),
    ("影院", "mijia_scene_movie"),
    ("movie", "mijia_scene_movie"),
)

DEFAULT_OFFLINE_SEQUENCE = ("play_pause", "next_track", "screenshot", "page_next")

COMPILE_UI_PROMPT = (
    "你是 PineSketch 白纸界面编译器。请识别矫正后的白纸照片上所有清晰手绘矩形按钮框，"
    "输出严格 JSON（不要多余文字）："
    '{"controls":[{"label":"按钮文字","bbox":[x1,y1,x2,y2],"action":"仅限白名单动作ID","confidence":0.95}]}。'
    f"其中 bbox 为归一化 0..1000 整数坐标；action 必须严格从以下集合选择：{','.join(sorted(ALLOWED_ACTIONS.keys()))}。"
)


@dataclass(frozen=True)
class PaperControl:
    """编译后的单个手绘实体按钮控件（坐标为矫正画布像素）。"""

    control_id: str
    label: str
    bbox: Tuple[int, int, int, int]   # (x1, y1, x2, y2)
    action: str
    target: str                       # "hid" | "lx04"
    confidence: float = 0.9

    def contains(self, u: float, v: float, *, pad: float = 6.0) -> bool:
        x1, y1, x2, y2 = self.bbox
        return (x1 - pad) <= u <= (x2 + pad) and (y1 - pad) <= v <= (y2 + pad)

    @property
    def center(self) -> Tuple[int, int]:
        x1, y1, x2, y2 = self.bbox
        return ((x1 + x2) // 2, (y1 + y2) // 2)

    def to_dict(self) -> Dict[str, Any]:
        return {
            "id": self.control_id,
            "label": self.label,
            "bbox": list(self.bbox),
            "action": self.action,
            "target": self.target,
            "confidence": round(self.confidence, 2),
        }


@dataclass(frozen=True)
class CompiledUiResult:
    """一次白纸 UI 编译的结果与安全审计记录。"""

    controls: List[PaperControl]
    rejected_actions: List[str]
    source: str               # "vlm" | "offline_contours" | "demo"
    raw_summary: str = ""


def _resolve_allowed_action(raw_action: str, label: str) -> Optional[str]:
    cand = str(raw_action or "").strip().lower()
    if cand in ALLOWED_ACTIONS:
        return cand
    # 绝不放行含空格/分号/路径/shell 关键字的伪造动作
    if any(ch in cand for ch in (";", "|", "&", "$", "`", "/", "\\", " ")):
        return None
    low_label = str(label or "").strip().lower()
    # 仅在 raw_action 为空时根据安全别名表兜底匹配
    if not cand and low_label:
        for token, aid in _LABEL_ALIASES:
            if token in low_label:
                return aid
    return None


def _extract_json_object(raw_text: str) -> Optional[Dict[str, Any]]:
    text = (raw_text or "").strip()
    if not text:
        return None
    fenced = re.search(r"```(?:json)?\s*(\{.*?\})\s*```", text, flags=re.DOTALL | re.IGNORECASE)
    if fenced:
        text = fenced.group(1).strip()
    else:
        s = text.find("{")
        e = text.rfind("}")
        if s != -1 and e > s:
            text = text[s : e + 1]
    text = re.sub(r",\s*([}\]])", r"\1", text)
    try:
        obj = json.loads(text)
        return obj if isinstance(obj, dict) else None
    except ValueError:
        return None


def _scale_bbox(raw_bbox: Any, canvas_w: int, canvas_h: int) -> Optional[Tuple[int, int, int, int]]:
    if not isinstance(raw_bbox, (list, tuple)) or len(raw_bbox) != 4:
        return None
    try:
        x1, y1, x2, y2 = (float(v) for v in raw_bbox)
    except (TypeError, ValueError):
        return None
    if not all(math.isfinite(v) for v in (x1, y1, x2, y2)):
        return None
    mx = max(abs(x1), abs(y1), abs(x2), abs(y2))
    if mx <= 1.05:
        x1, x2 = x1 * canvas_w, x2 * canvas_w
        y1, y2 = y1 * canvas_h, y2 * canvas_h
    elif mx <= 1005.0 and (canvas_w < 900 or canvas_h < 900):
        # 兼容 VLM 常用的 0..1000 归一化框
        x1, x2 = x1 / 1000.0 * canvas_w, x2 / 1000.0 * canvas_w
        y1, y2 = y1 / 1000.0 * canvas_h, y2 / 1000.0 * canvas_h
    ix1 = max(0, min(canvas_w - 2, int(round(min(x1, x2)))))
    iy1 = max(0, min(canvas_h - 2, int(round(min(y1, y2)))))
    ix2 = max(ix1 + 1, min(canvas_w - 1, int(round(max(x1, x2)))))
    iy2 = max(iy1 + 1, min(canvas_h - 1, int(round(max(y1, y2)))))
    if (ix2 - ix1) < 18 or (iy2 - iy1) < 18:
        return None
    return (ix1, iy1, ix2, iy2)


def parse_compiled_ui(raw_text: str, canvas_w: int = 640, canvas_h: int = 480) -> CompiledUiResult:
    """解析 `MiniCPM-V-4.7` 输出的控件列表，严格拦截一切非白名单危险动作。"""
    parsed = _extract_json_object(raw_text)
    if parsed is None:
        return CompiledUiResult(controls=[], rejected_actions=[], source="vlm", raw_summary="JSON解析失败")
    items = parsed.get("controls")
    if not isinstance(items, list):
        return CompiledUiResult(controls=[], rejected_actions=[], source="vlm", raw_summary="缺少controls")

    controls: List[PaperControl] = []
    rejected: List[str] = []
    for idx, item in enumerate(items[:12]):
        if not isinstance(item, dict):
            continue
        label = str(item.get("label") or f"BTN{idx + 1}").strip()[:18]
        bbox = _scale_bbox(item.get("bbox"), canvas_w, canvas_h)
        if bbox is None:
            continue
        raw_act = str(item.get("action") or "").strip()
        aid = _resolve_allowed_action(raw_act, label)
        if aid is None:
            rejected.append(raw_act or f"empty:{label}")
            continue
        spec = ALLOWED_ACTIONS[aid]
        try:
            conf = max(0.0, min(1.0, float(item.get("confidence", 0.9))))
        except (TypeError, ValueError):
            conf = 0.85
        controls.append(
            PaperControl(
                control_id=f"c{len(controls) + 1}",
                label=label or spec.label,
                bbox=bbox,
                action=spec.action_id,
                target=spec.target,
                confidence=conf,
            )
        )
    return CompiledUiResult(
        controls=controls,
        rejected_actions=rejected,
        source="vlm",
        raw_summary=f"识别{len(controls)}框,拦截{len(rejected)}非法动作",
    )


def compile_boxes_offline(warped_img: np.ndarray) -> CompiledUiResult:
    """离线零 Key 启发式轮廓编译器：从矫正白纸图提取手绘矩形按钮框并绑定白名单动作。"""
    if not HAS_CV2:
        return CompiledUiResult(controls=[], rejected_actions=[], source="offline_contours", raw_summary="无OpenCV")
    gray = warped_img if warped_img.ndim == 2 else cv2.cvtColor(warped_img, cv2.COLOR_BGR2GRAY)
    h, w = gray.shape[:2]
    blur = cv2.GaussianBlur(gray, (5, 5), 0)
    mask = cv2.adaptiveThreshold(blur, 255, cv2.ADAPTIVE_THRESH_GAUSSIAN_C, cv2.THRESH_BINARY_INV, 25, 18)
    mask = cv2.dilate(mask, np.ones((3, 3), dtype=np.uint8), iterations=1)
    # 屏蔽外围裁切线
    mask[:6, :] = 0
    mask[max(0, h - 6) :, :] = 0
    mask[:, :6] = 0
    mask[:, max(0, w - 6) :] = 0

    contours, _ = cv2.findContours(mask, cv2.RETR_EXTERNAL, cv2.CHAIN_APPROX_SIMPLE)
    boxes: List[Tuple[int, int, int, int]] = []
    min_area = w * h * 0.015
    max_area = w * h * 0.28
    for cnt in contours:
        x, y, bw, bh = cv2.boundingRect(cnt)
        area = bw * bh
        if area < min_area or area > max_area:
            continue
        aspect = max(bw, bh) / max(1.0, min(bw, bh))
        if aspect > 2.6:
            continue
        peri = cv2.arcLength(cnt, True)
        approx = cv2.approxPolyDP(cnt, 0.05 * peri, True)
        if 4 <= len(approx) <= 8:
            # 排除与已有大框高度重叠的内框
            dup = False
            for ox1, oy1, ox2, oy2 in boxes:
                ix = max(0, min(x + bw, ox2) - max(x, ox1))
                iy = max(0, min(y + bh, oy2) - max(y, oy1))
                if ix * iy > 0.55 * min(area, (ox2 - ox1) * (oy2 - oy1)):
                    dup = True
                    break
            if not dup:
                boxes.append((x, y, x + bw, y + bh))

    # 按行（y 桶）再按 x 排序，贴合从左到右读按钮习惯
    boxes.sort(key=lambda b: (b[1] // max(1, h // 5), b[0]))
    controls: List[PaperControl] = []
    for idx, bbox in enumerate(boxes[:8]):
        aid = DEFAULT_OFFLINE_SEQUENCE[idx] if idx < len(DEFAULT_OFFLINE_SEQUENCE) else "enter"
        spec = ALLOWED_ACTIONS[aid]
        controls.append(
            PaperControl(
                control_id=f"c{idx + 1}",
                label=spec.label,
                bbox=bbox,
                action=spec.action_id,
                target=spec.target,
                confidence=0.82,
            )
        )
    return CompiledUiResult(
        controls=controls,
        rejected_actions=[],
        source="offline_contours",
        raw_summary=f"离线识别{len(controls)}个手绘框",
    )


def build_mijia_demo_controls(canvas_w: int = 640, canvas_h: int = 480) -> List[PaperControl]:
    """米家联动示范纸 4 键布局（开灯 / 风扇 / 窗帘 / 观影场景，零道具演示白纸控家电）。"""
    specs = (
        ("开灯", "mijia_light_toggle", 0.055, 0.16, 0.26, 0.39),
        ("风扇", "mijia_fan_toggle", 0.29, 0.16, 0.495, 0.39),
        ("窗帘", "mijia_curtain_toggle", 0.525, 0.16, 0.73, 0.39),
        ("观影", "mijia_scene_movie", 0.76, 0.16, 0.945, 0.39),
    )
    out: List[PaperControl] = []
    for idx, (label, aid, x1, y1, x2, y2) in enumerate(specs, start=1):
        spec = ALLOWED_ACTIONS[aid]
        out.append(
            PaperControl(
                control_id=f"mijia_demo_{idx}",
                label=label,
                bbox=(round(x1 * canvas_w), round(y1 * canvas_h), round(x2 * canvas_w), round(y2 * canvas_h)),
                action=spec.action_id,
                target=spec.target,
                confidence=1.0,
            )
        )
    return out


def build_demo_controls(canvas_w: int = 640, canvas_h: int = 480) -> List[PaperControl]:
    """对应 `demo_canvas.png` 透视矫正后的 4 个标准按钮兜底布局。"""
    specs = (
        ("PLAY", "play_pause", 0.055, 0.16, 0.26, 0.39),
        ("NEXT", "next_track", 0.29, 0.16, 0.495, 0.39),
        ("SHOT", "screenshot", 0.525, 0.16, 0.73, 0.39),
        ("PAGE", "page_next", 0.76, 0.16, 0.945, 0.39),
    )
    out: List[PaperControl] = []
    for idx, (label, aid, x1, y1, x2, y2) in enumerate(specs, start=1):
        spec = ALLOWED_ACTIONS[aid]
        out.append(
            PaperControl(
                control_id=f"demo_{idx}",
                label=label,
                bbox=(round(x1 * canvas_w), round(y1 * canvas_h), round(x2 * canvas_w), round(y2 * canvas_h)),
                action=spec.action_id,
                target=spec.target,
                confidence=1.0,
            )
        )
    return out


class UiCompiler:
    """白纸 UI 编译器：优先调用 `MiniCPM-V-4.7`，断网/无 Key 自动降级轮廓编译。"""

    def __init__(self, map_client: Any = None) -> None:
        self.map_client = map_client
        self.last_result: Optional[CompiledUiResult] = None

    def compile(
        self,
        warped_img: np.ndarray,
        jpeg_bytes: Optional[bytes] = None,
        *,
        use_vlm: bool = True,
    ) -> CompiledUiResult:
        h, w = warped_img.shape[:2]
        if use_vlm and jpeg_bytes and self.map_client is not None:
            try:
                raw = self.map_client.chat_vision(
                    jpeg_bytes,
                    COMPILE_UI_PROMPT,
                    model=MAP_MODELS.get("vision_pro", "MiniCPM-V-4.7-35B-A3B"),
                    enable_thinking=False,
                    max_tokens=420,
                    temperature=0.1,
                )
                res = parse_compiled_ui(raw, canvas_w=w, canvas_h=h)
                if res.controls:
                    self.last_result = res
                    return res
            except Exception:
                pass
        res = compile_boxes_offline(warped_img)
        if not res.controls:
            res = CompiledUiResult(controls=build_demo_controls(w, h), rejected_actions=[], source="demo", raw_summary="加载内置4键")
        self.last_result = res
        return res


def extract_index_fingertip_2d(points: Sequence[Any]) -> Optional[Tuple[float, float]]:
    """从 MaixPy `nn.HandLandmarks` 扁平 `obj.points` 或通用点序列安全提取食指尖(索引 8) 2D `(x, y)`。

    官方扁平格式：前 8 个数值为手框 4 角点，随后 21×3 项为 `(x, y, rel_depth)`，
    此处**严格跳过相对深度分量**，绝不读取或混用任何深度轴！
    """
    if not points:
        return None
    first = points[0]
    if isinstance(first, (int, float)) and not isinstance(first, bool):
        n = len(points)
        if n >= 8 + 9 * 3:
            base = 8 + 8 * 3
            fx, fy = float(points[base]), float(points[base + 1])
            if math.isfinite(fx) and math.isfinite(fy):
                return (fx, fy)
        return None
    if len(points) > 8:
        pt = points[8]
        if isinstance(pt, (tuple, list)) and len(pt) >= 2:
            fx, fy = float(pt[0]), float(pt[1])
        elif isinstance(pt, dict) and "x" in pt and "y" in pt:
            fx, fy = float(pt["x"]), float(pt["y"])
        elif hasattr(pt, "x") and hasattr(pt, "y"):
            fx, fy = float(pt.x), float(pt.y)
        else:
            return None
        if math.isfinite(fx) and math.isfinite(fy):
            return (fx, fy)
    return None


@dataclass(frozen=True)
class RippleEffect:
    """纸面戳控确认涟漪动画状态。"""

    u: float
    v: float
    label: str
    action: str
    started_at: float
    duration_sec: float = 0.55

    def progress(self, now: float) -> float:
        return max(0.0, min(1.0, (now - self.started_at) / max(0.05, self.duration_sec)))


class HoverTriggerController:
    """食指单应性映射悬停触发器（>350ms 触发真实执行 + 冷却 + 涟漪）。"""

    def __init__(
        self,
        *,
        hover_ms: float = 350.0,
        cooldown_sec: float = 0.85,
        executor: Optional[Callable[[ActionSpec], bool]] = None,
    ) -> None:
        self.hover_ms = max(50.0, float(hover_ms))
        self.cooldown_sec = max(0.1, float(cooldown_sec))
        self._executor = executor
        self._active_id: Optional[str] = None
        self._hover_since: Optional[float] = None
        self._last_fire_ts: float = -1e9
        self.active_progress: float = 0.0
        self.last_hovered_id: Optional[str] = None
        self.ripples: List[RippleEffect] = []
        self.trigger_log: List[Tuple[float, str, str]] = []

    def reset(self) -> None:
        self._active_id = None
        self._hover_since = None
        self.active_progress = 0.0
        self.last_hovered_id = None

    def update(
        self,
        canvas_xy: Optional[Tuple[float, float]],
        controls: Sequence[PaperControl],
        timestamp: float,
    ) -> Optional[PaperControl]:
        """更新当前帧映射到纸面的食指尖 `(u, v)`；触发时返回被执行的控件。"""
        # 清理过期涟漪
        self.ripples = [r for r in self.ripples if (timestamp - r.started_at) < r.duration_sec]

        if canvas_xy is None:
            self._active_id = None
            self._hover_since = None
            self.active_progress = 0.0
            self.last_hovered_id = None
            return None

        u, v = canvas_xy
        hit: Optional[PaperControl] = None
        for ctrl in controls:
            if ctrl.contains(u, v):
                hit = ctrl
                break

        if hit is None:
            self._active_id = None
            self._hover_since = None
            self.active_progress = 0.0
            self.last_hovered_id = None
            return None

        self.last_hovered_id = hit.control_id
        if (timestamp - self._last_fire_ts) < self.cooldown_sec:
            self.active_progress = 0.0
            return None

        if self._active_id != hit.control_id:
            self._active_id = hit.control_id
            self._hover_since = float(timestamp)
            self.active_progress = 0.0
            return None

        assert self._hover_since is not None
        elapsed_ms = max(0.0, (float(timestamp) - self._hover_since) * 1000.0)
        self.active_progress = max(0.0, min(1.0, elapsed_ms / self.hover_ms))
        if elapsed_ms < self.hover_ms:
            return None

        # 再次硬核校验白名单后才执行
        spec = ALLOWED_ACTIONS.get(hit.action)
        if spec is None:
            self.reset()
            return None

        if self._executor is not None:
            self._executor(spec)
        self._last_fire_ts = float(timestamp)
        self._active_id = None
        self._hover_since = None
        self.active_progress = 0.0
        self.ripples.append(RippleEffect(u=u, v=v, label=hit.label, action=spec.action_id, started_at=float(timestamp)))
        self.trigger_log.append((float(timestamp), hit.control_id, spec.action_id))
        return hit
