"""PineLink 语音+视觉跨端意图规划器（<5ms 离线规则路由 + MiniCPM-V 云端规划 + 白名单过滤）。"""

from __future__ import annotations

import json
import re
from dataclasses import dataclass, field
from typing import Any, Dict, List, Optional, Tuple

ALLOWED_PHONE_ACTIONS = frozenset(
    {
        "taobao_search",
        "navigate",
        "insert_contact",
        "send_sms",
        "dial_phone",
        "open_payment",
        "open_url",
        "media_toggle",
        "media_next",
        "media_prev",
        "volume_up",
        "volume_down",
        "camera_shutter",
        "swipe_up",
        "swipe_down",
        "go_home",
        "go_back",
        "backup_photos",
        "push_photo",
        "open_skydrive",
        "snap_to_skydrive",
        "tap_text",
        "input_text",
    }
)

DEMO_SCENARIOS = ("taobao", "contact", "pickup", "navigate")

_PHONE_RE = re.compile(r"1[3-9]\d{9}")
_PICKUP_CODE_RE = re.compile(r"\b\d{1,2}-\d{1,2}-\d{3,6}\b")
_JSON_BLOCK_RE = re.compile(r"```(?:json)?\s*(\{.*?\})\s*```", re.DOTALL)


@dataclass(frozen=True)
class PhoneActionStep:
    """经过白名单约束的单个安卓跨端执行步骤。"""

    action: str
    label: str
    params: Dict[str, Any] = field(default_factory=dict)
    preferred_engine: str = "adb"  # "adb" | "hid"
    risk_level: str = "low"        # "low" | "high"
    requires_confirm: bool = False


@dataclass(frozen=True)
class PhoneActionPlan:
    """跨端执行计划（供 HUD 审单、安全门控与双引擎执行共享）。"""

    intent_name: str
    title: str
    detected_object: str
    summary: str
    steps: Tuple[PhoneActionStep, ...]
    source: str = "offline"  # "offline" | "vision" | "demo"
    is_demo: bool = False
    rejected_actions: Tuple[str, ...] = field(default_factory=tuple)


def build_demo_plan(scenario: str = "pickup") -> PhoneActionPlan:
    """构造 4 套零道具开箱即用的跨端演示剧本。"""
    key = str(scenario or "pickup").strip().lower()
    if key == "taobao":
        return PhoneActionPlan(
            intent_name="taobao_same_item",
            title="实物比价 · 淘宝搜同款",
            detected_object="无线降噪耳机",
            summary="已锁定桌面耳机，直达淘宝检索同款",
            steps=(
                PhoneActionStep(
                    action="taobao_search",
                    label="搜「无线降噪耳机同款」",
                    params={"query": "无线降噪耳机"},
                    preferred_engine="adb",
                ),
                PhoneActionStep(
                    action="swipe_up",
                    label="上滑浏览前排商品",
                    params={},
                    preferred_engine="hid",
                ),
            ),
            source="demo",
            is_demo=True,
        )
    if key == "contact":
        return PhoneActionPlan(
            intent_name="save_business_card",
            title="名片录入 · 新增联系人",
            detected_object="纸质商务名片",
            summary="提取姓名与手机号，写通讯录前需确认",
            steps=(
                PhoneActionStep(
                    action="insert_contact",
                    label="存「林致远 13800138000」",
                    params={"name": "林致远", "phone": "13800138000", "company": "PineSpark Lab"},
                    preferred_engine="adb",
                    risk_level="high",
                    requires_confirm=True,
                ),
            ),
            source="demo",
            is_demo=True,
        )
    if key == "navigate":
        return PhoneActionPlan(
            intent_name="route_navigate",
            title="路牌识别 · 一键导航",
            detected_object="地址标识牌",
            summary="调用手机地图规划前往目标园区路线",
            steps=(
                PhoneActionStep(
                    action="navigate",
                    label="导航至「中关村软件园」",
                    params={"destination": "中关村软件园"},
                    preferred_engine="adb",
                ),
            ),
            source="demo",
            is_demo=True,
        )
    # 默认 pickup：最直观展示高危二次确认 + 中文短信转发 + 50GB 相册备份
    return PhoneActionPlan(
        intent_name="forward_pickup_code",
        title="取件码转发 · 安全审单",
        detected_object="快递取件码",
        summary="提取 4-2-8819，转发短信前强制确认",
        steps=(
            PhoneActionStep(
                action="send_sms",
                label="发取件码 4-2-8819 给家人",
                params={"recipient": "13900139000", "body": "菜鸟驿站取件码 4-2-8819，麻烦顺路帮拿一下"},
                preferred_engine="adb",
                risk_level="high",
                requires_confirm=True,
            ),
            PhoneActionStep(
                action="backup_photos",
                label="留档回执到松果50GB",
                params={"limit": 1},
                preferred_engine="adb",
            ),
        ),
        source="demo",
        is_demo=True,
    )


def plan_offline(utterance: str) -> PhoneActionPlan:
    """<5ms 离线确定性规则路由：零网络依赖响应常见手机快捷动作。"""
    text = str(utterance or "").strip()
    low = text.lower()

    # 1. 付款码（强高危）
    if any(k in text for k in ("付款码", "支付宝付款", "微信付款", "买单", "收款码")):
        prov = "wechat" if "微信" in text else "alipay"
        return PhoneActionPlan(
            intent_name="open_payment",
            title="支付安全 · 拉起付款码",
            detected_object="语音支付指令",
            summary="涉及资金操作，必须二次确认",
            steps=(
                PhoneActionStep(
                    action="open_payment",
                    label=f"打开{'微信' if prov == 'wechat' else '支付宝'}付款码",
                    params={"provider": prov},
                    preferred_engine="adb",
                    risk_level="high",
                    requires_confirm=True,
                ),
            ),
        )

    # 2. 取件码 / 发短信（强高危）
    if any(k in text for k in ("取件码", "发短信", "转发短信", "驿站")):
        code_m = _PICKUP_CODE_RE.search(text)
        phone_m = _PHONE_RE.search(text)
        code = code_m.group(0) if code_m else "4-2-8819"
        phone = phone_m.group(0) if phone_m else "13900139000"
        return PhoneActionPlan(
            intent_name="forward_pickup_code",
            title="取件码转发 · 离线路由",
            detected_object="语音/取件码",
            summary=f"提取取件码 {code}，发送前需确认",
            steps=(
                PhoneActionStep(
                    action="send_sms",
                    label=f"转发 {code} → {phone[-4:]}尾号",
                    params={"recipient": phone, "body": f"快递取件码：{code}"},
                    preferred_engine="adb",
                    risk_level="high",
                    requires_confirm=True,
                ),
            ),
        )

    # 3. 存名片 / 新建联系人（强高危）
    if any(k in text for k in ("存名片", "联系人", "保存号码", "存通讯录")):
        phone_m = _PHONE_RE.search(text)
        phone = phone_m.group(0) if phone_m else "13800138000"
        name_m = re.search(r"(?:叫|姓名|联系人)[：:\s]*([\u4e00-\u9fa5A-Za-z]{2,8})", text)
        name = name_m.group(1) if name_m else "新联系人"
        return PhoneActionPlan(
            intent_name="insert_contact",
            title="联系人录入 · 离线路由",
            detected_object="语音联系人",
            summary=f"写入通讯录 {name}，请核对号码",
            steps=(
                PhoneActionStep(
                    action="insert_contact",
                    label=f"保存「{name} {phone}」",
                    params={"name": name, "phone": phone},
                    preferred_engine="adb",
                    risk_level="high",
                    requires_confirm=True,
                ),
            ),
        )

    # 4. 拨号
    if any(k in text for k in ("打电话", "拨号", "拨打", "致电")):
        phone_m = _PHONE_RE.search(text)
        phone = phone_m.group(0) if phone_m else "10086"
        return PhoneActionPlan(
            intent_name="dial_phone",
            title="通话安全 · 调起拨号",
            detected_object="语音拨号",
            summary=f"准备拨号至 {phone}，需确认",
            steps=(
                PhoneActionStep(
                    action="dial_phone",
                    label=f"拨号 {phone}",
                    params={"phone": phone},
                    preferred_engine="adb",
                    risk_level="high",
                    requires_confirm=True,
                ),
            ),
        )

    # 5. 淘宝搜同款
    if any(k in text for k in ("淘宝", "搜同款", "同款", "多少钱", "买这个")):
        query = re.sub(r"^(帮我|去|在)?(淘宝|京东)?(搜一下|搜索|搜同款|搜|查)", "", text).strip(" ，。！？")
        if not query or query == "同款":
            query = "桌面蓝牙音箱"
        return PhoneActionPlan(
            intent_name="taobao_search",
            title="实物比价 · 淘宝搜同款",
            detected_object=query[:12],
            summary=f"直达淘宝搜索「{query}」",
            steps=(
                PhoneActionStep(
                    action="taobao_search",
                    label=f"淘宝搜「{query[:14]}」",
                    params={"query": query[:40]},
                    preferred_engine="adb",
                ),
            ),
        )

    # 6. 导航
    if any(k in text for k in ("导航", "怎么走", "去机场", "去火车站", "路线")):
        dest = re.sub(r"^(帮我)?(导航到|导航去|去|查路线)", "", text).strip(" ，。！？")
        if not dest:
            dest = "北京西站"
        return PhoneActionPlan(
            intent_name="navigate",
            title="地图导航 · 离线路由",
            detected_object="目的地指令",
            summary=f"唤起手机地图导航至「{dest}」",
            steps=(
                PhoneActionStep(
                    action="navigate",
                    label=f"导航至「{dest[:14]}」",
                    params={"destination": dest[:40]},
                    preferred_engine="adb",
                ),
            ),
        )

    # 7. 相册同步 & 随身 SkyDrive 云盘
    if any(k in text for k in ("拍入云盘", "拍一张存云盘", "拍照存云盘")):
        return PhoneActionPlan(
            intent_name="snap_to_skydrive",
            title="SkyDrive · 实拍入库",
            detected_object="云盘快门",
            summary="松果实拍并存入 50GB 随身云盘",
            steps=(PhoneActionStep("snap_to_skydrive", "拍一张存松果云盘", {}, preferred_engine="adb"),),
        )
    if any(k in text for k in ("云盘", "skydrive", "二维码", "传文件")) or "skydrive" in low:
        return PhoneActionPlan(
            intent_name="open_skydrive",
            title="50GB 随身 AI SkyDrive",
            detected_object="二维码直连",
            summary="展示屏幕二维码，手机扫码免装互传",
            steps=(PhoneActionStep("open_skydrive", "打开 SkyDrive 二维码", {}, preferred_engine="adb"),),
        )
    if any(k in text for k in ("相册", "备份照片", "传照片", "同步照片", "传相册")):
        return PhoneActionPlan(
            intent_name="backup_photos",
            title="50GB 相册 · 无线备份",
            detected_object="相册互传",
            summary="备份手机最近 5 张照片至松果本地",
            steps=(
                PhoneActionStep(
                    action="backup_photos",
                    label="拉取最近 5 张照片",
                    params={"limit": 5},
                    preferred_engine="adb",
                ),
            ),
        )

    # 8. 免驱 HID 高频操控指令（零 ADB 也能丝滑执行）
    if any(k in text for k in ("下一首", "切歌", "跳过")) or "next" in low:
        return PhoneActionPlan(
            intent_name="media_next",
            title="媒体控制 · 下一首",
            detected_object="语音媒体键",
            summary="双引擎直发下一首控制指令",
            steps=(PhoneActionStep("media_next", "切换下一首", {}, preferred_engine="hid"),),
        )
    if any(k in text for k in ("上一首",)) or "prev" in low:
        return PhoneActionPlan(
            intent_name="media_prev",
            title="媒体控制 · 上一首",
            detected_object="语音媒体键",
            summary="双引擎直发上一首控制指令",
            steps=(PhoneActionStep("media_prev", "切换上一首", {}, preferred_engine="hid"),),
        )
    if any(k in text for k in ("暂停", "播放")) or "play" in low or "pause" in low:
        return PhoneActionPlan(
            intent_name="media_toggle",
            title="媒体控制 · 播放/暂停",
            detected_object="语音媒体键",
            summary="切换手机当前媒体播放状态",
            steps=(PhoneActionStep("media_toggle", "播放 / 暂停", {}, preferred_engine="hid"),),
        )
    if any(k in text for k in ("音量加", "大声", "调大音量")):
        return PhoneActionPlan(
            intent_name="volume_up",
            title="系统控制 · 音量加",
            detected_object="语音音量",
            summary="提高手机媒体音量",
            steps=(PhoneActionStep("volume_up", "音量 +1", {}, preferred_engine="hid"),),
        )
    if any(k in text for k in ("音量减", "小声", "调小音量")):
        return PhoneActionPlan(
            intent_name="volume_down",
            title="系统控制 · 音量减",
            detected_object="语音音量",
            summary="降低手机媒体音量",
            steps=(PhoneActionStep("volume_down", "音量 -1", {}, preferred_engine="hid"),),
        )
    if any(k in text for k in ("拍照", "快门", "合影", "茄子")) or "shutter" in low:
        return PhoneActionPlan(
            intent_name="camera_shutter",
            title="遥控快门 · 触发拍摄",
            detected_object="语音快门",
            summary="免触碰触发手机相机快门",
            steps=(PhoneActionStep("camera_shutter", "触发手机快门", {}, preferred_engine="hid"),),
        )
    if any(k in text for k in ("上滑", "下一条", "刷视频")):
        return PhoneActionPlan(
            intent_name="swipe_up",
            title="手势翻页 · 向上滑",
            detected_object="翻页指令",
            summary="滑动切换下一条内容",
            steps=(PhoneActionStep("swipe_up", "屏幕向上滑", {}, preferred_engine="hid"),),
        )
    if any(k in text for k in ("下滑", "上一条")):
        return PhoneActionPlan(
            intent_name="swipe_down",
            title="手势翻页 · 向下滑",
            detected_object="翻页指令",
            summary="滑动返回上一条内容",
            steps=(PhoneActionStep("swipe_down", "屏幕向下滑", {}, preferred_engine="hid"),),
        )
    if any(k in text for k in ("回桌面", "主页", "首页")) or "home" in low:
        return PhoneActionPlan(
            intent_name="go_home",
            title="快捷导航 · 返回桌面",
            detected_object="系统导航",
            summary="一键回到安卓手机桌面",
            steps=(PhoneActionStep("go_home", "返回手机桌面", {}, preferred_engine="hid"),),
        )
    if any(k in text for k in ("返回", "后退")) or "back" in low:
        return PhoneActionPlan(
            intent_name="go_back",
            title="快捷导航 · 返回上一页",
            detected_object="系统导航",
            summary="执行安卓返回键动作",
            steps=(PhoneActionStep("go_back", "执行返回键", {}, preferred_engine="hid"),),
        )

    return PhoneActionPlan(
        intent_name="quick_macro",
        title="快捷宏 · 拍摄留档",
        detected_object="默认指令",
        summary="未命中特定规则，默认执行免驱快门",
        steps=(
            PhoneActionStep("camera_shutter", "触发手机快门", {}, preferred_engine="hid"),
            PhoneActionStep("go_home", "完成后可回桌面", {}, preferred_engine="hid"),
        ),
    )


def _extract_json_object(raw_text: str) -> Optional[Dict[str, Any]]:
    text = str(raw_text or "").strip()
    if not text:
        return None
    m = _JSON_BLOCK_RE.search(text)
    if m:
        text = m.group(1).strip()
    else:
        start = text.find("{")
        end = text.rfind("}")
        if start >= 0 and end > start:
            text = text[start : end + 1]
    try:
        parsed = json.loads(text)
        return parsed if isinstance(parsed, dict) else None
    except ValueError:
        return None


def filter_plan_dict(data: Dict[str, Any]) -> PhoneActionPlan:
    """严格将大模型 JSON 输出过滤至白名单动作，丢弃任何越权动作。"""
    title = str(data.get("title") or "跨端视觉指令")[:28]
    detected = str(data.get("detected_object") or "现实目标")[:16]
    summary = str(data.get("summary") or "已完成视觉识别与动作规划")[:40]
    intent_name = str(data.get("intent_name") or "vision_action")[:32]
    raw_steps = data.get("steps")
    if not isinstance(raw_steps, list):
        raw_steps = []

    kept: List[PhoneActionStep] = []
    rejected: List[str] = []
    for item in raw_steps[:5]:
        if not isinstance(item, dict):
            continue
        act = str(item.get("action") or "").strip().lower()
        if act not in ALLOWED_PHONE_ACTIONS:
            if act:
                rejected.append(act)
            continue
        pref = str(item.get("preferred_engine") or "adb").strip().lower()
        if pref not in ("adb", "hid"):
            pref = "adb"
        params = item.get("params") if isinstance(item.get("params"), dict) else {}
        label = str(item.get("label") or act)[:28]
        kept.append(PhoneActionStep(action=act, label=label, params=dict(params), preferred_engine=pref))

    if not kept:
        kept.append(PhoneActionStep("camera_shutter", "默认触发手机快门", {}, preferred_engine="hid"))

    return PhoneActionPlan(
        intent_name=intent_name,
        title=title,
        detected_object=detected,
        summary=summary,
        steps=tuple(kept),
        source="vision",
        is_demo=False,
        rejected_actions=tuple(rejected),
    )


_VISION_SYSTEM_PROMPT = (
    "你是 PineLink 安卓跨端动作规划器。请根据照片与用户意图，严格输出 JSON 对象，不要附加多余解释。\n"
    "格式: {\"intent_name\":\"...\",\"title\":\"...\",\"detected_object\":\"...\",\"summary\":\"...\","
    "\"steps\":[{\"action\":\"白名单动作\",\"label\":\"中文短描述\",\"params\":{},\"preferred_engine\":\"adb|hid\"}]}\n"
    "允许的 action 白名单仅限: "
    + ", ".join(sorted(ALLOWED_PHONE_ACTIONS))
)


class VoiceVisionPlanner:
    """结合离线规则与云端 `MiniCPM-V-4.7` 的跨端动作规划器。"""

    def __init__(self, map_client: Any = None) -> None:
        self.map_client = map_client

    def plan_from_vision(
        self,
        jpeg_bytes: Optional[bytes],
        *,
        utterance: str = "",
        scenario_fallback: str = "pickup",
    ) -> PhoneActionPlan:
        """优先尝试离线规则命中（若用户给出明确语音词且无图像），有图+有 Key 时走云端 VLM。"""
        if utterance.strip() and (jpeg_bytes is None or self.map_client is None):
            return plan_offline(utterance)

        if self.map_client is not None and jpeg_bytes:
            user_prompt = (
                f"用户语音意图：{utterance.strip()}"
                if utterance.strip()
                else "请识别画面中的关键物体（商品、名片、取件码或路牌），并规划最实用的 1-2 步安卓手机动作。"
            )
            try:
                raw_reply = self.map_client.chat_vision(
                    jpeg_bytes,
                    user_prompt,
                    system_prompt=_VISION_SYSTEM_PROMPT,
                    enable_thinking=False,
                    max_tokens=512,
                )
                parsed = _extract_json_object(raw_reply)
                if parsed is not None:
                    return filter_plan_dict(parsed)
            except Exception:
                pass

        if utterance.strip():
            return plan_offline(utterance)
        return build_demo_plan(scenario_fallback)
