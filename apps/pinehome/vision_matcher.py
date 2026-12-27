"""PineHome 镜头中央指物匹配器（云端 MiniCPM-V-4.7 + 离线启发式兜底）。

安全原则：
- 严格白名单校验 `matched_did` 必须存在于当前设备列表 `devices` 中，防 VLM 幻觉伪造设备 ID；
- 本模块只负责“指认目标”，绝不绕过 `MijiaSafetyGuard` 直接执行控制。
"""

from __future__ import annotations

import json
import re
from dataclasses import dataclass
from typing import Any, Dict, List, Optional, Sequence

import numpy as np

try:
    import cv2  # type: ignore

    HAS_CV2 = True
except Exception:  # pragma: no cover
    cv2 = None  # type: ignore
    HAS_CV2 = False

try:
    from pinecore.config import MAP_MODELS
    from pinecore.mijia_bridge import MijiaDevice
except ImportError:  # pragma: no cover
    import sys
    from pathlib import Path

    _root = Path(__file__).resolve().parent.parent.parent
    if str(_root) not in sys.path:
        sys.path.insert(0, str(_root))
    from pinecore.config import MAP_MODELS  # noqa: E402
    from pinecore.mijia_bridge import MijiaDevice  # noqa: E402


@dataclass(frozen=True)
class DeviceMatchResult:
    matched_did: str
    device_name: str
    room_name: str
    category: str
    confidence: float
    reason: str
    suggested_action: str = "toggle"
    source: str = "offline"    # "vlm" | "offline"
    risk_level: str = "safe"


def _extract_json(raw_text: str) -> Optional[Dict[str, Any]]:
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
        parsed = json.loads(text)
        return parsed if isinstance(parsed, dict) else None
    except ValueError:
        return None


def _encode_jpeg(frame_bgr: np.ndarray, quality: int = 80) -> Optional[bytes]:
    if not HAS_CV2 or frame_bgr is None or frame_bgr.size == 0:
        return None
    ok, buf = cv2.imencode(".jpg", frame_bgr, [int(cv2.IMWRITE_JPEG_QUALITY), int(quality)])
    return bytes(buf.tobytes()) if ok else None


def parse_match_response(raw_text: str, devices: Sequence[MijiaDevice]) -> Optional[DeviceMatchResult]:
    """解析 VLM 返回结果并严格校验 `matched_did` 属于当前真实设备白名单。"""
    parsed = _extract_json(raw_text)
    if not parsed:
        return None
    cand_did = str(parsed.get("matched_did") or "").strip()
    if not cand_did:
        return None
    dev = next((d for d in devices if d.did == cand_did), None)
    if dev is None:
        return None
    try:
        conf = max(0.0, min(1.0, float(parsed.get("confidence", 0.75))))
    except (TypeError, ValueError):
        conf = 0.75
    raw_act = str(parsed.get("suggested_action") or "toggle").strip().lower()
    if raw_act not in ("toggle", "power_on", "power_off", "curtain_open", "curtain_close"):
        raw_act = "toggle"
    reason = str(parsed.get("reason") or f"镜头对准{dev.name}").strip()[:48]
    return DeviceMatchResult(
        matched_did=dev.did,
        device_name=dev.name,
        room_name=dev.room_name,
        category=dev.category,
        confidence=conf,
        reason=reason,
        suggested_action=raw_act,
        source="vlm",
        risk_level=dev.risk_level,
    )


class VisionDeviceMatcher:
    """结合 `MiniCPM-V-4.7` 云端识物与离线亮度/启发式兜底的指物识别器。"""

    def __init__(self, map_client: Any = None) -> None:
        self.map_client = map_client
        self._cycle_idx = 0

    def _build_prompt(self, devices: Sequence[MijiaDevice]) -> str:
        listing = [
            {"did": d.did, "name": d.name, "room": d.room_name, "category": d.category}
            for d in devices[:30]
        ]
        return (
            "你是 PineHome 米家空间视觉遥控器。请判断画面中央区域最接近以下哪个家居设备，"
            "严格返回 JSON（不要解释文字）："
            '{"matched_did":"必须来自列表","confidence":0.9,"reason":"不超过16字","suggested_action":"toggle"}。'
            f"可选设备列表：{json.dumps(listing, ensure_ascii=False)}"
        )

    def match_frame(
        self,
        frame_bgr: Optional[np.ndarray],
        devices: Sequence[MijiaDevice],
        *,
        hint_category: str = "",
        prefer_cloud: bool = True,
    ) -> Optional[DeviceMatchResult]:
        if not devices:
            return None

        if prefer_cloud and self.map_client is not None and frame_bgr is not None:
            jpeg = _encode_jpeg(frame_bgr, quality=78)
            if jpeg:
                try:
                    raw = self.map_client.chat_vision(
                        jpeg,
                        self._build_prompt(devices),
                        model=MAP_MODELS["vision_pro"],
                        max_tokens=180,
                        temperature=0.0,
                        enable_thinking=False,
                    )
                    res = parse_match_response(str(raw or ""), devices)
                    if res is not None:
                        return res
                except Exception:
                    pass

        # 离线 / 演示启发式兜底：优先按提示品类，再按中央 ROI 亮度判断灯具，或安全轮换
        pool = list(devices)
        if hint_category:
            matched = next((d for d in pool if d.category == hint_category), None)
            if matched is not None:
                return DeviceMatchResult(
                    matched_did=matched.did,
                    device_name=matched.name,
                    room_name=matched.room_name,
                    category=matched.category,
                    confidence=0.82,
                    reason=f"离线品类命中：{matched.name}",
                    suggested_action="toggle",
                    source="offline",
                    risk_level=matched.risk_level,
                )

        if frame_bgr is not None and frame_bgr.size > 0:
            h, w = frame_bgr.shape[:2]
            roi = frame_bgr[h // 4 : (h * 3) // 4, w // 4 : (w * 3) // 4]
            mean_luma = float(np.mean(roi)) if roi.size > 0 else 90.0
            if mean_luma >= 185.0:
                light_dev = next((d for d in pool if d.category == "light"), None)
                if light_dev is not None:
                    return DeviceMatchResult(
                        matched_did=light_dev.did,
                        device_name=light_dev.name,
                        room_name=light_dev.room_name,
                        category=light_dev.category,
                        confidence=0.76,
                        reason="中央高亮度光源匹配",
                        suggested_action="toggle",
                        source="offline",
                        risk_level=light_dev.risk_level,
                    )

        # 优先轮换安全设备，方便零道具现场依次演示
        safe_pool = [d for d in pool if d.risk_level == "safe"] or pool
        dev = safe_pool[self._cycle_idx % len(safe_pool)]
        self._cycle_idx += 1
        return DeviceMatchResult(
            matched_did=dev.did,
            device_name=dev.name,
            room_name=dev.room_name,
            category=dev.category,
            confidence=0.68,
            reason=f"离线指物示例：{dev.room_name}{dev.name}",
            suggested_action="toggle",
            source="offline",
            risk_level=dev.risk_level,
        )
