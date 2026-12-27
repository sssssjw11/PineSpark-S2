"""LX04 / PC 伴侣轻量 HTTP 桥接客户端。

核查事实：
- 工作区现有 LX04 脚本采用 Dropbear SSH + 文件协议（未暴露常驻 LX04 HTTP API），
  本模块绝不修改任何 LX04 脚本；
- 当显式配置 `PINESPARK_LX04_URL` 或传入 `base_url` 时，通过 HTTP POST 推送事件/TTS/动作；
- 未配置或离线时自动静默降级至有界内存队列，绝不阻塞板端实时视觉主循环；
- 若显式启用 `notify_local_tool_server=True`，也可兼容转发到板端既有
  `http://127.0.0.1:18781/tools/notify_devices`（只读调用，不改动 pinea-one）。
"""

from __future__ import annotations

import json
import time
import urllib.error
import urllib.request
from collections import deque
from dataclasses import dataclass
from typing import Any, Callable, Deque, Dict, Optional
from urllib.parse import urlsplit
from urllib.request import Request

from .config import LOCAL_TOOL_SERVER_URL, RuntimeConfig


def _validate_http_url(url: str) -> str:
    cleaned = (url or "").strip().rstrip("/")
    if not cleaned:
        return ""
    parts = urlsplit(cleaned)
    if parts.scheme not in ("http", "https") or not parts.netloc:
        raise ValueError(f"LX04 桥接地址必须是合法 http/https URL，收到 {url!r}")
    return cleaned


LOCAL_TOOL_MAX_BYTES = 15000


@dataclass(frozen=True)
class BridgeEvent:
    ts: float
    endpoint: str
    payload: Dict[str, Any]
    target: str = "remote"  # "remote" | "local"


class Lx04BridgeClient:
    """带节流、有界队列与断网静默降级的跨设备 HTTP 桥接客户端。"""

    def __init__(
        self,
        base_url: str = "",
        *,
        token: str = "",
        timeout_sec: float = 2.0,
        min_interval_sec: float = 0.25,
        max_queue: int = 64,
        dry_run: bool = False,
        notify_local_tool_server: bool = False,
        local_tool_server_url: str = LOCAL_TOOL_SERVER_URL,
        opener: Optional[Callable[..., Any]] = None,
        clock: Callable[[], float] = time.monotonic,
    ) -> None:
        self.base_url = _validate_http_url(base_url)
        self.token = (token or "").strip()
        self.timeout_sec = max(0.2, float(timeout_sec))
        self.min_interval_sec = max(0.0, float(min_interval_sec))
        self.dry_run = bool(dry_run)
        self.notify_local_tool_server = bool(notify_local_tool_server)
        self.local_tool_server_url = _validate_http_url(local_tool_server_url)
        self._opener = urllib.request.urlopen if opener is None else opener
        self._clock = clock
        self._last_sent_at: float = -1e9
        self._queue: Deque[BridgeEvent] = deque(maxlen=max(1, int(max_queue)))
        self.sent_count = 0
        self.dropped_count = 0
        self.error_count = 0

    @classmethod
    def from_config(cls, config: RuntimeConfig, **kwargs: Any) -> "Lx04BridgeClient":
        base = kwargs.pop("base_url", None)
        if base is None:
            base = config.lx04_bridge_url or ""
        return cls(
            base_url=base,
            token=kwargs.pop("token", config.hub_token),
            notify_local_tool_server=kwargs.pop("notify_local_tool_server", config.notify_local_tool_server),
            local_tool_server_url=kwargs.pop("local_tool_server_url", config.local_tool_server_url),
            **kwargs,
        )

    @property
    def enabled(self) -> bool:
        return bool(self.base_url) or self.notify_local_tool_server

    @property
    def pending_count(self) -> int:
        return len(self._queue)

    def pending_events(self) -> list[BridgeEvent]:
        return list(self._queue)

    def _headers(self) -> Dict[str, str]:
        headers = {"Content-Type": "application/json"}
        if self.token:
            headers["Authorization"] = f"Bearer {self.token}"
        return headers

    def _post_json(self, full_url: str, payload: Dict[str, Any]) -> bool:
        data = json.dumps(payload, ensure_ascii=False).encode("utf-8")
        req = Request(full_url, data=data, method="POST", headers=self._headers())
        try:
            with self._opener(req, timeout=self.timeout_sec) as resp:
                status = int(getattr(resp, "status", 200))
                if not (200 <= status < 300):
                    return False
                try:
                    raw = resp.read(4096)
                    if raw:
                        parsed = json.loads(raw.decode("utf-8"))
                        if isinstance(parsed, dict) and parsed.get("ok") is False:
                            return False
                except (ValueError, TypeError, OSError):
                    pass
                return True
        except (urllib.error.URLError, TimeoutError, OSError):
            self.error_count += 1
            return False

    def _build_local_notify_payload(self, endpoint: str, payload: Dict[str, Any]) -> Dict[str, Any]:
        """对齐板端 `tool_server.py` `/tools/notify_devices` 真实契约（上限 16384B）。

        字段：`{"title": str, "message": str, "priority": str}`，禁带 `Origin`/`Transfer-Encoding`。
        """
        app_tag = str(payload.get("app") or "PineSpark-S2").strip() or "PineSpark-S2"
        title = f"{app_tag} 提醒"
        raw_msg = str(
            payload.get("text")
            or (f"{payload.get('event')}: {json.dumps(payload.get('data') or {}, ensure_ascii=False)}" if payload.get("event") else "")
            or (f"{payload.get('action')}: {json.dumps(payload.get('params') or {}, ensure_ascii=False)}" if payload.get("action") else "")
            or endpoint
        ).strip()
        priority = str(payload.get("priority") or "default").strip() or "default"
        body = {"title": title[:64], "message": raw_msg, "priority": priority[:24]}
        # 确保序列化 UTF-8 字节严格低于 tool_server.py 的 16384 字节限制
        while len(json.dumps(body, ensure_ascii=False).encode("utf-8")) > LOCAL_TOOL_MAX_BYTES and len(body["message"]) > 16:
            body["message"] = body["message"][: max(16, int(len(body["message"]) * 0.7))] + "…"
        return body

    def _enqueue(self, endpoint: str, payload: Dict[str, Any], *, target: str = "remote") -> None:
        if len(self._queue) == self._queue.maxlen:
            self.dropped_count += 1
        self._queue.append(BridgeEvent(ts=self._clock(), endpoint=endpoint, payload=payload, target=target))

    def _dispatch(self, endpoint: str, payload: Dict[str, Any], *, force: bool = False) -> bool:
        now = self._clock()
        default_target = "remote" if self.base_url else "local"
        if not force and (now - self._last_sent_at) < self.min_interval_sec:
            self._enqueue(endpoint, payload, target=default_target)
            return False

        if self.dry_run or not self.enabled:
            self._enqueue(endpoint, payload, target=default_target)
            self._last_sent_at = now
            return False

        remote_ok = False
        local_ok = False
        if self.base_url:
            remote_ok = self._post_json(f"{self.base_url}{endpoint}", payload)
            if not remote_ok:
                self._enqueue(endpoint, payload, target="remote")
        if self.notify_local_tool_server and self.local_tool_server_url:
            local_body = self._build_local_notify_payload(endpoint, payload)
            local_ok = self._post_json(f"{self.local_tool_server_url}/tools/notify_devices", local_body)
            if not local_ok:
                self._enqueue("/tools/notify_devices", local_body, target="local")

        if remote_ok or local_ok:
            self._last_sent_at = now
            self.sent_count += 1
            return True
        return False

    def health(self) -> bool:
        if self.dry_run or not self.base_url:
            return False
        req = Request(f"{self.base_url}/health", method="GET", headers=self._headers())
        try:
            with self._opener(req, timeout=self.timeout_sec) as resp:
                return 200 <= int(getattr(resp, "status", 200)) < 300
        except (urllib.error.URLError, TimeoutError, OSError):
            self.error_count += 1
            return False

    def send_event(self, app_id: str, event_type: str, payload: Optional[Dict[str, Any]] = None, *, force: bool = False) -> bool:
        body = {
            "app": str(app_id),
            "event": str(event_type),
            "data": dict(payload or {}),
            "ts": round(time.time(), 3),
        }
        return self._dispatch("/api/event", body, force=force)

    def send_tts(self, text: str, *, priority: str = "normal", force: bool = False) -> bool:
        if not text or not text.strip():
            return False
        body = {
            "text": text.strip(),
            "priority": priority,
            "ts": round(time.time(), 3),
        }
        return self._dispatch("/api/tts", body, force=force)

    def send_action(self, action_name: str, params: Optional[Dict[str, Any]] = None, *, force: bool = False) -> bool:
        body = {
            "action": str(action_name),
            "params": dict(params or {}),
            "ts": round(time.time(), 3),
        }
        return self._dispatch("/api/action", body, force=force)

    def flush(self, *, max_items: int = 8) -> int:
        """尝试重放队列中积压事件（断网恢复后使用，同时支持 remote 与 local 通道）。"""
        if self.dry_run or not self.enabled:
            return 0
        sent = 0
        attempts = min(len(self._queue), max(1, int(max_items)))
        for _ in range(attempts):
            item = self._queue[0]
            if item.target == "local":
                if not (self.notify_local_tool_server and self.local_tool_server_url):
                    break
                if item.endpoint == "/tools/notify_devices":
                    ok = self._post_json(f"{self.local_tool_server_url}/tools/notify_devices", item.payload)
                else:
                    local_body = self._build_local_notify_payload(item.endpoint, item.payload)
                    ok = self._post_json(f"{self.local_tool_server_url}/tools/notify_devices", local_body)
            else:
                if not self.base_url:
                    break
                ok = self._post_json(f"{self.base_url}{item.endpoint}", item.payload)
            if ok:
                self._queue.popleft()
                self.sent_count += 1
                sent += 1
            else:
                break
        return sent
