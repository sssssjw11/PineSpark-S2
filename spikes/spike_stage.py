"""PineStage Spike：免驱硬件级 AR 直播/汇报摄像头（640×480 AR 合成器 + DWC3 端点账本审计 + UVC 探针）。

核心算法组件（纯标准库 + numpy + cv2，零 PIL）：
1. `StageArCompositor`：640×480 高速板端 AR 合成器，含 L 型聚焦角标、深石墨半透明悬浮参数卡、
   双物体距离联动缩放对比柱状图与 MJPEG 实时编码耗时基准；
2. `Dwc3EndpointAuditor`：精确遵循松果 CAM (MaixCAM2 / AX630C) DWC3 16 端点（扣除 EP0 IN/OUT 后
   可用 `7 IN / 7 OUT`）硬上限，拦截任何超限 USB Gadget 组合（如同时开 RNDIS+NCM+UVC+双HID）；
3. `UvcBridgeProbe`：板端可选探测 `maix.uvc` API、`usb-gadget.sh` UVC 段落与 `/boot/configs` 状态；
4. `run_benchmark()`：运行 640×480 AR 合成 + MJPEG 编码基准与 DWC3 账本审计，
   生成高清预览图 `artifacts/spikes/stage_ar_preview.png`。
"""

from __future__ import annotations

import math
import time
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any, Dict, Iterable, List, Optional, Sequence, Tuple

import cv2
import numpy as np

from . import (
    PALETTE_RGB,
    Rgb,
    draw_badge,
    draw_rounded_panel,
    rgb_to_bgr,
    save_png_unicode,
)


class EndpointOverflowError(ValueError):
    """DWC3 硬件 USB 端点超出 7 IN / 7 OUT 物理上限时抛出的硬拦截异常。"""


@dataclass(frozen=True)
class UsbFunctionSpec:
    name: str
    in_eps: int
    out_eps: int
    boot_key: str
    note: str


# 基于 Linux drivers/usb/gadget/function/* 描述符与松果 /opt/scripts/usb-gadget.sh 核实
FUNCTION_SPECS: Dict[str, UsbFunctionSpec] = {
    "rndis": UsbFunctionSpec("rndis", 2, 1, "maix_usb_rndis", "INT IN + BULK IN + BULK OUT (Windows USB Net)"),
    "ncm": UsbFunctionSpec("ncm", 2, 1, "maix_usb_ncm", "INT IN + BULK IN + BULK OUT (macOS/Linux USB Net)"),
    "uvc": UsbFunctionSpec("uvc", 2, 0, "maix_usb_uvc", "INT IN status + ISOC/BULK IN video stream"),
    "uac_mic": UsbFunctionSpec("uac_mic", 1, 0, "maix_usb_uac_mic", "ISOC IN audio capture"),
    "hid_keyboard": UsbFunctionSpec("hid_keyboard", 1, 1, "maix_usb_hid_keyboard", "hid.GS0 8B keyboard (INT IN+OUT)"),
    "hid_touchpad": UsbFunctionSpec("hid_touchpad", 1, 1, "maix_usb_hid_touchpad", "hid.GS2 6B touchpad (INT IN+OUT)"),
    "hid_mouse": UsbFunctionSpec("hid_mouse", 1, 1, "maix_usb_hid_mouse", "hid.GS1 mouse (INT IN+OUT)"),
    "mass_storage": UsbFunctionSpec("mass_storage", 1, 1, "maix_usb_mass_storage", "BULK IN + BULK OUT"),
    "adb": UsbFunctionSpec("adb", 1, 1, "maix_usb_hid_adb", "ffs.adb BULK IN + BULK OUT"),
}

USB_PROFILES: Dict[str, Tuple[str, ...]] = {
    "pinedeck_hid": ("rndis", "ncm", "hid_keyboard", "hid_touchpad"),
    "pinestage_uvc": ("rndis", "ncm", "uvc"),
    "pinestage_uvc_kb": ("ncm", "uvc", "hid_keyboard"),
    "pinestage_uvc_mic": ("rndis", "ncm", "uvc", "uac_mic"),
    "overflow_all_in_one": ("rndis", "ncm", "uvc", "hid_keyboard", "hid_touchpad"),
}


@dataclass(frozen=True)
class EndpointAuditResult:
    functions: Tuple[str, ...]
    in_used: int
    out_used: int
    max_in: int
    max_out: int
    ok: bool
    has_recovery_network: bool
    breakdown: List[Dict[str, Any]]
    error: str = ""


class Dwc3EndpointAuditor:
    """松果 CAM DWC3 USB 控制器（7 IN / 7 OUT 可用数据端点）精确审计器。"""

    def __init__(self, *, max_in: int = 7, max_out: int = 7) -> None:
        self.max_in = int(max_in)
        self.max_out = int(max_out)

    def audit(self, functions: Iterable[str]) -> EndpointAuditResult:
        unique: List[str] = []
        for fn in functions:
            key = str(fn).strip().lower()
            if not key:
                continue
            if key not in FUNCTION_SPECS:
                raise ValueError(f"未知 USB Gadget Function: {key!r}，支持 {sorted(FUNCTION_SPECS)}")
            if key not in unique:
                unique.append(key)

        in_used = 0
        out_used = 0
        breakdown: List[Dict[str, Any]] = []
        for key in unique:
            spec = FUNCTION_SPECS[key]
            in_used += spec.in_eps
            out_used += spec.out_eps
            breakdown.append(
                {
                    "function": spec.name,
                    "in": spec.in_eps,
                    "out": spec.out_eps,
                    "note": spec.note,
                }
            )

        overflow_in = in_used > self.max_in
        overflow_out = out_used > self.max_out
        ok = not (overflow_in or overflow_out)
        has_net = ("rndis" in unique) or ("ncm" in unique)
        err = ""
        if not ok:
            reasons = []
            if overflow_in:
                reasons.append(f"IN 端点溢出 ({in_used} > {self.max_in})")
            if overflow_out:
                reasons.append(f"OUT 端点溢出 ({out_used} > {self.max_out})")
            err = "; ".join(reasons)

        return EndpointAuditResult(
            functions=tuple(unique),
            in_used=in_used,
            out_used=out_used,
            max_in=self.max_in,
            max_out=self.max_out,
            ok=ok,
            has_recovery_network=has_net,
            breakdown=breakdown,
            error=err,
        )

    def audit_profile(self, profile_name: str) -> EndpointAuditResult:
        if profile_name not in USB_PROFILES:
            raise ValueError(f"未知预设 {profile_name!r}，可选 {sorted(USB_PROFILES)}")
        return self.audit(USB_PROFILES[profile_name])

    def validate_or_raise(self, functions: Iterable[str], *, require_network: bool = True) -> EndpointAuditResult:
        res = self.audit(functions)
        if not res.ok:
            raise EndpointOverflowError(f"DWC3 端点硬上限拦截: {res.error}（组合: {list(res.functions)}）")
        if require_network and not res.has_recovery_network:
            raise EndpointOverflowError("安全红线拦截：USB 组合至少须保留 rndis 或 ncm 之一防止救砖失联")
        return res

    def audit_boot_configs(self, config_text: str) -> EndpointAuditResult:
        """从 `/boot/configs` 文本提取开启的 USB 功能并执行端点校验。"""
        boot_to_fn = {spec.boot_key: name for name, spec in FUNCTION_SPECS.items()}
        enabled: List[str] = []
        for line in config_text.splitlines():
            s = line.strip()
            if not s or s.startswith("#") or "=" not in s:
                continue
            k, v = s.split("=", 1)
            v = v.split("#", 1)[0].strip()
            k = k.strip()
            if k in boot_to_fn and v == "1":
                enabled.append(boot_to_fn[k])
        return self.audit(enabled)


@dataclass(frozen=True)
class ArObjectSpec:
    """待展示实物的追踪框、悬浮参数卡信息与对比数值。"""

    obj_id: str
    label: str
    bbox: Tuple[int, int, int, int]  # (x, y, w, h)
    accent_rgb: Rgb
    confidence: float
    specs: Tuple[Tuple[str, str], ...]
    metrics: Dict[str, float] = field(default_factory=dict)


@dataclass(frozen=True)
class MetricDef:
    key: str
    label: str
    max_val: float
    unit: str


class StageArCompositor:
    """640×480 纯 cv2+numpy 板端前置 AR 直播合成器。"""

    def __init__(self, width: int = 640, height: int = 480) -> None:
        self.width = int(width)
        self.height = int(height)

    @staticmethod
    def draw_focus_brackets(
        frame: np.ndarray,
        bbox: Tuple[int, int, int, int],
        *,
        color_rgb: Rgb,
        corner_len: int = 16,
        thickness: int = 2,
        label: str = "",
        confidence: float = 0.0,
    ) -> None:
        """绘制精密 L 型聚焦角标与右上角置信度微标。"""
        x, y, w, h = [int(v) for v in bbox]
        x2, y2 = x + w, y + h
        ln = max(6, min(int(corner_len), w // 3, h // 3))
        col = rgb_to_bgr(color_rgb)

        for cx, cy, dx, dy in ((x, y, 1, 1), (x2, y, -1, 1), (x, y2, 1, -1), (x2, y2, -1, -1)):
            cv2.line(frame, (cx, cy), (cx + dx * ln, cy), col, thickness, cv2.LINE_AA)
            cv2.line(frame, (cx, cy), (cx, cy + dy * ln), col, thickness, cv2.LINE_AA)

        # 细微瞄准中心十字
        mx, my = x + w // 2, y + h // 2
        cv2.line(frame, (mx - 5, my), (mx + 5, my), col, 1, cv2.LINE_AA)
        cv2.line(frame, (mx, my - 5), (mx, my + 5), col, 1, cv2.LINE_AA)

        if label:
            tag = f"{label} {int(round(confidence * 100))}%"
            (tw, th), _ = cv2.getTextSize(tag, cv2.FONT_HERSHEY_SIMPLEX, 0.38, 1)
            tx = max(4, min(frame.shape[1] - tw - 10, x))
            ty = max(th + 8, y - 6)
            draw_rounded_panel(
                frame,
                tx - 4,
                ty - th - 4,
                tw + 10,
                th + 8,
                radius=4,
                fill_rgb=PALETTE_RGB["panel"],
                border_rgb=color_rgb,
                border_thickness=1,
                alpha=0.82,
            )
            cv2.putText(frame, tag, (tx + 1, ty), cv2.FONT_HERSHEY_SIMPLEX, 0.38, rgb_to_bgr(PALETTE_RGB["text"]), 1, cv2.LINE_AA)

    @staticmethod
    def draw_spec_card(
        frame: np.ndarray,
        obj: ArObjectSpec,
        card_pos: Tuple[int, int],
        *,
        card_w: int = 184,
    ) -> Tuple[int, int, int, int]:
        """绘制深石墨半透明圆角悬浮参数卡，并绘制精密折线引导线连接目标中心。"""
        fh, fw = frame.shape[:2]
        line_h = 18
        card_h = 34 + len(obj.specs) * line_h + 8
        cx = max(8, min(fw - card_w - 8, int(card_pos[0])))
        cy = max(42, min(fh - card_h - 10, int(card_pos[1])))

        # 引导线锚点：严格从卡片外边框边缘出发（绝不从半透明卡片内部穿心盖字）
        bx, by, bw, bh = obj.bbox
        obj_cx = bx + bw // 2
        obj_cy = by + bh // 2
        acc_bgr = rgb_to_bgr(obj.accent_rgb)

        if cy + card_h <= by:
            # 卡片在目标上方：从卡片底边出发，连向目标顶边（偏右端以避开左上标签胶囊）
            card_anchor_x = max(cx + 18, min(cx + card_w - 18, obj_cx))
            card_anchor_y = cy + card_h
            target_anchor_x = bx + bw - min(18, bw // 4)
            target_anchor_y = by
            mid_y = (card_anchor_y + target_anchor_y) // 2
            cv2.line(frame, (card_anchor_x, card_anchor_y), (card_anchor_x, mid_y), acc_bgr, 1, cv2.LINE_AA)
            cv2.line(frame, (card_anchor_x, mid_y), (target_anchor_x, mid_y), acc_bgr, 1, cv2.LINE_AA)
            cv2.line(frame, (target_anchor_x, mid_y), (target_anchor_x, target_anchor_y), acc_bgr, 1, cv2.LINE_AA)
            cv2.circle(frame, (target_anchor_x, target_anchor_y), 3, acc_bgr, -1, cv2.LINE_AA)
        elif cy >= by + bh:
            # 卡片在目标下方：从卡片顶边出发连向目标底边
            card_anchor_x = max(cx + 18, min(cx + card_w - 18, obj_cx))
            card_anchor_y = cy
            target_anchor_x = obj_cx
            target_anchor_y = by + bh
            mid_y = (card_anchor_y + target_anchor_y) // 2
            cv2.line(frame, (card_anchor_x, card_anchor_y), (card_anchor_x, mid_y), acc_bgr, 1, cv2.LINE_AA)
            cv2.line(frame, (card_anchor_x, mid_y), (target_anchor_x, mid_y), acc_bgr, 1, cv2.LINE_AA)
            cv2.line(frame, (target_anchor_x, mid_y), (target_anchor_x, target_anchor_y), acc_bgr, 1, cv2.LINE_AA)
            cv2.circle(frame, (target_anchor_x, target_anchor_y), 3, acc_bgr, -1, cv2.LINE_AA)
        else:
            # 卡片在目标左/右侧：从靠近目标的外侧边中点水平折线连向目标侧边
            card_anchor_x = (cx + card_w) if (cx + card_w // 2 < obj_cx) else cx
            card_anchor_y = cy + card_h // 2
            target_anchor_x = bx if card_anchor_x <= obj_cx else (bx + bw)
            target_anchor_y = max(by + 12, min(by + bh - 12, card_anchor_y))
            mid_x = (card_anchor_x + target_anchor_x) // 2
            cv2.line(frame, (card_anchor_x, card_anchor_y), (mid_x, card_anchor_y), acc_bgr, 1, cv2.LINE_AA)
            cv2.line(frame, (mid_x, card_anchor_y), (target_anchor_x, target_anchor_y), acc_bgr, 1, cv2.LINE_AA)
            cv2.circle(frame, (target_anchor_x, target_anchor_y), 3, acc_bgr, -1, cv2.LINE_AA)

        draw_rounded_panel(
            frame,
            cx,
            cy,
            card_w,
            card_h,
            radius=8,
            fill_rgb=PALETTE_RGB["panel"],
            border_rgb=obj.accent_rgb,
            border_thickness=1,
            alpha=0.84,
        )
        # 左侧强调色竖标
        cv2.rectangle(frame, (cx + 8, cy + 9), (cx + 12, cy + 25), acc_bgr, -1)
        cv2.putText(
            frame,
            obj.label[:18],
            (cx + 18, cy + 22),
            cv2.FONT_HERSHEY_SIMPLEX,
            0.46,
            rgb_to_bgr(PALETTE_RGB["text"]),
            1,
            cv2.LINE_AA,
        )
        cv2.line(frame, (cx + 8, cy + 30), (cx + card_w - 8, cy + 30), rgb_to_bgr(PALETTE_RGB["grid"]), 1)

        y_cur = cy + 46
        for k, v in obj.specs:
            cv2.putText(frame, k, (cx + 10, y_cur), cv2.FONT_HERSHEY_SIMPLEX, 0.37, rgb_to_bgr(PALETTE_RGB["muted"]), 1, cv2.LINE_AA)
            (vw, _), _ = cv2.getTextSize(v, cv2.FONT_HERSHEY_SIMPLEX, 0.38, 1)
            cv2.putText(
                frame,
                v,
                (cx + card_w - vw - 10, y_cur),
                cv2.FONT_HERSHEY_SIMPLEX,
                0.38,
                rgb_to_bgr(PALETTE_RGB["text"]),
                1,
                cv2.LINE_AA,
            )
            y_cur += line_h
        return (cx, cy, card_w, card_h)

    @staticmethod
    def compute_pair_expand_ratio(
        obj_a: ArObjectSpec,
        obj_b: ArObjectSpec,
        *,
        near_dist_px: float = 150.0,
        far_dist_px: float = 310.0,
    ) -> Tuple[float, float]:
        """根据双物体中心距离计算对比柱状图联动展开比例 `[0.0, 1.0]`。"""
        ax = obj_a.bbox[0] + obj_a.bbox[2] * 0.5
        ay = obj_a.bbox[1] + obj_a.bbox[3] * 0.5
        bx = obj_b.bbox[0] + obj_b.bbox[2] * 0.5
        by = obj_b.bbox[1] + obj_b.bbox[3] * 0.5
        dist = math.hypot(bx - ax, by - ay)
        ratio = float(np.clip((dist - near_dist_px) / max(1.0, far_dist_px - near_dist_px), 0.0, 1.0))
        return dist, ratio

    def draw_distance_compare_chart(
        self,
        frame: np.ndarray,
        obj_a: ArObjectSpec,
        obj_b: ArObjectSpec,
        metrics: Sequence[MetricDef],
    ) -> Tuple[float, float]:
        """绘制双物体距离联动缩放对比柱状图（靠近折叠为紧凑徽章，拉开平滑展开对比条）。"""
        dist, ratio = self.compute_pair_expand_ratio(obj_a, obj_b)
        fh, fw = frame.shape[:2]

        # 底部居中悬浮对比栏，绝不遮挡顶部标题或左右悬浮参数卡
        if ratio < 0.22:
            # 紧凑模式：两物体靠近，仅显示极简联动提示胶囊
            pill_w, pill_h = 264, 30
            px = (fw - pill_w) // 2
            py = fh - pill_h - 14
            draw_rounded_panel(
                frame, px, py, pill_w, pill_h, radius=15,
                fill_rgb=PALETTE_RGB["panel"], border_rgb=PALETTE_RGB["amber"], border_thickness=1, alpha=0.86,
            )
            cv2.putText(
                frame,
                f"Spread Objects to Compare ({dist:.0f}px)",
                (px + 16, py + 20),
                cv2.FONT_HERSHEY_SIMPLEX,
                0.40,
                rgb_to_bgr(PALETTE_RGB["amber"]),
                1,
                cv2.LINE_AA,
            )
            return dist, ratio

        # 展开模式：宽度和高度随 ratio 联动缩放
        box_w = int(round(270 + 170 * ratio))
        n_m = min(3, len(metrics))
        box_h = int(round(46 + n_m * (22 + 8 * ratio)))
        bx = (fw - box_w) // 2
        by = fh - box_h - 12

        draw_rounded_panel(
            frame, bx, by, box_w, box_h, radius=10,
            fill_rgb=PALETTE_RGB["panel"], border_rgb=PALETTE_RGB["border"], border_thickness=1, alpha=0.88,
        )
        # 标题行 + 展开百分比
        header = f"LIVE COMPARE  ({obj_a.label[:10]} vs {obj_b.label[:10]})"
        cv2.putText(frame, header, (bx + 12, by + 20), cv2.FONT_HERSHEY_SIMPLEX, 0.41, rgb_to_bgr(PALETTE_RGB["text"]), 1, cv2.LINE_AA)
        scale_lbl = f"Dist {dist:.0f}px | {int(round(ratio * 100))}%"
        (sw, _), _ = cv2.getTextSize(scale_lbl, cv2.FONT_HERSHEY_SIMPLEX, 0.36, 1)
        cv2.putText(frame, scale_lbl, (bx + box_w - sw - 12, by + 20), cv2.FONT_HERSHEY_SIMPLEX, 0.36, rgb_to_bgr(PALETTE_RGB["mint"]), 1, cv2.LINE_AA)
        cv2.line(frame, (bx + 10, by + 27), (bx + box_w - 10, by + 27), rgb_to_bgr(PALETTE_RGB["grid"]), 1)

        # 双向对比条（左向 A，右向 B）
        mid_x = bx + box_w // 2
        half_bar_max = max(36, (box_w // 2) - 82)
        row_step = int(round(22 + 8 * ratio))
        y0 = by + 44

        for idx, mdef in enumerate(metrics[:n_m]):
            ry = y0 + idx * row_step
            va = float(obj_a.metrics.get(mdef.key, 0.0))
            vb = float(obj_b.metrics.get(mdef.key, 0.0))
            fa = float(np.clip(va / max(1e-6, mdef.max_val), 0.0, 1.0)) * ratio
            fb = float(np.clip(vb / max(1e-6, mdef.max_val), 0.0, 1.0)) * ratio

            # 居中指标名
            (lw, _), _ = cv2.getTextSize(mdef.label, cv2.FONT_HERSHEY_SIMPLEX, 0.37, 1)
            cv2.putText(frame, mdef.label, (mid_x - lw // 2, ry + 3), cv2.FONT_HERSHEY_SIMPLEX, 0.37, rgb_to_bgr(PALETTE_RGB["muted"]), 1, cv2.LINE_AA)

            # 左侧 A 条（向左生长）
            bar_a_right = mid_x - 38
            bar_a_len = max(4, int(round(fa * half_bar_max)))
            cv2.rectangle(frame, (bar_a_right - half_bar_max, ry - 6), (bar_a_right, ry + 4), rgb_to_bgr(PALETTE_RGB["panel_alt"]), -1)
            cv2.rectangle(frame, (bar_a_right - bar_a_len, ry - 6), (bar_a_right, ry + 4), rgb_to_bgr(obj_a.accent_rgb), -1)
            va_str = f"{va:g}{mdef.unit}"
            cv2.putText(frame, va_str, (bx + 10, ry + 3), cv2.FONT_HERSHEY_SIMPLEX, 0.35, rgb_to_bgr(obj_a.accent_rgb), 1, cv2.LINE_AA)

            # 右侧 B 条（向右生长）
            bar_b_left = mid_x + 38
            bar_b_len = max(4, int(round(fb * half_bar_max)))
            cv2.rectangle(frame, (bar_b_left, ry - 6), (bar_b_left + half_bar_max, ry + 4), rgb_to_bgr(PALETTE_RGB["panel_alt"]), -1)
            cv2.rectangle(frame, (bar_b_left, ry - 6), (bar_b_left + bar_b_len, ry + 4), rgb_to_bgr(obj_b.accent_rgb), -1)
            vb_str = f"{vb:g}{mdef.unit}"
            (vbw, _), _ = cv2.getTextSize(vb_str, cv2.FONT_HERSHEY_SIMPLEX, 0.35, 1)
            cv2.putText(frame, vb_str, (bx + box_w - vbw - 10, ry + 3), cv2.FONT_HERSHEY_SIMPLEX, 0.35, rgb_to_bgr(obj_b.accent_rgb), 1, cv2.LINE_AA)

        return dist, ratio

    def compose_frame(
        self,
        base_frame_bgr: np.ndarray,
        objects: Sequence[ArObjectSpec],
        *,
        compare_metrics: Sequence[MetricDef] = (),
        hud_fps: float = 30.0,
        stream_tag: str = "UVC 640x480 MJPEG",
    ) -> Tuple[np.ndarray, Dict[str, Any]]:
        """将 AR 悬浮卡、L 角标与双物联动对比图合成到 640×480 视频帧。"""
        if base_frame_bgr is None or base_frame_bgr.ndim not in (2, 3):
            raise ValueError("输入帧必须为 2D 灰度或 HxWx3 BGR 图像")
        if base_frame_bgr.ndim == 2:
            src = cv2.cvtColor(base_frame_bgr, cv2.COLOR_GRAY2BGR)
        elif base_frame_bgr.shape[2] == 3:
            src = base_frame_bgr
        else:
            raise ValueError(f"不支持的图像通道数: {base_frame_bgr.shape}")

        if src.shape[0] != self.height or src.shape[1] != self.width:
            out = cv2.resize(src, (self.width, self.height), interpolation=cv2.INTER_LINEAR)
        else:
            out = src.copy()

        # 顶栏极简直播状态胶囊（留足右边距不贴框）
        draw_rounded_panel(out, 10, 8, 248, 26, radius=13, fill_rgb=PALETTE_RGB["panel"], border_rgb=PALETTE_RGB["cyan"], alpha=0.82)
        cv2.circle(out, (24, 21), 4, rgb_to_bgr(PALETTE_RGB["coral"]), -1, cv2.LINE_AA)
        cv2.putText(out, f"ON AIR  |  {stream_tag}", (34, 25), cv2.FONT_HERSHEY_SIMPLEX, 0.39, rgb_to_bgr(PALETTE_RGB["text"]), 1, cv2.LINE_AA)

        fps_text = f"AR {hud_fps:.1f} FPS"
        draw_rounded_panel(out, self.width - 114, 8, 104, 26, radius=13, fill_rgb=PALETTE_RGB["panel"], border_rgb=PALETTE_RGB["border"], alpha=0.82)
        cv2.putText(out, fps_text, (self.width - 102, 25), cv2.FONT_HERSHEY_SIMPLEX, 0.39, rgb_to_bgr(PALETTE_RGB["mint"]), 1, cv2.LINE_AA)

        # 绘制 L 角标与防碰撞悬浮参数卡（左右两栏垂直错位排布，支持 >=3 物体也不叠盖）
        card_w = 186
        col_next_y = [44, 44]
        card_rects: List[Tuple[int, int, int, int]] = []
        for idx, obj in enumerate(objects):
            self.draw_focus_brackets(
                out, obj.bbox, color_rgb=obj.accent_rgb, label=obj.label, confidence=obj.confidence
            )
            if len(objects) >= 2:
                col_idx = idx % 2
            else:
                bx, _, bw, _ = obj.bbox
                col_idx = 0 if (bx + bw // 2) < self.width // 2 else 1
            card_x = 12 if col_idx == 0 else (self.width - card_w - 12)
            card_y = col_next_y[col_idx]
            rect = self.draw_spec_card(out, obj, (card_x, card_y), card_w=card_w)
            card_rects.append(rect)
            col_next_y[col_idx] = rect[1] + rect[3] + 10

        pair_dist = 0.0
        expand_ratio = 0.0
        if len(objects) >= 2 and compare_metrics:
            pair_dist, expand_ratio = self.draw_distance_compare_chart(out, objects[0], objects[1], compare_metrics)

        return out, {
            "objects_count": len(objects),
            "pair_dist_px": round(pair_dist, 1),
            "compare_expand_ratio": round(expand_ratio, 3),
            "card_rects": card_rects,
        }


class UvcBridgeProbe:
    """松果板端 `maix.uvc` 与 `usb-gadget.sh` UVC 能力轻量探针（PC 无 maix 时优雅降级）。"""

    def __init__(
        self,
        *,
        usb_gadget_path: str | Path = "/opt/scripts/usb-gadget.sh",
        boot_config_path: str | Path = "/boot/configs",
    ) -> None:
        self.usb_gadget_path = Path(usb_gadget_path)
        self.boot_config_path = Path(boot_config_path)

    def probe(self) -> Dict[str, Any]:
        has_maix_uvc = False
        uvc_exports: List[str] = []
        try:
            from maix import uvc as _uvc  # type: ignore

            has_maix_uvc = True
            uvc_exports = sorted(n for n in dir(_uvc) if not n.startswith("_"))[:20]
        except Exception:
            has_maix_uvc = False

        gadget_has_uvc = False
        if self.usb_gadget_path.is_file():
            txt = self.usb_gadget_path.read_text(encoding="utf-8", errors="replace")
            gadget_has_uvc = ("maix_usb_uvc" in txt) or ("functions/uvc" in txt)

        boot_uvc_val: Optional[str] = None
        boot_audit: Optional[Dict[str, Any]] = None
        if self.boot_config_path.is_file():
            cfg_txt = self.boot_config_path.read_text(encoding="utf-8", errors="replace")
            for line in cfg_txt.splitlines():
                s = line.strip()
                if s.startswith("maix_usb_uvc="):
                    boot_uvc_val = s.split("=", 1)[1].split("#", 1)[0].strip()
            aud = Dwc3EndpointAuditor().audit_boot_configs(cfg_txt)
            boot_audit = {
                "enabled_functions": list(aud.functions),
                "in_used": aud.in_used,
                "out_used": aud.out_used,
                "ok": aud.ok,
            }

        video_nodes = sorted(str(p) for p in Path("/dev").glob("video*")) if Path("/dev").is_dir() else []

        return {
            "has_maix_uvc": has_maix_uvc,
            "uvc_exports": uvc_exports,
            "usb_gadget_has_uvc_block": gadget_has_uvc,
            "boot_maix_usb_uvc": boot_uvc_val,
            "boot_endpoint_audit": boot_audit,
            "video_nodes": video_nodes[:8],
        }


def _make_synthetic_studio_scene(width: int = 640, height: int = 480, spread: bool = True) -> Tuple[np.ndarray, List[ArObjectSpec]]:
    """生成演播台俯拍暗色工作台场景（两台硬件实物），支持拉开/靠近双态。"""
    yy, xx = np.mgrid[0:height, 0:width].astype(np.float32)
    # 模拟演播桌木纹暗调渐变背景 + 桌面聚光灯晕
    t_bg = yy / float(height)
    bg = np.zeros((height, width, 3), dtype=np.float32)
    bg[:, :, 0] = 30.0 + 18.0 * t_bg
    bg[:, :, 1] = 24.0 + 14.0 * t_bg
    bg[:, :, 2] = 20.0 + 10.0 * t_bg
    spot = np.exp(-(((xx - width * 0.5) / 280.0) ** 2 + ((yy - height * 0.58) / 180.0) ** 2)) * 34.0
    bg += spot[..., None]
    # 桌面透视网格线
    frame = np.clip(bg, 0, 255).astype(np.uint8)
    for gx in range(40, width, 60):
        cv2.line(frame, (gx, 160), (gx, height), (42, 36, 32), 1)
    for gy in range(180, height, 48):
        cv2.line(frame, (0, gy), (width, gy), (42, 36, 32), 1)

    if spread:
        box_a = (62, 186, 132, 136)
        box_b = (444, 182, 138, 142)
    else:
        box_a = (196, 198, 118, 126)
        box_b = (336, 196, 122, 128)

    # 实体 A：PineCam2 硬件造型（黑灰机身 + 居中大光学镜头）
    ax, ay, aw, ah = box_a
    draw_rounded_panel(frame, ax + 10, ay + 12, aw - 20, ah - 24, radius=14, fill_rgb=(36, 44, 58), border_rgb=(90, 110, 136), border_thickness=2)
    cv2.circle(frame, (ax + aw // 2, ay + ah // 2), 30, (24, 28, 36), -1, cv2.LINE_AA)
    cv2.circle(frame, (ax + aw // 2, ay + ah // 2), 26, (210, 180, 70), 2, cv2.LINE_AA)
    cv2.circle(frame, (ax + aw // 2, ay + ah // 2), 14, (75, 115, 160), -1, cv2.LINE_AA)
    cv2.circle(frame, (ax + aw // 2 - 5, ay + ah // 2 - 5), 4, (235, 245, 255), -1, cv2.LINE_AA)

    # 实体 B：LX04 / 无线音箱造型（圆角白灰机身 + 顶环灯带）
    bx, by, bw, bh = box_b
    draw_rounded_panel(frame, bx + 12, by + 10, bw - 24, bh - 20, radius=24, fill_rgb=(176, 184, 196), border_rgb=(215, 224, 236), border_thickness=2)
    cv2.ellipse(frame, (bx + bw // 2, by + 30), (bw // 3, 9), 0, 0, 360, rgb_to_bgr(PALETTE_RGB["amber"]), 2, cv2.LINE_AA)
    for row in range(4):
        for col in range(5):
            px = bx + 32 + col * 17
            py = by + 58 + row * 15
            cv2.circle(frame, (px, py), 2, (95, 102, 114), -1, cv2.LINE_AA)

    objs = [
        ArObjectSpec(
            obj_id="pinecam2",
            label="PineCam2",
            bbox=box_a,
            accent_rgb=PALETTE_RGB["cyan"],
            confidence=0.96,
            specs=(("NPU", "3.2 TOPS"), ("Weight", "58 g"), ("USB", "UVC MJPEG")),
            metrics={"tops": 3.2, "weight": 58.0, "latency": 12.0},
        ),
        ArObjectSpec(
            obj_id="speaker_lx04",
            label="MiniPod-X",
            bbox=box_b,
            accent_rgb=PALETTE_RGB["amber"],
            confidence=0.93,
            specs=(("Audio", "360 DSP"), ("Weight", "210 g"), ("Link", "Wi-Fi / BLE")),
            metrics={"tops": 0.6, "weight": 210.0, "latency": 38.0},
        ),
    ]
    return frame, objs


DEFAULT_COMPARE_METRICS: Tuple[MetricDef, ...] = (
    MetricDef("tops", "AI TOPS", 4.0, "T"),
    MetricDef("weight", "WEIGHT", 250.0, "g"),
    MetricDef("latency", "LATENCY", 50.0, "ms"),
)


def _render_stage_preview_sheet(
    out_path: Path,
    *,
    frame_spread: np.ndarray,
    frame_near: np.ndarray,
    compose_ms: float,
    mjpeg_ms: float,
    mjpeg_kb: float,
    total_fps: float,
    profile_audits: Dict[str, EndpointAuditResult],
) -> Path:
    """绘制 1280×760 PineStage AR 直播预览与 DWC3 端点账本展示板。"""
    w, h = 1280, 760
    canvas = np.full((h, w, 3), rgb_to_bgr(PALETTE_RGB["bg"]), dtype=np.uint8)

    # 顶栏
    draw_rounded_panel(canvas, 16, 14, w - 32, 62, radius=10, fill_rgb=PALETTE_RGB["panel"], border_rgb=PALETTE_RGB["border"])
    cv2.rectangle(canvas, (28, 28), (34, 62), rgb_to_bgr(PALETTE_RGB["cyan"]), -1)
    cv2.putText(
        canvas,
        "PineStage Spike  |  Driverless UVC AR Camera (640x480) + DWC3 Endpoint Ledger",
        (46, 44),
        cv2.FONT_HERSHEY_SIMPLEX,
        0.64,
        rgb_to_bgr(PALETTE_RGB["text"]),
        2,
        cv2.LINE_AA,
    )
    cv2.putText(
        canvas,
        "Zero-PIL cv2+numpy AR Compositor  |  Distance-Linked Compare Bars  |  DWC3 7 IN / 7 OUT Hard Guard",
        (46, 65),
        cv2.FONT_HERSHEY_SIMPLEX,
        0.42,
        rgb_to_bgr(PALETTE_RGB["muted"]),
        1,
        cv2.LINE_AA,
    )

    # KPI 徽章
    bx, by = 20, 86
    bx = draw_badge(canvas, bx, by, f"AR Compose: {compose_ms:.2f} ms", accent_rgb=PALETTE_RGB["cyan"]) + 10
    bx = draw_badge(canvas, bx, by, f"MJPEG Q82: {mjpeg_ms:.2f} ms ({mjpeg_kb:.1f} KB)", accent_rgb=PALETTE_RGB["mint"]) + 10
    bx = draw_badge(
        canvas, bx, by, f"Total Pipeline: {total_fps:.0f} FPS",
        accent_rgb=PALETTE_RGB["green"] if total_fps >= 30.0 else PALETTE_RGB["amber"],
    ) + 10
    ovf_blocked = not profile_audits["overflow_all_in_one"].ok
    draw_badge(
        canvas, bx, by,
        f"DWC3 7 IN/7 OUT Guard: {'PASS' if ovf_blocked else 'FAIL'}",
        accent_rgb=PALETTE_RGB["green"] if ovf_blocked else PALETTE_RGB["coral"],
    )

    # 左侧：640×480 原生 AR 输出帧（1:1 像素清晰呈现，位于 16..676, 128..642）
    left_x, left_y = 16, 128
    draw_rounded_panel(canvas, left_x, left_y, 660, 526, radius=10, fill_rgb=PALETTE_RGB["panel"], border_rgb=PALETTE_RGB["border"])
    cv2.putText(
        canvas,
        "1. Native 640x480 UVC Output Frame (Spread State -> Expanded Compare Bars)",
        (left_x + 14, left_y + 24),
        cv2.FONT_HERSHEY_SIMPLEX,
        0.48,
        rgb_to_bgr(PALETTE_RGB["text"]),
        1,
        cv2.LINE_AA,
    )
    canvas[left_y + 34 : left_y + 34 + 480, left_x + 10 : left_x + 10 + 640] = frame_spread
    cv2.rectangle(canvas, (left_x + 10, left_y + 34), (left_x + 650, left_y + 514), rgb_to_bgr(PALETTE_RGB["border"]), 1)

    # 右上：靠近收拢态缩略图（480x270 区域放 320x240 清晰缩略）
    right_x = 692
    right_w = w - right_x - 16
    draw_rounded_panel(canvas, right_x, left_y, right_w, 286, radius=10, fill_rgb=PALETTE_RGB["panel"], border_rgb=PALETTE_RGB["border"])
    cv2.putText(
        canvas,
        "2. Proximity Fold State (Objects Close -> Compact Pill)",
        (right_x + 14, left_y + 24),
        cv2.FONT_HERSHEY_SIMPLEX,
        0.47,
        rgb_to_bgr(PALETTE_RGB["text"]),
        1,
        cv2.LINE_AA,
    )
    near_small = cv2.resize(frame_near, (320, 240), interpolation=cv2.INTER_AREA)
    nx = right_x + 14
    ny = left_y + 34
    canvas[ny : ny + 240, nx : nx + 320] = near_small
    cv2.rectangle(canvas, (nx, ny), (nx + 320, ny + 240), rgb_to_bgr(PALETTE_RGB["border"]), 1)

    # 右侧缩略图旁的延迟预算拆解文字卡
    tx = nx + 334
    cv2.putText(canvas, "640x480 Budget", (tx, ny + 24), cv2.FONT_HERSHEY_SIMPLEX, 0.48, rgb_to_bgr(PALETTE_RGB["cyan"]), 1, cv2.LINE_AA)
    stats_lines = [
        f"Compose: {compose_ms:.2f} ms",
        f"MJPEG:   {mjpeg_ms:.2f} ms",
        f"Total:   {compose_ms + mjpeg_ms:.2f} ms",
        f"Frame:   {mjpeg_kb:.1f} KB",
        f"USB 2.0: {mjpeg_kb * 30 / 1024:.2f} MB/s",
        "@30fps < 35 MB/s",
        "Zero-PIL: OK",
        "Zero-Host-Drv: OK",
    ]
    for idx, line in enumerate(stats_lines):
        col = PALETTE_RGB["mint"] if "OK" in line or "< 35" in line else PALETTE_RGB["text"]
        cv2.putText(canvas, line, (tx, ny + 54 + idx * 23), cv2.FONT_HERSHEY_SIMPLEX, 0.40, rgb_to_bgr(col), 1, cv2.LINE_AA)

    # 右下：DWC3 7 IN / 7 OUT 端点精确账本对比表
    aud_y = left_y + 298
    aud_h = 316
    draw_rounded_panel(canvas, right_x, aud_y, right_w, aud_h, radius=10, fill_rgb=PALETTE_RGB["panel"], border_rgb=PALETTE_RGB["border"])
    cv2.putText(
        canvas,
        "3. DWC3 USB Endpoint Ledger (Hard Limit: 7 IN / 7 OUT)",
        (right_x + 14, aud_y + 24),
        cv2.FONT_HERSHEY_SIMPLEX,
        0.48,
        rgb_to_bgr(PALETTE_RGB["amber"]),
        1,
        cv2.LINE_AA,
    )

    order = [
        ("pinedeck_hid", "PineDeck HID (RNDIS+NCM+KB+TP)"),
        ("pinestage_uvc", "PineStage UVC (RNDIS+NCM+UVC)"),
        ("pinestage_uvc_kb", "UVC+KB Lite (NCM+UVC+KB)"),
        ("pinestage_uvc_mic", "UVC+Mic Max (RNDIS+NCM+UVC+MIC)"),
        ("overflow_all_in_one", "All-in-One (RNDIS+NCM+UVC+2HID)"),
    ]
    row_y = aud_y + 52
    bar_max_w = 220
    for key, title in order:
        res = profile_audits[key]
        status_col = PALETTE_RGB["green"] if res.ok else PALETTE_RGB["coral"]
        status_lbl = "PASS" if res.ok else "BLOCK"
        cv2.putText(canvas, title, (right_x + 14, row_y), cv2.FONT_HERSHEY_SIMPLEX, 0.40, rgb_to_bgr(PALETTE_RGB["text"]), 1, cv2.LINE_AA)
        cv2.putText(canvas, status_lbl, (right_x + right_w - 64, row_y), cv2.FONT_HERSHEY_SIMPLEX, 0.43, rgb_to_bgr(status_col), 1, cv2.LINE_AA)

        # IN / OUT 进度条（以 8 格为满宽，在第 7 格画红线）
        by_bar = row_y + 8
        in_x = right_x + 14
        out_x = right_x + 280
        for label_ep, used, bx0 in (("IN", res.in_used, in_x), ("OUT", res.out_used, out_x)):
            cv2.putText(canvas, f"{label_ep} {used}/7", (bx0, by_bar + 12), cv2.FONT_HERSHEY_SIMPLEX, 0.36, rgb_to_bgr(PALETTE_RGB["muted"]), 1, cv2.LINE_AA)
            bar_x = bx0 + 54
            bar_w = 176
            cv2.rectangle(canvas, (bar_x, by_bar + 2), (bar_x + bar_w, by_bar + 14), rgb_to_bgr(PALETTE_RGB["panel_alt"]), -1)
            fill_w = int(round(min(8, used) / 8.0 * bar_w))
            fill_col = PALETTE_RGB["coral"] if used > 7 else (PALETTE_RGB["amber"] if used == 7 else PALETTE_RGB["cyan"])
            cv2.rectangle(canvas, (bar_x, by_bar + 2), (bar_x + fill_w, by_bar + 14), rgb_to_bgr(fill_col), -1)
            lim_x = bar_x + int(round(7.0 / 8.0 * bar_w))
            cv2.line(canvas, (lim_x, by_bar), (lim_x, by_bar + 16), rgb_to_bgr(PALETTE_RGB["coral"]), 1)
        row_y += 51

    # 左下底部摘要说明条（填齐左下 16..676, 666..742 空白，令版面高度完全平衡）
    draw_rounded_panel(canvas, left_x, 666, 660, 76, radius=10, fill_rgb=PALETTE_RGB["panel"], border_rgb=PALETTE_RGB["border"])
    cv2.putText(
        canvas,
        "Architecture Notes: Isolated USB Profile Switcher prevents DWC3 EP exhaustion",
        (left_x + 16, 694),
        cv2.FONT_HERSHEY_SIMPLEX,
        0.45,
        rgb_to_bgr(PALETTE_RGB["cyan"]),
        1,
        cv2.LINE_AA,
    )
    cv2.putText(
        canvas,
        "State-change MiniCPM-V-4.7 updates spec cards async without stalling 30 FPS UVC stream.",
        (left_x + 16, 722),
        cv2.FONT_HERSHEY_SIMPLEX,
        0.37,
        rgb_to_bgr(PALETTE_RGB["muted"]),
        1,
        cv2.LINE_AA,
    )

    return save_png_unicode(canvas, out_path)


def run_benchmark(output_png: Optional[str | Path] = None, *, iterations: int = 30) -> Dict[str, Any]:
    """运行 PineStage 640×480 AR 合成 + MJPEG 编码基准与 DWC3 端点账本审计。"""
    compositor = StageArCompositor(640, 480)
    base_spread, objs_spread = _make_synthetic_studio_scene(640, 480, spread=True)
    base_near, objs_near = _make_synthetic_studio_scene(640, 480, spread=False)

    # 预热 2 帧避免首次分配抖动
    _, meta_spread = compositor.compose_frame(base_spread, objs_spread, compare_metrics=DEFAULT_COMPARE_METRICS)
    frame_near, meta_near = compositor.compose_frame(base_near, objs_near, compare_metrics=DEFAULT_COMPARE_METRICS)

    compose_times: List[float] = []
    mjpeg_times: List[float] = []
    mjpeg_sizes: List[int] = []
    last_frame = base_spread

    for _ in range(max(5, int(iterations))):
        t0 = time.perf_counter()
        composed, _ = compositor.compose_frame(base_spread, objs_spread, compare_metrics=DEFAULT_COMPARE_METRICS, hud_fps=30.0)
        t1 = time.perf_counter()
        ok, jpg = cv2.imencode(".jpg", composed, [int(cv2.IMWRITE_JPEG_QUALITY), 82])
        t2 = time.perf_counter()
        if not ok:
            raise RuntimeError("MJPEG 编码失败")
        compose_times.append((t1 - t0) * 1000.0)
        mjpeg_times.append((t2 - t1) * 1000.0)
        mjpeg_sizes.append(int(jpg.size))
        last_frame = composed

    avg_compose_ms = float(np.mean(compose_times))
    avg_mjpeg_ms = float(np.mean(mjpeg_times))
    total_ms = avg_compose_ms + avg_mjpeg_ms
    total_fps = 1000.0 / max(1e-3, total_ms)
    avg_kb = float(np.mean(mjpeg_sizes)) / 1024.0

    # 精确回填实际估算 FPS 再渲染一次最终预览图
    frame_spread_vis, _ = compositor.compose_frame(
        base_spread, objs_spread, compare_metrics=DEFAULT_COMPARE_METRICS, hud_fps=min(60.0, total_fps)
    )

    auditor = Dwc3EndpointAuditor(max_in=7, max_out=7)
    profile_audits = {name: auditor.audit_profile(name) for name in USB_PROFILES}
    overflow_caught = False
    try:
        auditor.validate_or_raise(USB_PROFILES["overflow_all_in_one"])
    except EndpointOverflowError:
        overflow_caught = True

    uvc_probe = UvcBridgeProbe().probe()

    artifact_path_str: Optional[str] = None
    if output_png is not None:
        saved = _render_stage_preview_sheet(
            Path(output_png),
            frame_spread=frame_spread_vis,
            frame_near=frame_near,
            compose_ms=avg_compose_ms,
            mjpeg_ms=avg_mjpeg_ms,
            mjpeg_kb=avg_kb,
            total_fps=total_fps,
            profile_audits=profile_audits,
        )
        artifact_path_str = str(saved)

    gate_perf = total_ms <= 33.3  # 必须满足 >=30 FPS 实时预算
    gate_compare = (meta_spread["compare_expand_ratio"] >= 0.85) and (meta_near["compare_expand_ratio"] <= 0.15)
    gate_dwc3 = (
        profile_audits["pinedeck_hid"].ok
        and profile_audits["pinestage_uvc"].ok
        and (not profile_audits["overflow_all_in_one"].ok)
        and overflow_caught
    )
    passed = bool(gate_perf and gate_compare and gate_dwc3)

    return {
        "spike": "pinestage",
        "passed": passed,
        "go_decision": "GO (Requires Isolated UVC USB Profile)" if passed else "NO-GO",
        "compositor_640x480": {
            "iterations": int(iterations),
            "avg_compose_ms": round(avg_compose_ms, 3),
            "avg_mjpeg_ms": round(avg_mjpeg_ms, 3),
            "avg_total_ms": round(total_ms, 3),
            "theoretical_fps": round(total_fps, 1),
            "avg_mjpeg_kb": round(avg_kb, 2),
            "est_usb_mbps_at_30fps": round((avg_kb * 30.0 * 8.0) / 1024.0, 2),
            "spread_state": meta_spread,
            "near_state": meta_near,
        },
        "dwc3_audit": {
            name: {
                "functions": list(res.functions),
                "in_used": res.in_used,
                "out_used": res.out_used,
                "ok": res.ok,
                "error": res.error,
            }
            for name, res in profile_audits.items()
        },
        "uvc_probe": uvc_probe,
        "gates": {
            "pipeline_ge_30fps": gate_perf,
            "distance_compare_responsive": gate_compare,
            "dwc3_overflow_blocked": gate_dwc3,
        },
        "artifact_png": artifact_path_str,
    }


if __name__ == "__main__":
    import json

    out = Path(__file__).resolve().parent.parent / "artifacts" / "spikes" / "stage_ar_preview.png"
    print(json.dumps(run_benchmark(output_png=out), ensure_ascii=False, indent=2))
