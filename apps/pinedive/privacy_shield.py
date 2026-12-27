"""PineDive 隐私涂黑盾（复刻 Freefall `Privacy Blackout` 核心安全防线）。

所有图像在送往云端视觉大模型（`MiniCPM-V-4.7`）或输出到局域网伴侣页面前，
均经过本模块自动检测并涂黑：
1. 命中密码管理器包名（1Password、Bitwarden、KeePass 等）→ 整帧涂黑；
2. UI 元素标记为 `is_password=True` 或文案/ID 命中敏感词（密码/验证码/CVV/银行卡）→ 精确黑块遮罩；
3. 可选开启 `mask_keyboard_zone=True` → 遮黑底部 35% 软键盘区防输入偷窥。

零 Pillow 依赖，纯 `cv2 + numpy` 高速实现。
"""

from __future__ import annotations

from dataclasses import dataclass
from typing import Any, List, Sequence, Tuple

import cv2
import numpy as np

PASSWORD_MANAGER_PACKAGES = (
    "1password",
    "bitwarden",
    "keepass",
    "lastpass",
    "protonpass",
    "keychain",
    "enpass",
    "dashlane",
)

SENSITIVE_FIELD_HINTS = (
    "password",
    "passwd",
    "pin",
    "cvv",
    "otp",
    "验证码",
    "支付密码",
    "付款密码",
    "银行卡",
    "密保",
    "密码",
)


@dataclass(frozen=True)
class BlackoutRegion:
    """需要涂黑屏蔽的像素矩形区域。"""

    x1: int
    y1: int
    x2: int
    y2: int
    reason: str


@dataclass
class PrivacyAuditResult:
    """隐私涂黑处理结果。"""

    masked_image: np.ndarray
    regions: Tuple[BlackoutRegion, ...]
    redaction_count: int


def _is_sensitive_element(elem: Any) -> Tuple[bool, str]:
    if getattr(elem, "is_password", False):
        return True, "password_field"
    merged = " ".join(
        str(getattr(elem, attr, "") or "")
        for attr in ("resource_id", "text", "content_desc")
    ).lower()
    for kw in SENSITIVE_FIELD_HINTS:
        if kw in merged:
            return True, f"hint:{kw}"
    return False, ""


def detect_sensitive_regions(
    elements: Sequence[Any],
    frame_w: int,
    frame_h: int,
    *,
    current_package: str = "",
    mask_keyboard_zone: bool = False,
) -> List[BlackoutRegion]:
    """检测当前帧中所有必须涂黑的敏感隐私矩形。"""
    w = max(1, int(frame_w))
    h = max(1, int(frame_h))
    pkg_low = str(current_package or "").strip().lower()

    if any(p in pkg_low for p in PASSWORD_MANAGER_PACKAGES):
        return [BlackoutRegion(0, 0, w, h, f"password_manager:{pkg_low}")]

    regions: List[BlackoutRegion] = []
    for elem in elements or ():
        is_sens, reason = _is_sensitive_element(elem)
        if not is_sens:
            continue
        bounds = getattr(elem, "bounds", None)
        if not bounds or len(bounds) != 4:
            continue
        x1 = max(0, min(w - 1, int(bounds[0]) - 2))
        y1 = max(0, min(h - 1, int(bounds[1]) - 2))
        x2 = max(x1 + 1, min(w, int(bounds[2]) + 2))
        y2 = max(y1 + 1, min(h, int(bounds[3]) + 2))
        regions.append(BlackoutRegion(x1, y1, x2, y2, reason))

    if mask_keyboard_zone:
        kb_top = int(round(h * 0.65))
        regions.append(BlackoutRegion(0, kb_top, w, h, "soft_keyboard_zone"))

    return regions


def apply_privacy_blackout(
    bgr_img: np.ndarray,
    regions: Sequence[BlackoutRegion],
) -> PrivacyAuditResult:
    """对 BGR 图像拷贝执行不可逆实心涂黑，并标记暗红 `MASKED` 安全框。"""
    out = bgr_img.copy()
    applied: List[BlackoutRegion] = []
    h, w = out.shape[:2]
    for reg in regions:
        x1 = max(0, min(w - 1, int(reg.x1)))
        y1 = max(0, min(h - 1, int(reg.y1)))
        x2 = max(x1 + 1, min(w, int(reg.x2)))
        y2 = max(y1 + 1, min(h, int(reg.y2)))
        out[y1:y2, x1:x2] = 0
        cv2.rectangle(out, (x1, y1), (x2 - 1, y2 - 1), (48, 48, 220), 2, cv2.LINE_AA)
        # 在黑块内部印简洁 ASCII MASKED 警示标（cv2 内置字体绝无 Pillow 风险）
        if (x2 - x1) >= 64 and (y2 - y1) >= 22:
            cv2.putText(
                out,
                "MASKED",
                (x1 + 8, min(y2 - 6, y1 + max(16, (y2 - y1) // 2 + 5))),
                cv2.FONT_HERSHEY_SIMPLEX,
                0.48,
                (110, 110, 255),
                1,
                cv2.LINE_AA,
            )
        applied.append(BlackoutRegion(x1, y1, x2, y2, reg.reason))
    return PrivacyAuditResult(masked_image=out, regions=tuple(applied), redaction_count=len(applied))
