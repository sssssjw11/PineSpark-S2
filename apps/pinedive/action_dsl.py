"""PineDive 流式逐行 Action Grammar DSL 解析器（复刻 Freefall 边流边判边执行架构）。

支持三类白名单动词：
1. 操控类：`tap`, `double_tap`, `long_press`, `swipe`, `scroll`, `press`, `type`, `focus`, `key`, `open`, `wait`, `inspect`
2. 墨迹引导类（Guide / Click-Through Ink，绝不点击手机）：`point`, `circle`, `arrow`, `highlight`, `clear`
3. 语音/任务类：`say`, `done`, `task`, `note`
"""

from __future__ import annotations

import re
import shlex
import time
from dataclasses import dataclass, field
from typing import List, Optional, Tuple

CONTROL_VERBS = frozenset(
    {
        "tap",
        "double_tap",
        "long_press",
        "swipe",
        "scroll",
        "press",
        "type",
        "focus",
        "key",
        "open",
        "wait",
        "inspect",
    }
)
INK_VERBS = frozenset({"point", "circle", "arrow", "highlight", "clear"})
META_VERBS = frozenset({"say", "done", "task", "note"})
ACTION_VERBS = CONTROL_VERBS | INK_VERBS | META_VERBS

ALLOWED_KEYS = frozenset({"HOME", "BACK", "RECENTS", "ENTER", "VOL_UP", "VOL_DOWN", "ESC", "TAB", "SPACE"})
SENSITIVE_LOG_WORDS = ("password", "passwd", "密码", "验证码", "cvv", "pin", "otp", "银行卡", "口令")

_ELEM_REF_RE = re.compile(r"^#(\d{1,3})$")


class ActionParseError(ValueError):
    """非白名单动词或非法参数语法错误。"""


@dataclass(frozen=True)
class DiveAction:
    """解析后的单条标准化跨端动作。"""

    verb: str
    args: Tuple[str, ...]
    raw_line: str
    target_element: Optional[int] = None
    norm_x: Optional[int] = None
    norm_y: Optional[int] = None
    risk_level: str = "safe"        # "safe" | "confirm" | "blocked"
    requires_confirm: bool = False
    display_zh: str = ""


@dataclass(frozen=True)
class InkAnnotation:
    """点击穿透引导墨迹图元（0..1000 归一化坐标，跨分辨率与硬件 HUD/Web SVG 共享）。"""

    kind: str         # "point" | "circle" | "arrow" | "highlight" | "ripple"
    x1: int
    y1: int
    x2: int = 0
    y2: int = 0
    radius: int = 44
    label: str = ""
    color: str = "yellow"   # "yellow" | "orange" | "cyan" | "red"
    created_at: float = field(default_factory=time.monotonic)


def _clamp_norm(value: str) -> int:
    try:
        iv = int(round(float(value)))
    except ValueError as exc:
        raise ActionParseError(f"非法坐标值: {value!r}") from exc
    return max(0, min(1000, iv))


def _tokenize_line(line: str) -> List[str]:
    try:
        return shlex.split(line, posix=True)
    except ValueError as exc:
        raise ActionParseError(f"引号未闭合或语法错误: {exc}") from exc


def _build_display_zh(verb: str, args: Tuple[str, ...], elem_id: Optional[int]) -> str:
    if verb == "point":
        lbl = args[2] if len(args) >= 3 else (args[1] if elem_id is not None and len(args) >= 2 else "")
        target = f"#{elem_id}" if elem_id is not None else f"({args[0]},{args[1]})"
        return f"标注 {target} {lbl}".strip()
    if verb == "circle":
        return f"圈出目标 ({args[0]},{args[1]})"
    if verb == "arrow":
        return f"箭头指引 → ({args[2]},{args[3]})"
    if verb == "highlight":
        return f"高亮区域 ({args[0]},{args[1]})"
    if verb == "clear":
        return "清除墨迹层"
    if verb == "press":
        return f"点击元素 #{elem_id}"
    if verb == "focus":
        return f"聚焦元素 #{elem_id}"
    if verb == "type":
        txt = args[1] if elem_id is not None and len(args) >= 2 else (args[0] if args else "")
        shown = "***" if any(k in txt.lower() for k in SENSITIVE_LOG_WORDS) else txt[:14]
        return f"输入 \"{shown}\""
    if verb in ("tap", "double_tap", "long_press"):
        label = {"tap": "点击", "double_tap": "双击", "long_press": "长按"}[verb]
        return f"{label} ({args[0]},{args[1]})"
    if verb == "swipe":
        return f"滑动 ({args[0]},{args[1]})→({args[2]},{args[3]})"
    if verb == "scroll":
        direction = args[0] if args else "down"
        return f"滚动 {'向下' if direction == 'down' else '向上'}"
    if verb == "key":
        return f"按键 {args[0].upper()}"
    if verb == "open":
        return f"打开 {args[0][:18]}"
    if verb == "wait":
        return f"等待 {args[0]}ms"
    if verb == "say":
        return f"播报：{args[0][:18]}"
    if verb == "done":
        return f"完成：{args[0][:18] if args else '任务结束'}"
    if verb == "task":
        return f"子任务：{' '.join(args)[:18]}"
    if verb == "note":
        return f"记录：{args[0][:18]}"
    return f"{verb} {' '.join(args)[:18]}".strip()


def parse_action_line(line: str) -> Optional[DiveAction]:
    """解析单行 Freefall Action DSL；空行或 `#` 注释返回 None，非法指令抛 `ActionParseError`。"""
    raw = str(line or "").strip()
    if not raw or raw.startswith("#") or raw.startswith("//"):
        return None
    # 剥离 Markdown 代码围栏与列表序号前缀
    if raw.startswith("```"):
        return None
    cleaned = re.sub(r"^(?:\d+[.)]\s+|-\s+)", "", raw).strip()
    if not cleaned:
        return None

    tokens = _tokenize_line(cleaned)
    if not tokens:
        return None
    verb = tokens[0].lower()
    if verb not in ACTION_VERBS:
        raise ActionParseError(f"非白名单动作动词: {verb!r}")
    args = tuple(tokens[1:])

    elem_id: Optional[int] = None
    nx: Optional[int] = None
    ny: Optional[int] = None

    if verb in ("tap", "double_tap", "long_press"):
        if len(args) < 2:
            raise ActionParseError(f"{verb} 需要 x y 两个坐标参数")
        nx, ny = _clamp_norm(args[0]), _clamp_norm(args[1])
        args = (str(nx), str(ny))
    elif verb in ("swipe", "arrow"):
        if len(args) < 4:
            raise ActionParseError(f"{verb} 需要 x1 y1 x2 y2 四个坐标参数")
        c = tuple(_clamp_norm(a) for a in args[:4])
        nx, ny = c[0], c[1]
        args = tuple(str(v) for v in c) + args[4:]
    elif verb == "circle":
        if len(args) < 2:
            raise ActionParseError("circle 需要 x y [r]")
        nx, ny = _clamp_norm(args[0]), _clamp_norm(args[1])
        rad = max(16, min(220, int(round(float(args[2]))))) if len(args) >= 3 else 52
        args = (str(nx), str(ny), str(rad))
    elif verb == "highlight":
        if len(args) < 4:
            raise ActionParseError("highlight 需要 x y w h")
        c = tuple(_clamp_norm(a) for a in args[:4])
        nx, ny = c[0], c[1]
        args = tuple(str(v) for v in c)
    elif verb == "point":
        if not args:
            raise ActionParseError("point 需要 #N 或 x y")
        m = _ELEM_REF_RE.fullmatch(args[0])
        if m:
            elem_id = int(m.group(1))
        else:
            if len(args) < 2:
                raise ActionParseError("point 坐标形式需要 x y [label]")
            nx, ny = _clamp_norm(args[0]), _clamp_norm(args[1])
            args = (str(nx), str(ny)) + args[2:]
    elif verb in ("press", "focus"):
        if not args:
            raise ActionParseError(f"{verb} 需要元素编号 #N")
        m = _ELEM_REF_RE.fullmatch(args[0])
        if not m:
            raise ActionParseError(f"{verb} 参数必须是 #N 形式，实际 {args[0]!r}")
        elem_id = int(m.group(1))
    elif verb == "type":
        if not args:
            raise ActionParseError("type 需要文本参数")
        m = _ELEM_REF_RE.fullmatch(args[0])
        if m:
            elem_id = int(m.group(1))
            if len(args) < 2:
                raise ActionParseError("type #N 需要输入文本")
    elif verb == "key":
        if not args or args[0].upper() not in ALLOWED_KEYS:
            raise ActionParseError(f"非法按键: {args[0] if args else ''!r}")
        args = (args[0].upper(),)
    elif verb == "scroll":
        direction = (args[0].lower() if args else "down")
        if direction not in ("up", "down", "left", "right"):
            direction = "down"
        args = (direction,)
    elif verb == "open":
        if not args:
            raise ActionParseError("open 需要应用名或 URI")
    elif verb == "wait":
        ms = 300
        if args:
            try:
                ms = max(50, min(5000, int(float(args[0]))))
            except ValueError:
                ms = 300
        args = (str(ms),)
    elif verb == "say":
        if not args:
            raise ActionParseError("say 需要播报文本")

    return DiveAction(
        verb=verb,
        args=args,
        raw_line=cleaned,
        target_element=elem_id,
        norm_x=nx,
        norm_y=ny,
        display_zh=_build_display_zh(verb, args, elem_id),
    )


def redact_action_for_log(action: DiveAction, *, is_password_target: bool = False) -> str:
    """脱敏输出单条 DSL 日志（复刻 Freefall：敏感输入内容绝不落盘打印）。"""
    if action.verb == "type":
        if is_password_target:
            return f"type #{action.target_element} \"***\"" if action.target_element is not None else 'type "***"'
        raw_txt = action.args[1] if action.target_element is not None and len(action.args) >= 2 else (action.args[0] if action.args else "")
        if any(k in raw_txt.lower() for k in SENSITIVE_LOG_WORDS) or (raw_txt.isdigit() and 4 <= len(raw_txt) <= 8):
            return f"type #{action.target_element} \"***\"" if action.target_element is not None else 'type "***"'
    return action.raw_line


class StreamingActionParser:
    """流式逐行 DSL 解析器：模型吐出一行立即产出可执行动作，无需等待整段回复。"""

    def __init__(self) -> None:
        self._buf = ""
        self.rejected_lines: List[str] = []

    def reset(self) -> None:
        self._buf = ""
        self.rejected_lines.clear()

    def feed(self, chunk: str) -> List[DiveAction]:
        self._buf += str(chunk or "")
        actions: List[DiveAction] = []
        while "\n" in self._buf:
            line, self._buf = self._buf.split("\n", 1)
            self._consume_line(line, actions)
        return actions

    def flush(self) -> List[DiveAction]:
        actions: List[DiveAction] = []
        if self._buf.strip():
            self._consume_line(self._buf, actions)
        self._buf = ""
        return actions

    def _consume_line(self, line: str, out: List[DiveAction]) -> None:
        try:
            act = parse_action_line(line)
            if act is not None:
                out.append(act)
        except ActionParseError:
            self.rejected_lines.append(line.strip()[:64])
