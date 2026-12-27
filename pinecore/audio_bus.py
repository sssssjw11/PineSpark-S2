"""单进程独占声卡（card 0 Subdevices: 1/1）的分时音频状态机。

关键约束：
- 离线态（`OFFLINE_SONAR` / `OFFLINE_TTS`）与在线 O5 态（`ONLINE_O5`）绝不能同时打开声卡；
- 切换到互斥模式前必须调用上一个持有者的 `on_yield` 回调显式释放资源；
- 使用 `OFFLINE_TTS`（如 `melotts-zh.mud`）时自动通过 `AiIspGuard` 关闭并在退出时恢复 `ai_isp`。
"""

from __future__ import annotations

import threading
import time
from contextlib import contextmanager
from dataclasses import dataclass, field
from enum import Enum
from pathlib import Path
from typing import Any, Callable, Dict, Iterator, List, Optional

from .hardware import AiIspGuard, HAS_MAIX


class AudioMode(str, Enum):
    IDLE = "idle"
    OFFLINE_SONAR = "offline_sonar"
    OFFLINE_TTS = "offline_tts"
    ONLINE_O5 = "online_o5"
    RECORDING = "recording"


class AudioConflictError(RuntimeError):
    """声卡已被其他不可抢占的持有者占用时抛出。"""


@dataclass(frozen=True)
class AudioLeaseEvent:
    ts: float
    from_mode: AudioMode
    to_mode: AudioMode
    owner: str
    reason: str


@dataclass
class _ActiveLease:
    mode: AudioMode
    owner: str
    acquired_at: float
    on_yield: Optional[Callable[[], None]] = None
    ai_isp_guard: Optional[AiIspGuard] = None


class AudioBus:
    """线程安全的声卡独占调度总线。"""

    def __init__(
        self,
        *,
        settle_sec: float = 0.05,
        ai_isp_guard_factory: Callable[[], AiIspGuard] = AiIspGuard,
        clock: Callable[[], float] = time.monotonic,
        sleep_fn: Callable[[float], None] = time.sleep,
        max_history: int = 32,
    ) -> None:
        self._lock = threading.RLock()
        self._settle_sec = max(0.0, float(settle_sec))
        self._ai_isp_guard_factory = ai_isp_guard_factory
        self._clock = clock
        self._sleep_fn = sleep_fn
        self._lease: Optional[_ActiveLease] = None
        self._max_history = max(4, int(max_history))
        self._history: List[AudioLeaseEvent] = []

    @property
    def mode(self) -> AudioMode:
        with self._lock:
            return AudioMode.IDLE if self._lease is None else self._lease.mode

    @property
    def owner(self) -> Optional[str]:
        with self._lock:
            return None if self._lease is None else self._lease.owner

    def history(self) -> List[AudioLeaseEvent]:
        with self._lock:
            return list(self._history)

    def status(self) -> Dict[str, Any]:
        with self._lock:
            return {
                "mode": self.mode.value,
                "owner": self.owner,
                "held_sec": round(self._clock() - self._lease.acquired_at, 3) if self._lease else 0.0,
                "events_count": len(self._history),
            }

    def _record(self, from_mode: AudioMode, to_mode: AudioMode, owner: str, reason: str) -> None:
        self._history.append(AudioLeaseEvent(self._clock(), from_mode, to_mode, owner, reason))
        if len(self._history) > self._max_history:
            self._history = self._history[-self._max_history :]

    def _teardown_locked(self, lease: _ActiveLease, *, to_mode: AudioMode, reason: str) -> None:
        # 先摘除 _lease 与 on_yield，防止回调内重入 release()/force_release() 导致无限递归
        if self._lease is lease:
            self._lease = None
        on_yield = lease.on_yield
        lease.on_yield = None
        guard = lease.ai_isp_guard
        lease.ai_isp_guard = None
        try:
            if on_yield is not None:
                on_yield()
        finally:
            if guard is not None:
                guard.exit()
            self._record(lease.mode, to_mode, lease.owner, reason)
            if self._settle_sec > 0:
                self._sleep_fn(self._settle_sec)

    def acquire(
        self,
        mode: AudioMode,
        owner: str,
        *,
        on_yield: Optional[Callable[[], None]] = None,
        allow_preempt: bool = False,
        disable_ai_isp: Optional[bool] = None,
    ) -> AudioMode:
        """获取声卡独占使用权。

        - 若传入 `AudioMode.IDLE`，抛出 ValueError；
        - 若当前已有他人持有且 `allow_preempt=False`，抛出 AudioConflictError；
        - 若 `allow_preempt=True`，先调用原持有者的 `on_yield` 并恢复 AI-ISP，等待 `settle_sec` 再切换；
        - `OFFLINE_TTS` 默认自动关闭 `ai_isp` 并在释放时恢复原值。
        """
        if mode == AudioMode.IDLE:
            raise ValueError("acquire 不能申请 IDLE 模式，请使用 release()")
        if not owner or not owner.strip():
            raise ValueError("owner 不能为空")
        clean_owner = owner.strip()

        with self._lock:
            prev_mode = AudioMode.IDLE
            if self._lease is not None:
                if self._lease.owner == clean_owner and self._lease.mode == mode:
                    self._lease.on_yield = on_yield
                    return mode
                prev_mode = self._lease.mode
                if self._lease.owner != clean_owner and not allow_preempt:
                    raise AudioConflictError(
                        f"声卡正由 {self._lease.owner} ({self._lease.mode.value}) 独占，"
                        f"{clean_owner} 无法直接切入 {mode.value}"
                    )
                self._teardown_locked(self._lease, to_mode=mode, reason=f"preempt_by:{clean_owner}")

            need_isp_guard = (mode == AudioMode.OFFLINE_TTS) if disable_ai_isp is None else bool(disable_ai_isp)
            guard: Optional[AiIspGuard] = None
            if need_isp_guard:
                guard = self._ai_isp_guard_factory()
                guard.enter()

            self._lease = _ActiveLease(
                mode=mode,
                owner=clean_owner,
                acquired_at=self._clock(),
                on_yield=on_yield,
                ai_isp_guard=guard,
            )
            self._record(prev_mode, mode, clean_owner, "acquire")
            return mode

    def release(self, owner: str) -> bool:
        """仅当当前持有者匹配 `owner` 时释放声卡，返回是否实际释放。"""
        clean_owner = (owner or "").strip()
        with self._lock:
            if self._lease is None:
                return False
            if self._lease.owner != clean_owner:
                return False
            self._teardown_locked(self._lease, to_mode=AudioMode.IDLE, reason="release")
            return True

    def force_release(self, reason: str = "force_release") -> bool:
        """异常恢复兜底：强制收回声卡租约并恢复 AI-ISP。"""
        with self._lock:
            if self._lease is None:
                return False
            self._teardown_locked(self._lease, to_mode=AudioMode.IDLE, reason=reason)
            return True

    @contextmanager
    def mode_guard(
        self,
        mode: AudioMode,
        owner: str,
        *,
        on_yield: Optional[Callable[[], None]] = None,
        allow_preempt: bool = False,
        disable_ai_isp: Optional[bool] = None,
    ) -> Iterator[AudioMode]:
        acquired = self.acquire(
            mode,
            owner,
            on_yield=on_yield,
            allow_preempt=allow_preempt,
            disable_ai_isp=disable_ai_isp,
        )
        try:
            yield acquired
        finally:
            self.release(owner)

    def play_wav(self, wav_path: str, *, owner: str = "player", volume: Optional[int] = None) -> None:
        """在板端独占打开 `maix.audio.Player` 播放 WAV 文件并及时释放。

        注：松果真机 MaixPy 4.12.6 的 `maix.audio.Player` 无 `stop()` 方法，
        真实停止/复位方法为 `reset(start=False)`。
        """
        target = Path(wav_path)
        if not target.is_file() or target.stat().st_size < 12:
            raise FileNotFoundError(f"WAV 文件不存在或为空: {wav_path}")
        if not HAS_MAIX:
            raise RuntimeError("当前环境缺少 maix 库，无法在 PC 播放板端音频")
        from maix import audio  # type: ignore

        player_ref: Dict[str, Any] = {"player": None}

        def _stop() -> None:
            p = player_ref.get("player")
            if p is None:
                return
            try:
                if hasattr(p, "reset"):
                    p.reset(False)
                elif hasattr(p, "stop"):
                    p.stop()
            except Exception:
                pass

        with self.mode_guard(AudioMode.OFFLINE_SONAR, owner, on_yield=_stop, allow_preempt=True):
            player = audio.Player(str(target), block=True)
            player_ref["player"] = player
            try:
                if volume is not None and hasattr(player, "volume"):
                    player.volume(max(0, min(100, int(volume))))
                player.play()
            finally:
                _stop()
                del player
                player_ref["player"] = None
