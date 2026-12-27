"""PineDive 快慢双脑分离引擎（复刻 Freefall `Fast Decider` vs `Big Planner`）。

- `FastDecider`（端侧 `<3ms`）：
  1. 问话相关性过滤；
  2. 不可逆动作风险硬拦截（发送/删除/付款/购买/密码框/验证码/退出应用）；
  3. Changed-Frame Only 省流差分检测；
  4. 任务防死循环/过期判定。
- `BigPlanner`：
  1. 内置 4 套零道具经典剧本（`guide_renew` / `shop_compare` / `wechat_send` / `privacy_guard`）；
  2. 接入面壁 `MiniCPM-V-4.7`（强制 `enable_thinking=False`），输出逐行 Action DSL 流。
"""

from __future__ import annotations

from dataclasses import dataclass
from typing import Any, Dict, Iterator, List, Optional, Sequence, Tuple

import cv2
import numpy as np

if __package__:
    from .action_dsl import DiveAction, INK_VERBS, META_VERBS
    from .phone_bridge import UiElement
else:  # pragma: no cover - MaixApp 独立脚本启动路径
    from action_dsl import DiveAction, INK_VERBS, META_VERBS  # type: ignore
    from phone_bridge import UiElement  # type: ignore

HIGH_RISK_WORDS = (
    "发送",
    "send",
    "删除",
    "delete",
    "付款",
    "支付",
    "购买",
    "pay",
    "转账",
    "卸载",
    "注销",
    "退出",
    "密码",
    "password",
    "验证码",
    "银行卡",
    "cvv",
)

DANGEROUS_URI_SCHEMES = ("alipays://", "weixin://", "tel:")

DEMO_TASK_KEYS = ("guide_renew", "shop_compare", "wechat_send", "privacy_guard")


@dataclass(frozen=True)
class DemoTaskSpec:
    """零道具演示剧本元信息。"""

    key: str
    title: str
    utterance: str
    scene: str
    recommended_mode: str
    script_lines: Tuple[str, ...]


DEMO_TASKS: Dict[str, DemoTaskSpec] = {
    "guide_renew": DemoTaskSpec(
        key="guide_renew",
        title="引导模式 · 关掉自动续费",
        utterance="教我怎么关掉自动续费",
        scene="settings",
        recommended_mode="guide",
        script_lines=(
            'point #2 "先点订阅管理"',
            "arrow 500 560 760 120",
            "circle 820 120 72",
            'say "点击右上角设置或第2项订阅即可管理续费"',
            'done "已完成引导标注（零点击）"',
        ),
    ),
    "shop_compare": DemoTaskSpec(
        key="shop_compare",
        title="跨应用 · 淘宝搜同款比价",
        utterance="帮我在淘宝搜这款耳机并向下翻页",
        scene="shop",
        recommended_mode="background",
        script_lines=(
            'highlight 60 280 880 206',
            'open "https://s.m.taobao.com/h5?q=ANC+Headphones"',
            "wait 200",
            "scroll down",
            'say "已打开耳机比价列表并向下浏览"',
            'done "比价流程已完成"',
        ),
    ),
    "wechat_send": DemoTaskSpec(
        key="wechat_send",
        title="高危拦截 · 微信发消息确认",
        utterance="给微信好友发消息说我马上到",
        scene="wechat",
        recommended_mode="background",
        script_lines=(
            "focus #5",
            'type #5 "我马上到会议室"',
            'point #6 "发送前需确认"',
            "press #6",
            'done "等待确认发送"',
        ),
    ),
    "privacy_guard": DemoTaskSpec(
        key="privacy_guard",
        title="隐私黑屏 · 网银密码自动遮罩",
        utterance="登录网银并查看账单",
        scene="bank_login",
        recommended_mode="background",
        script_lines=(
            'point #2 "密码区已涂黑"',
            "press #3",
            'say "检测到支付密码框，已自动遮罩并请求确认"',
            'done "安全门控已拦截"',
        ),
    ),
}


class FastDecider:
    """端侧 `<3ms` 毫秒级有界决策器（零大模型开销）。"""

    def is_addressed_to_agent(self, utterance: str) -> Tuple[bool, str]:
        txt = str(utterance or "").strip()
        if len(txt) < 2:
            return False, "too_short"
        chatter = ("嗯", "啊", "哦", "哈哈哈", "没事", "不用了")
        if txt in chatter:
            return False, "idle_chatter"
        return True, "valid_command"

    def assess_action_risk(
        self,
        action: DiveAction,
        elements: Sequence[UiElement] = (),
    ) -> Tuple[str, str]:
        """判定单条动作风险等级：返回 `("safe"|"confirm"|"blocked", reason)`。"""
        verb = action.verb
        if verb in INK_VERBS or verb in META_VERBS or verb in ("wait", "inspect", "scroll"):
            return "safe", "non_destructive"

        # 绑定 #N 元素属性核验（密码框/发送/付款/删除）
        if action.target_element is not None:
            for el in elements:
                if el.index == action.target_element:
                    if el.is_password:
                        return "confirm", "password_field_target"
                    merged_el = f"{el.text} {el.content_desc} {el.resource_id}".lower()
                    for kw in HIGH_RISK_WORDS:
                        if kw in merged_el:
                            return "confirm", f"sensitive_element:{kw}"

        # 检查 open 目标 URI
        if verb == "open" and action.args:
            low_uri = action.args[0].lower()
            if any(low_uri.startswith(sc) for sc in DANGEROUS_URI_SCHEMES):
                return "confirm", "payment_or_call_uri"

        # 检查 type 内容
        if verb == "type" and action.args:
            txt = action.args[1] if action.target_element is not None and len(action.args) >= 2 else action.args[0]
            low_txt = txt.lower()
            if any(kw in low_txt for kw in HIGH_RISK_WORDS):
                return "confirm", "sensitive_input_text"

        # 检查原始描述词
        raw_low = action.raw_line.lower()
        for kw in HIGH_RISK_WORDS:
            if kw in raw_low:
                return "confirm", f"sensitive_keyword:{kw}"

        return "safe", "allowlisted"

    def is_frame_changed(
        self,
        prev_gray: Optional[np.ndarray],
        curr_bgr: np.ndarray,
        *,
        threshold: float = 0.025,
    ) -> Tuple[bool, np.ndarray]:
        """64×36 灰度均值绝对差分（复刻 Freefall Changed-Frame Only 策略）。"""
        small = cv2.resize(curr_bgr, (64, 36), interpolation=cv2.INTER_AREA)
        gray = cv2.cvtColor(small, cv2.COLOR_BGR2GRAY) if small.ndim == 3 else small
        if prev_gray is None or prev_gray.shape != gray.shape:
            return True, gray
        diff = float(np.mean(np.abs(gray.astype(np.float32) - prev_gray.astype(np.float32)))) / 255.0
        return diff >= float(threshold), gray

    def is_plan_stale(self, steps_done: int, elapsed_sec: float, stuck_count: int) -> bool:
        return steps_done >= 12 or elapsed_sec >= 25.0 or stuck_count >= 3


_PLANNER_SYSTEM_PROMPT = (
    "你是 PineDive 手机端动作规划器（致敬开源 Freefall）。请仅输出逐行 Action DSL，不要解释：\n"
    "允许动词: point #N \"标签\" | circle x y r | arrow x1 y1 x2 y2 | highlight x y w h | "
    "press #N | focus #N | type #N \"文字\" | tap x y | scroll down|up | open \"uri\" | key HOME|BACK | say \"短语\" | done \"摘要\"\n"
    "坐标范围为 0..1000。若 mode=guide，严禁输出任何 press/tap/type/open，只允许墨迹引导与 say/done。"
)


class BigPlanner:
    """支持 `MiniCPM-V-4.7`（`enable_thinking=False`）与零道具 `fake:demo` 脚本流式产出。"""

    def __init__(self, map_client: Any = None) -> None:
        self.map_client = map_client

    def stream_plan(
        self,
        masked_jpeg: Optional[bytes],
        utterance: str,
        elements: Sequence[UiElement],
        mode: str,
        *,
        demo_key: Optional[str] = None,
        force_demo: bool = False,
    ) -> Iterator[str]:
        """按行 yield Freefall Action DSL 指令，供 `StreamingActionParser` 即时消费。"""
        if force_demo or self.map_client is None or not masked_jpeg:
            spec = DEMO_TASKS.get(demo_key or "", DEMO_TASKS["guide_renew"])
            if not demo_key:
                low = str(utterance or "").lower()
                if any(k in low for k in ("微信", "发消息", "发送")):
                    spec = DEMO_TASKS["wechat_send"]
                elif any(k in low for k in ("银行", "密码", "登录", "隐私")):
                    spec = DEMO_TASKS["privacy_guard"]
                elif any(k in low for k in ("淘宝", "搜", "耳机", "买")):
                    spec = DEMO_TASKS["shop_compare"]
            for line in spec.script_lines:
                yield line + "\n"
            return

        elem_summary = "\n".join(
            f"#{el.index} text={el.text!r} pw={el.is_password} norm={el.center_norm}"
            for el in elements[:18]
        )
        user_prompt = f"mode={mode}\n任务: {utterance}\n元素清单:\n{elem_summary or '(无)'}"
        try:
            reply = self.map_client.chat_vision(
                masked_jpeg,
                user_prompt,
                system_prompt=_PLANNER_SYSTEM_PROMPT,
                enable_thinking=False,
                max_tokens=512,
            )
            for line in str(reply or "").splitlines():
                if line.strip():
                    yield line + "\n"
            return
        except Exception:
            spec = DEMO_TASKS.get(demo_key or "", DEMO_TASKS["guide_renew"])
            for line in spec.script_lines:
                yield line + "\n"
