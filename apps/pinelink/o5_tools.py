"""PineLink 本地 O5 HTTP Tool Server（默认绑定 `127.0.0.1:18785`）。

暴露端点：
- `GET  /pinelink/status`          查询引擎模式、BLE/USB 状态、待审计划、云盘配额与审计日志
- `GET  /pinelink/skydrive`        查询 50 GB 随身 AI SkyDrive 配额与最近 10 条文件
- `POST /pinelink/vision_command`  提交 Base64 图像 + 语音意图（或 scenario/demo）生成审单计划
- `POST /pinelink/quick_action`    离线 <5ms 语音/动作快速路由，低危可按需直接执行
- `POST /pinelink/confirm`         显式 JSON bool `confirmed: true` 确认执行当前计划
- `POST /pinelink/abort`           立即急停并双通道发回桌面信号
- `POST /pinelink/sync_photos`     安全触发松果 50 GB 相册备份、回传或 `snap` 实拍入库
"""

from __future__ import annotations

import base64
import binascii
import hmac
import json
import threading
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from typing import Any, Callable, Dict, Optional, Tuple

if __package__:
    from .safety_guard import SafetyGuard
    from .voice_planner import PhoneActionStep, VoiceVisionPlanner, build_demo_plan, plan_offline
else:  # pragma: no cover - MaixApp 独立脚本启动路径
    from safety_guard import SafetyGuard  # type: ignore
    from voice_planner import PhoneActionStep, VoiceVisionPlanner, build_demo_plan, plan_offline  # type: ignore

DEFAULT_HOST = "127.0.0.1"
DEFAULT_PORT = 18785
MAX_REQUEST_BODY_BYTES = 6 * 1024 * 1024


def _parse_strict_bool(value: Any, field_name: str, *, allow_string: bool = True) -> bool:
    """严格布尔解析：严禁 Python `bool("false") == True` 的越权漏洞。"""
    if isinstance(value, bool):
        return value
    if allow_string and isinstance(value, str):
        low = value.strip().lower()
        if low in ("true", "1", "yes"):
            return True
        if low in ("false", "0", "no"):
            return False
    raise ValueError(f"invalid_bool:{field_name}")


def _snapshot_to_dict(guard: SafetyGuard) -> Dict[str, Any]:
    snap = guard.snapshot()
    return {
        "state": snap.state.value,
        "engine_mode": snap.engine_mode,
        "engine_label": snap.engine_label,
        "engine_tone": snap.engine_tone,
        "ble_detail": snap.ble_detail,
        "usb_attached": snap.usb_attached,
        "dry_run": snap.dry_run,
        "title": snap.title,
        "detected_object": snap.detected_object,
        "summary": snap.summary,
        "needs_confirm": snap.needs_confirm,
        "is_demo": snap.is_demo,
        "source": snap.source,
        "status_message": snap.status_message,
        "rejected_count": snap.rejected_count,
        "executed_count": snap.executed_count,
        "steps": [
            {
                "action": s.action,
                "label": s.label,
                "params": s.params,
                "preferred_engine": s.preferred_engine,
                "risk_level": s.risk_level,
                "requires_confirm": s.requires_confirm,
            }
            for s in snap.steps
        ],
        "audit_events": list(snap.audit_events),
    }


def _make_handler(
    guard: SafetyGuard,
    planner: VoiceVisionPlanner,
    *,
    capture_jpeg_fn: Optional[Callable[[], Optional[bytes]]] = None,
    auth_token: str = "",
    plan_lock: Optional[threading.Lock] = None,
    vault: Any = None,
    skydrive_url_fn: Optional[Callable[[], str]] = None,
):
    token = (auth_token or "").strip()
    eff_lock = plan_lock if plan_lock is not None else threading.Lock()
    post_paths = (
        "/pinelink/vision_command",
        "/pinelink/quick_action",
        "/pinelink/confirm",
        "/pinelink/abort",
        "/pinelink/sync_photos",
    )

    class PineLinkRequestHandler(BaseHTTPRequestHandler):
        protocol_version = "HTTP/1.1"

        def log_message(self, format: str, *args: Any) -> None:  # noqa: A002
            return

        def _send_json(self, code: int, body: Dict[str, Any]) -> None:
            raw = json.dumps(body, ensure_ascii=False).encode("utf-8")
            self.send_response(code)
            self.send_header("Content-Type", "application/json; charset=utf-8")
            self.send_header("Content-Length", str(len(raw)))
            self.send_header("Cache-Control", "no-store")
            self.end_headers()
            self.wfile.write(raw)

        def _check_auth(self) -> bool:
            if not token:
                return True
            hdr = (self.headers.get("Authorization") or "").strip()
            expected = f"Bearer {token}"
            return hmac.compare_digest(hdr.encode("utf-8"), expected.encode("utf-8"))

        def _read_json_body(self) -> Tuple[Optional[Dict[str, Any]], Optional[Tuple[int, str]]]:
            raw_len = self.headers.get("Content-Length")
            if raw_len is None or raw_len == "":
                return {}, None
            try:
                length = int(raw_len)
            except ValueError:
                return None, (400, "invalid_content_length")
            if length < 0 or length > MAX_REQUEST_BODY_BYTES:
                return None, (413, "payload_too_large")
            if length == 0:
                return {}, None
            data = self.rfile.read(length)
            try:
                parsed = json.loads(data.decode("utf-8"))
            except (UnicodeDecodeError, ValueError):
                return None, (400, "invalid_json")
            if not isinstance(parsed, dict):
                return None, (400, "json_object_required")
            return parsed, None

        def do_GET(self) -> None:  # noqa: N802
            if not self._check_auth():
                self._send_json(401, {"ok": False, "error": "unauthorized"})
                return
            path = self.path.split("?", 1)[0]
            if path == "/pinelink/status":
                extra: Dict[str, Any] = {}
                if skydrive_url_fn is not None:
                    extra["skydrive_url"] = skydrive_url_fn()
                if vault is not None:
                    q = vault.get_quota()
                    extra["disk_free_gb"] = q.get("free_gb")
                    extra["vault_count"] = q.get("item_count")
                self._send_json(200, {"ok": True, **_snapshot_to_dict(guard), **extra})
                return
            if path == "/pinelink/skydrive":
                if vault is None:
                    self._send_json(503, {"ok": False, "error": "skydrive_unavailable"})
                    return
                items = [it.to_dict() for it in vault.list_items(limit=10)]
                self._send_json(
                    200,
                    {
                        "ok": True,
                        "skydrive_url": skydrive_url_fn() if skydrive_url_fn is not None else "",
                        "quota": vault.get_quota(),
                        "items": items,
                    },
                )
                return
            if path in post_paths:
                self._send_json(405, {"ok": False, "error": "method_not_allowed"})
                return
            self._send_json(404, {"ok": False, "error": "not_found"})

        def do_POST(self) -> None:  # noqa: N802
            if not self._check_auth():
                self._send_json(401, {"ok": False, "error": "unauthorized"})
                return
            path = self.path.split("?", 1)[0]
            if path == "/pinelink/status":
                self._send_json(405, {"ok": False, "error": "method_not_allowed"})
                return
            payload, err = self._read_json_body()
            if err is not None:
                self._send_json(err[0], {"ok": False, "error": err[1]})
                return
            assert payload is not None

            try:
                if path == "/pinelink/vision_command":
                    self._handle_vision(payload)
                    return
                if path == "/pinelink/quick_action":
                    self._handle_quick(payload)
                    return
                if path == "/pinelink/confirm":
                    self._handle_confirm(payload)
                    return
                if path == "/pinelink/abort":
                    self._handle_abort(payload)
                    return
                if path == "/pinelink/sync_photos":
                    self._handle_sync_photos(payload)
                    return
                self._send_json(404, {"ok": False, "error": "not_found"})
            except Exception as exc:
                self._send_json(500, {"ok": False, "error": f"internal_error:{type(exc).__name__}"})

        def _handle_vision(self, payload: Dict[str, Any]) -> None:
            utterance = str(payload.get("utterance") or payload.get("text") or "").strip()
            scenario = str(payload.get("scenario") or "pickup").strip().lower()
            try:
                use_demo = _parse_strict_bool(payload.get("demo", False), "demo") if "demo" in payload else False
            except ValueError as exc:
                self._send_json(400, {"ok": False, "error": str(exc)})
                return

            if not eff_lock.acquire(blocking=False):
                self._send_json(409, {"ok": False, "error": "planner_busy", "snapshot": _snapshot_to_dict(guard)})
                return
            try:
                jpeg_bytes: Optional[bytes] = None
                if not use_demo:
                    b64 = payload.get("image_base64")
                    if isinstance(b64, str) and b64.strip():
                        clean = b64.split(",", 1)[1] if b64.startswith("data:") and "," in b64 else b64
                        clean = "".join(clean.split())
                        try:
                            jpeg_bytes = base64.b64decode(clean, validate=True)
                        except binascii.Error:
                            self._send_json(400, {"ok": False, "error": "invalid_image_base64"})
                            return
                    elif capture_jpeg_fn is not None:
                        jpeg_bytes = capture_jpeg_fn()

                guard.begin_planning()
                if use_demo:
                    plan = build_demo_plan(scenario)
                else:
                    plan = planner.plan_from_vision(jpeg_bytes, utterance=utterance, scenario_fallback=scenario)
                guard.submit_plan(plan)
                self._send_json(200, {"ok": True, **_snapshot_to_dict(guard)})
            finally:
                eff_lock.release()

        def _handle_quick(self, payload: Dict[str, Any]) -> None:
            utterance = str(payload.get("utterance") or payload.get("text") or "").strip()
            if not utterance:
                self._send_json(400, {"ok": False, "error": "missing_utterance"})
                return
            try:
                auto_exec = _parse_strict_bool(payload.get("execute", False), "execute") if "execute" in payload else False
            except ValueError as exc:
                self._send_json(400, {"ok": False, "error": str(exc)})
                return

            plan = plan_offline(utterance)
            snap = guard.submit_plan(plan)
            if auto_exec and not snap.needs_confirm:
                exec_res = guard.execute(confirmed=False)
                self._send_json(200, {**exec_res, "snapshot": _snapshot_to_dict(guard)})
                return
            self._send_json(200, {"ok": True, "awaiting_confirmation": snap.needs_confirm, **_snapshot_to_dict(guard)})

        def _handle_confirm(self, payload: Dict[str, Any]) -> None:
            # 强制要求 JSON 布尔类型（拒绝 "false" / 1 绕过）
            if "confirmed" not in payload:
                self._send_json(400, {"ok": False, "error": "missing_confirmed"})
                return
            try:
                confirmed = _parse_strict_bool(payload.get("confirmed"), "confirmed", allow_string=False)
                force_dry = _parse_strict_bool(payload.get("dry_run", False), "dry_run") if "dry_run" in payload else False
            except ValueError as exc:
                self._send_json(400, {"ok": False, "error": str(exc)})
                return
            res = guard.execute(confirmed=confirmed, force_dry_run=force_dry)
            code = 200 if res.get("ok") else (409 if res.get("awaiting_confirmation") else 400)
            self._send_json(code, {**res, "snapshot": _snapshot_to_dict(guard)})

        def _handle_abort(self, payload: Dict[str, Any]) -> None:
            reason = str(payload.get("reason") or "o5_http_abort")[:64]
            res = guard.abort(reason=reason)
            self._send_json(200, {**res, "snapshot": _snapshot_to_dict(guard)})

        def _handle_sync_photos(self, payload: Dict[str, Any]) -> None:
            direction = str(payload.get("direction") or "backup").strip().lower()
            if direction == "snap":
                if vault is None or capture_jpeg_fn is None:
                    self._send_json(503, {"ok": False, "error": "capture_unavailable"})
                    return
                jpg = capture_jpeg_fn()
                if not jpg:
                    self._send_json(503, {"ok": False, "error": "no_camera_frame"})
                    return
                item = vault.save_camera_capture(jpg, note="O5 语音实拍入库")
                self._send_json(200, {"ok": True, "item": item.to_dict(), "snapshot": _snapshot_to_dict(guard)})
                return
            if direction == "push":
                local_path = str(payload.get("local_path") or "").strip()
                if not local_path:
                    self._send_json(400, {"ok": False, "error": "missing_local_path"})
                    return
                step = PhoneActionStep("push_photo", "推送照片至手机", {"local_path": local_path}, preferred_engine="adb")
            elif direction == "backup":
                limit_raw = payload.get("limit", 5)
                try:
                    limit = max(1, min(30, int(limit_raw)))
                except (TypeError, ValueError):
                    self._send_json(400, {"ok": False, "error": "invalid_limit"})
                    return
                step = PhoneActionStep("backup_photos", f"备份最近 {limit} 张照片", {"limit": limit}, preferred_engine="adb")
            else:
                self._send_json(400, {"ok": False, "error": f"invalid_direction:{direction}"})
                return

            res = guard.transport.execute_step(step)
            self._send_json(200 if res.get("ok") else 400, {**res, "snapshot": _snapshot_to_dict(guard)})

    return PineLinkRequestHandler


class LinkO5Server:
    """可嵌入 PineLink 主进程的后台 HTTP Tool Server。"""

    def __init__(self, httpd: ThreadingHTTPServer) -> None:
        self._httpd = httpd
        self._thread: Optional[threading.Thread] = None

    @property
    def host(self) -> str:
        return str(self._httpd.server_address[0])

    @property
    def port(self) -> int:
        return int(self._httpd.server_address[1])

    @property
    def base_url(self) -> str:
        return f"http://{self.host}:{self.port}"

    def start(self) -> None:
        if self._thread is not None and self._thread.is_alive():
            return
        self._thread = threading.Thread(target=self._httpd.serve_forever, daemon=True, name="pinelink-o5-http")
        self._thread.start()

    def stop(self) -> None:
        try:
            self._httpd.shutdown()
        finally:
            self._httpd.server_close()
            if self._thread is not None:
                self._thread.join(timeout=2.0)
                self._thread = None

    def __enter__(self) -> "LinkO5Server":
        self.start()
        return self

    def __exit__(self, exc_type: Any, exc: Any, tb: Any) -> None:
        self.stop()


def create_link_o5_server(
    guard: SafetyGuard,
    planner: Optional[VoiceVisionPlanner] = None,
    *,
    host: str = DEFAULT_HOST,
    port: int = DEFAULT_PORT,
    capture_jpeg_fn: Optional[Callable[[], Optional[bytes]]] = None,
    auth_token: str = "",
    plan_lock: Optional[threading.Lock] = None,
    vault: Any = None,
    skydrive_url_fn: Optional[Callable[[], str]] = None,
) -> LinkO5Server:
    eff_planner = planner or VoiceVisionPlanner(None)
    handler = _make_handler(
        guard,
        eff_planner,
        capture_jpeg_fn=capture_jpeg_fn,
        auth_token=auth_token,
        plan_lock=plan_lock,
        vault=vault,
        skydrive_url_fn=skydrive_url_fn,
    )
    httpd = ThreadingHTTPServer((host, int(port)), handler)
    httpd.daemon_threads = True
    return LinkO5Server(httpd)
