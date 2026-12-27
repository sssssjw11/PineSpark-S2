"""PineLink 跨端安全确认门控与 IMU 甩机物理急停状态机。

核心原则：
1. 高危动作（付款码、拨号、转发短信、新增联系人）或参数包含资金/敏感关键词时，
   一律强制升级为 `risk_level="high"` + `requires_confirm=True`，不可被大模型输出绕过。
2. 处于 `CONFIRM_REQUIRED` 状态时，除非收到显式 `confirmed=True`，否则绝不触发执行。
3. IMU 剧烈甩动立即触发急停：终止队列、调用双引擎 `emergency_stop_home()`（BACK+HOME / ESC+GUI+H），
   并回调 `fill_light_fn` 短闪 B25 补光灯给予物理反馈。
"""

from __future__ import annotations

import threading
import time
from dataclasses import dataclass, field, replace
from enum import Enum
from typing import Any, Callable, Dict, List, Optional, Tuple

from pinecore.hardware import ShakeDetector

if __package__:
    from .hid_engine import DualPhoneTransport
    from .voice_planner import PhoneActionPlan, PhoneActionStep
else:  # pragma: no cover - MaixApp 独立脚本启动路径
    from hid_engine import DualPhoneTransport  # type: ignore
    from voice_planner import PhoneActionPlan, PhoneActionStep  # type: ignore

HIGH_RISK_ACTIONS = frozenset({"open_payment", "dial_phone", "send_sms", "insert_contact"})
SENSITIVE_KEYWORDS = ("付款", "支付", "转账", "密码", "验证码", "银行卡", "删除", "格式化", "汇款")


class LinkState(str, Enum):
    """PineLink 跨端流转状态机。"""

    IDLE = "idle"
    PLANNING = "planning"
    REVIEW = "review"
    CONFIRM_REQUIRED = "confirm_required"
    EXECUTING = "executing"
    DONE = "done"
    ABORTED = "aborted"
    ERROR = "error"


def _step_has_sensitive_text(step: PhoneActionStep) -> bool:
    blobs: List[str] = [step.label]
    for k, v in (step.params or {}).items():
        blobs.append(str(k))
        blobs.append(str(v))
    merged = " ".join(blobs)
    return any(kw in merged for kw in SENSITIVE_KEYWORDS)


def audit_step(step: PhoneActionStep) -> PhoneActionStep:
    """不可绕过的确定性风险审计：高危动作或敏感词一律强制确认。"""
    if step.action in HIGH_RISK_ACTIONS or _step_has_sensitive_text(step):
        return replace(step, risk_level="high", requires_confirm=True)
    return step


@dataclass(frozen=True)
class LinkSnapshot:
    """供 UI 与 O5 HTTP Tool 线程安全读取的不可变快照。"""

    state: LinkState
    engine_mode: str
    engine_label: str
    engine_tone: str
    ble_detail: str
    usb_attached: bool
    dry_run: bool
    title: str
    detected_object: str
    summary: str
    steps: Tuple[PhoneActionStep, ...]
    needs_confirm: bool
    is_demo: bool
    source: str
    status_message: str
    rejected_count: int = 0
    executed_count: int = 0
    audit_events: Tuple[str, ...] = field(default_factory=tuple)


class SafetyGuard:
    """线程安全的 PineLink 审单门控与物理急停控制器。"""

    def __init__(
        self,
        transport: DualPhoneTransport,
        *,
        dry_run: bool = False,
        fill_light_fn: Optional[Callable[[], Any]] = None,
        shake_detector: Optional[ShakeDetector] = None,
    ) -> None:
        self.transport = transport
        self.dry_run = bool(dry_run)
        self._fill_light_fn = fill_light_fn
        self._shake = shake_detector or ShakeDetector()
        self._lock = threading.RLock()

        self._state = LinkState.IDLE
        self._plan: Optional[PhoneActionPlan] = None
        self._status_message = "对准实物或点剧本开始跨端控机"
        self._executed_count = 0
        self._abort_flag = threading.Event()
        self._audit_events: List[str] = []

    def _log(self, msg: str) -> None:
        ts = time.strftime("%H:%M:%S")
        self._audit_events.append(f"{ts} {msg}")
        if len(self._audit_events) > 20:
            self._audit_events = self._audit_events[-20:]

    @property
    def state(self) -> LinkState:
        with self._lock:
            return self._state

    @property
    def plan(self) -> Optional[PhoneActionPlan]:
        with self._lock:
            return self._plan

    def begin_planning(self, message: str = "正在分析实物与意图…") -> None:
        with self._lock:
            self._abort_flag.clear()
            self._state = LinkState.PLANNING
            self._status_message = message

    def set_error(self, message: str) -> None:
        with self._lock:
            self._state = LinkState.ERROR
            self._status_message = str(message or "执行异常")[:48]
            self._log(f"ERR {self._status_message}")

    def submit_plan(self, plan: PhoneActionPlan) -> LinkSnapshot:
        """审计动作列表并装入待执行计划；存在高危步骤时进入 `CONFIRM_REQUIRED`。"""
        audited_steps = tuple(audit_step(s) for s in plan.steps)
        needs_confirm = any(s.requires_confirm for s in audited_steps)
        audited_plan = replace(plan, steps=audited_steps)

        with self._lock:
            self._abort_flag.clear()
            self._plan = audited_plan
            self._executed_count = 0
            self._state = LinkState.CONFIRM_REQUIRED if needs_confirm else LinkState.REVIEW
            if needs_confirm:
                self._status_message = "含高危动作，请核对后二次确认"
            else:
                self._status_message = "计划已就绪，点击执行或按 [Fn]"
            rej_note = f" (拦{len(audited_plan.rejected_actions)})" if audited_plan.rejected_actions else ""
            self._log(f"PLAN {audited_plan.intent_name}{rej_note}")
        return self.snapshot()

    def execute(self, *, confirmed: bool = False, force_dry_run: bool = False) -> Dict[str, Any]:
        """受控执行当前计划；高危步骤未收到显式 `confirmed=True` 坚决拦截。"""
        with self._lock:
            plan = self._plan
            if plan is None or not plan.steps:
                return {"ok": False, "error": "no_active_plan", "message": "暂无待执行计划"}
            needs_confirm = any(s.requires_confirm for s in plan.steps)
            if needs_confirm and confirmed is not True:
                self._state = LinkState.CONFIRM_REQUIRED
                self._status_message = "高危操作未获确认，已拦截"
                self._log("BLOCK unconfirmed_high_risk")
                return {
                    "ok": False,
                    "awaiting_confirmation": True,
                    "error": "confirmation_required",
                    "message": self._status_message,
                }
            self._abort_flag.clear()
            self._state = LinkState.EXECUTING
            self._executed_count = 0
            steps = list(plan.steps)
            self._status_message = "正在跨端执行…"

        results: List[Dict[str, Any]] = []
        eff_dry = force_dry_run or self.dry_run
        for step in steps:
            if self._abort_flag.is_set():
                return {
                    "ok": False,
                    "aborted": True,
                    "results": results,
                    "message": "执行中途已急停",
                }
            res = self.transport.execute_step(step, force_dry_run=eff_dry)
            results.append(res)
            with self._lock:
                self._executed_count = len(results)
            if not res.get("ok"):
                hint = str(res.get("degraded_hint") or res.get("message") or "步骤失败")
                with self._lock:
                    self._state = LinkState.ERROR
                    self._status_message = hint[:48]
                    self._log(f"FAIL {step.action}")
                return {"ok": False, "results": results, "message": hint}

        with self._lock:
            if self._abort_flag.is_set():
                return {"ok": False, "aborted": True, "results": results, "message": "已急停"}
            self._state = LinkState.DONE
            last_msg = str(results[-1].get("message") or "跨端动作已完成") if results else "已完成"
            self._status_message = last_msg[:48]
            self._log(f"DONE {len(results)} step(s)")
        return {"ok": True, "results": results, "message": last_msg}

    def abort(self, *, reason: str = "user_abort") -> Dict[str, Any]:
        """立即触发双引擎物理急停（BACK+HOME / ESC+GUI+H）并反馈补光灯。"""
        self._abort_flag.set()
        stop_res = self.transport.emergency_stop_home()
        if self._fill_light_fn is not None:
            try:
                self._fill_light_fn()
            except Exception:
                pass
        with self._lock:
            self._state = LinkState.ABORTED
            self._status_message = str(stop_res.get("message") or "已急停并回到手机桌面")[:48]
            self._log(f"ABORT {reason}")
        return {
            "ok": True,
            "aborted": True,
            "reason": reason,
            "stop": stop_res,
            "message": self._status_message,
        }

    def feed_imu(self, acc: Tuple[float, float, float], gyro: Tuple[float, float, float], timestamp: float) -> bool:
        """喂入归一化 IMU 样本（acc 单位 g，gyro 单位 rad/s）；剧烈甩动触发急停。"""
        if self._shake.update(acc, gyro, timestamp):
            self.abort(reason="imu_shake_stop")
            return True
        return False

    def snapshot(self) -> LinkSnapshot:
        eng_lbl, eng_tone = self.transport.active_engine_label()
        with self._lock:
            plan = self._plan
            steps = plan.steps if plan is not None else ()
            needs_confirm = any(s.requires_confirm for s in steps)
            return LinkSnapshot(
                state=self._state,
                engine_mode=self.transport.mode,
                engine_label=eng_lbl,
                engine_tone=eng_tone,
                ble_detail=self.transport.ble_status.detail,
                usb_attached=self.transport.usb_attached(),
                dry_run=self.dry_run,
                title=plan.title if plan else "PineLink 待机就绪",
                detected_object=plan.detected_object if plan else "等待对准实物",
                summary=plan.summary if plan else "支持无线 ADB 主引擎 + 免驱 HID 备用",
                steps=steps,
                needs_confirm=needs_confirm,
                is_demo=bool(plan.is_demo) if plan else False,
                source=plan.source if plan else "idle",
                status_message=self._status_message,
                rejected_count=len(plan.rejected_actions) if plan else 0,
                executed_count=self._executed_count,
                audit_events=tuple(self._audit_events),
            )
