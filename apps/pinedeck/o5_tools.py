"""PineDeck Pro 本地 HTTP Tool Server（供 O5 全双工口头审单改字段后物理写入）。

暴露端点（默认绑定回环地址 `127.0.0.1:18782`，避开既有 `pinea-one` 18781 端口）：
- `GET  /pinedeck/status`          查询当前状态机、注入通道、待审摘要
- `POST /pinedeck/scan`            抓拍/接收 Base64 图片并提取进入 `REVIEW` 审单态
- `POST /pinedeck/edit_field`      口头改字段/启停或更新 KVM 命令/切换 Lumi 目标
- `POST /pinedeck/arm_and_inject`  显式 `confirmed=true` 后执行武装 + 物理注入（无确认仅武装）
- `POST /pinedeck/abort`           立即急停并按需发送 `Esc + Ctrl+Z` 撤销
"""

from __future__ import annotations

import base64
import binascii
import hmac
import json
import math
import threading
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from typing import Any, Callable, Dict, Optional, Tuple

if __package__:
    from .review_guard import ReviewGuard
    from .vision_extract import (
        DeckMode,
        KvmAuditReport,
        LumiTouchResult,
        TableExtractionResult,
        VisionExtractor,
    )
else:  # pragma: no cover - MaixApp 独立脚本启动路径
    from review_guard import ReviewGuard  # type: ignore
    from vision_extract import (  # type: ignore
        DeckMode,
        KvmAuditReport,
        LumiTouchResult,
        TableExtractionResult,
        VisionExtractor,
    )

DEFAULT_HOST = "127.0.0.1"
DEFAULT_PORT = 18782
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


def _parse_optional_dim(value: Any, field_name: str) -> Optional[float]:
    if value is None:
        return None
    if isinstance(value, bool):
        raise ValueError(f"invalid_dim:{field_name}")
    val = float(value)
    if not math.isfinite(val) or val <= 0.0:
        raise ValueError(f"invalid_dim:{field_name}")
    return val


def _serialize_result(result: Any) -> Optional[Dict[str, Any]]:
    if result is None:
        return None
    if isinstance(result, TableExtractionResult):
        return result.to_json_dict()
    if isinstance(result, KvmAuditReport):
        return result.to_dict()
    if isinstance(result, LumiTouchResult):
        return result.to_dict()
    return None


def _snapshot_to_dict(guard: ReviewGuard) -> Dict[str, Any]:
    snap = guard.snapshot()
    return {
        "state": snap.state.value,
        "mode": snap.mode.value,
        "mode_label": snap.mode.label,
        "title": snap.title,
        "summary_lines": snap.summary_lines,
        "channel_code": snap.channel_code,
        "channel_label": snap.channel_label,
        "ime_hint": snap.ime_hint,
        "ime_config": guard.ime_config.to_dict(),
        "usb_connected": snap.usb_connected,
        "dry_run": snap.dry_run,
        "armed": snap.armed,
        "is_demo": snap.is_demo,
        "blocked_count": snap.blocked_count,
        "status_message": snap.status_message,
        "result": _serialize_result(guard.result),
        "audit_events": snap.audit_events,
    }


def _make_handler(
    guard: ReviewGuard,
    extractor: VisionExtractor,
    *,
    capture_jpeg_fn: Optional[Callable[[], Optional[bytes]]] = None,
    auth_token: str = "",
    scan_lock: Optional[threading.Lock] = None,
):
    token = (auth_token or "").strip()
    eff_scan_lock = scan_lock if scan_lock is not None else threading.Lock()

    class PineDeckRequestHandler(BaseHTTPRequestHandler):
        protocol_version = "HTTP/1.1"

        def log_message(self, format: str, *args: Any) -> None:  # noqa: A002
            # 静音标准 HTTP 访问日志，防止刷屏或泄露参数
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
            length_raw = self.headers.get("Content-Length")
            if length_raw is None or length_raw == "":
                return {}, None
            try:
                length = int(length_raw)
            except ValueError:
                return None, (400, "invalid_content_length")
            if length < 0 or length > MAX_REQUEST_BODY_BYTES:
                return None, (413, "payload_too_large")
            if length == 0:
                return {}, None
            raw = self.rfile.read(length)
            try:
                parsed = json.loads(raw.decode("utf-8"))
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
            if path == "/pinedeck/status":
                self._send_json(200, {"ok": True, **_snapshot_to_dict(guard)})
                return
            if path in ("/pinedeck/scan", "/pinedeck/edit_field", "/pinedeck/arm_and_inject", "/pinedeck/abort"):
                self._send_json(405, {"ok": False, "error": "method_not_allowed"})
                return
            self._send_json(404, {"ok": False, "error": "not_found"})

        def do_POST(self) -> None:  # noqa: N802
            if not self._check_auth():
                self._send_json(401, {"ok": False, "error": "unauthorized"})
                return
            path = self.path.split("?", 1)[0]
            if path == "/pinedeck/status":
                self._send_json(405, {"ok": False, "error": "method_not_allowed"})
                return
            payload, err = self._read_json_body()
            if err is not None:
                code, msg = err
                self._send_json(code, {"ok": False, "error": msg})
                return
            assert payload is not None

            try:
                if path == "/pinedeck/scan":
                    self._handle_scan(payload)
                    return
                if path == "/pinedeck/edit_field":
                    self._handle_edit_field(payload)
                    return
                if path == "/pinedeck/arm_and_inject":
                    self._handle_arm_and_inject(payload)
                    return
                if path == "/pinedeck/abort":
                    self._handle_abort(payload)
                    return
                self._send_json(404, {"ok": False, "error": "not_found"})
            except Exception as exc:
                self._send_json(500, {"ok": False, "error": f"internal_error:{type(exc).__name__}"})

        def _handle_scan(self, payload: Dict[str, Any]) -> None:
            mode_raw = payload.get("mode")
            if mode_raw is not None:
                try:
                    target_mode = DeckMode(str(mode_raw).strip().lower())
                except ValueError:
                    self._send_json(400, {"ok": False, "error": f"invalid_mode:{mode_raw}"})
                    return
            else:
                target_mode = guard.mode

            try:
                use_demo = _parse_strict_bool(payload.get("demo", False), "demo") if "demo" in payload else False
                img_w = _parse_optional_dim(payload.get("image_width"), "image_width")
                img_h = _parse_optional_dim(payload.get("image_height"), "image_height")
            except (TypeError, ValueError) as exc:
                self._send_json(400, {"ok": False, "error": str(exc)})
                return

            if not eff_scan_lock.acquire(blocking=False):
                self._send_json(409, {"ok": False, "error": "scan_busy", "snapshot": _snapshot_to_dict(guard)})
                return
            try:
                jpeg_bytes: Optional[bytes] = None
                if not use_demo:
                    b64 = payload.get("image_base64")
                    if isinstance(b64, str) and b64.strip():
                        clean_b64 = b64.split(",", 1)[1] if b64.startswith("data:") and "," in b64 else b64
                        clean_b64 = "".join(clean_b64.split())
                        try:
                            jpeg_bytes = base64.b64decode(clean_b64, validate=True)
                        except binascii.Error:
                            self._send_json(400, {"ok": False, "error": "invalid_image_base64"})
                            return
                    elif capture_jpeg_fn is not None:
                        jpeg_bytes = capture_jpeg_fn()

                guard.begin_scan(target_mode)
                try:
                    if use_demo:
                        guard.load_demo(target_mode)
                    else:
                        result = extractor.extract(
                            jpeg_bytes,
                            target_mode,
                            use_demo_fallback=True,
                            image_width=img_w,
                            image_height=img_h,
                        )
                        guard.submit_result(result, mode=target_mode)
                except Exception as exc:
                    guard.set_error(f"识别失败: {type(exc).__name__}")
                    self._send_json(502, {"ok": False, "error": f"extract_failed:{type(exc).__name__}"})
                    return

                self._send_json(200, {"ok": True, **_snapshot_to_dict(guard)})
            finally:
                eff_scan_lock.release()

        def _handle_edit_field(self, payload: Dict[str, Any]) -> None:
            key = payload.get("key")
            if key is None:
                key = payload.get("index")
            if key is None or isinstance(key, bool) or (isinstance(key, str) and not key.strip()):
                self._send_json(400, {"ok": False, "error": "missing_key_or_index"})
                return
            if "value" not in payload:
                self._send_json(400, {"ok": False, "error": "missing_value"})
                return
            try:
                res = guard.edit_field(key, payload["value"])
            except (IndexError, ValueError, TypeError) as exc:
                self._send_json(400, {"ok": False, "error": str(exc)})
                return
            code = 200 if res.get("ok") else 400
            self._send_json(code, {**res, "snapshot": _snapshot_to_dict(guard)})

        def _handle_arm_and_inject(self, payload: Dict[str, Any]) -> None:
            # confirmed 必须严格是 JSON 布尔值（拒绝 "false" / 1 等隐式真值越权）
            try:
                confirmed = (
                    _parse_strict_bool(payload.get("confirmed", False), "confirmed", allow_string=False)
                    if "confirmed" in payload
                    else False
                )
                force_dry = (
                    _parse_strict_bool(payload.get("dry_run", False), "dry_run")
                    if "dry_run" in payload
                    else False
                )
                new_shift_ascii = (
                    _parse_strict_bool(payload["auto_shift_before_ascii"], "auto_shift_before_ascii")
                    if "auto_shift_before_ascii" in payload
                    else None
                )
                new_shift_unicode = (
                    _parse_strict_bool(payload["auto_shift_before_unicode"], "auto_shift_before_unicode")
                    if "auto_shift_before_unicode" in payload
                    else None
                )
            except ValueError as exc:
                self._send_json(400, {"ok": False, "error": str(exc)})
                return

            arm_res = guard.arm()
            if not arm_res.get("ok"):
                self._send_json(409, {**arm_res, "snapshot": _snapshot_to_dict(guard)})
                return
            if new_shift_ascii is not None:
                guard.ime_config.auto_shift_before_ascii = new_shift_ascii
            if new_shift_unicode is not None:
                guard.ime_config.auto_shift_before_unicode = new_shift_unicode
            if not confirmed:
                # 安全默认：未显式 confirmed=true 时仅武装，等待二次口头/物理按键确认
                self._send_json(
                    200,
                    {
                        "ok": True,
                        "injected": False,
                        "awaiting_confirmation": True,
                        "arm": arm_res,
                        "snapshot": _snapshot_to_dict(guard),
                    },
                )
                return
            inj_res = guard.inject(force_dry_run=force_dry)
            did_inject = bool(inj_res.get("frames_sent", 0) > 0)
            http_code = 200 if (inj_res.get("ok") or inj_res.get("aborted")) else 400
            self._send_json(http_code, {**inj_res, "injected": did_inject, "snapshot": _snapshot_to_dict(guard)})

        def _handle_abort(self, payload: Dict[str, Any]) -> None:
            raw_send_undo = payload.get("send_undo")
            try:
                send_undo = None if raw_send_undo is None else _parse_strict_bool(raw_send_undo, "send_undo")
            except ValueError as exc:
                self._send_json(400, {"ok": False, "error": str(exc)})
                return
            reason = str(payload.get("reason") or "o5_http_abort")[:64]
            res = guard.abort(send_undo=send_undo, reason=reason)
            self._send_json(200, {**res, "snapshot": _snapshot_to_dict(guard)})

    return PineDeckRequestHandler


class O5ToolServer:
    """可嵌入 PineDeck 主进程后台线程的轻量 HTTP Tool Server。"""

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
        self._thread = threading.Thread(target=self._httpd.serve_forever, daemon=True, name="pinedeck-o5-http")
        self._thread.start()

    def stop(self) -> None:
        try:
            self._httpd.shutdown()
        finally:
            self._httpd.server_close()
            if self._thread is not None:
                self._thread.join(timeout=2.0)
                self._thread = None

    def __enter__(self) -> "O5ToolServer":
        self.start()
        return self

    def __exit__(self, exc_type: Any, exc: Any, tb: Any) -> None:
        self.stop()


def create_o5_server(
    guard: ReviewGuard,
    extractor: Optional[VisionExtractor] = None,
    *,
    host: str = DEFAULT_HOST,
    port: int = DEFAULT_PORT,
    capture_jpeg_fn: Optional[Callable[[], Optional[bytes]]] = None,
    auth_token: str = "",
    scan_lock: Optional[threading.Lock] = None,
) -> O5ToolServer:
    eff_extractor = extractor or VisionExtractor(None)
    handler = _make_handler(
        guard,
        eff_extractor,
        capture_jpeg_fn=capture_jpeg_fn,
        auth_token=auth_token,
        scan_lock=scan_lock,
    )
    httpd = ThreadingHTTPServer((host, int(port)), handler)
    httpd.daemon_threads = True
    return O5ToolServer(httpd)
