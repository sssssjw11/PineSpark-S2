"""PineLens Pro 本地 HTTP Tool Server（O5 全双工双边导演接口）。

默认绑定回环地址 `127.0.0.1:18783`（避开 `pinea-one` 18781、`pinedeck` 18782 与场记页 8783）：
- `GET  /pinelens/metrics`  读取实时 6 轴水平仪、骨架留白、切关节、3D 景深分离与绿灯状态
- `POST /pinelens/capture`  触发截帧入场记（严格布尔校验 `use_vlm` / `trigger_hid`）
- `GET  /pinelens/slate`    查询场记卡记录与 CSV/EDL 路径
- `POST /pinelens/guide`    由 O5 双边导演更新机位指导文案与构图阈值（支持可选令牌鉴权）
"""

from __future__ import annotations

import hmac
import json
import math
import threading
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from typing import Any, Callable, Dict, Optional, Tuple

DEFAULT_HOST = "127.0.0.1"
DEFAULT_PORT = 18783
MAX_REQUEST_BODY_BYTES = 128 * 1024


def _parse_strict_bool(value: Any, field_name: str, *, allow_string: bool = False) -> bool:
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


def _parse_bounded_float(value: Any, field_name: str, lo: float, hi: float) -> float:
    if isinstance(value, bool):
        raise ValueError(f"invalid_float:{field_name}")
    val = float(value)
    if not math.isfinite(val) or val < lo or val > hi:
        raise ValueError(f"out_of_range:{field_name}")
    return val


class DirectorStateBridge:
    """线程安全的导演运行时共享桥（解耦 HTTP 线程与实时视觉主循环）。"""

    def __init__(
        self,
        *,
        horizon_monitor: Any,
        composition_guard: Any,
        slate_manager: Any,
        capture_fn: Optional[Callable[[str, bool, bool], Dict[str, Any]]] = None,
    ) -> None:
        self._lock = threading.RLock()
        self.horizon_monitor = horizon_monitor
        self.composition_guard = composition_guard
        self.slate_manager = slate_manager
        self._capture_fn = capture_fn
        self.director_message = ""
        self.director_updated_at = 0.0

    def get_metrics(self) -> Dict[str, Any]:
        with self._lock:
            hs = self.horizon_monitor.last_state
            cm = self.composition_guard.last_metrics
            return {
                "horizon": hs.to_dict() if hs is not None else None,
                "composition": cm.to_dict() if cm is not None else None,
                "horizon_config": self.horizon_monitor.config.to_dict(),
                "composition_config": self.composition_guard.config.to_dict(),
                "director_message": self.director_message,
                "auto_fire_count": self.composition_guard.shutter_gate.fire_count,
                "latest_slate": self.slate_manager.latest_summary(),
            }

    def get_slate(self) -> Dict[str, Any]:
        with self._lock:
            return {
                "csv_path": str(self.slate_manager.csv_path),
                "edl_path": str(self.slate_manager.edl_path),
                "count": len(self.slate_manager.entries),
                "entries": [e.to_dict() for e in self.slate_manager.entries],
            }

    def trigger_capture(self, *, source: str = "o5_tool", use_vlm: bool = True, trigger_hid: bool = False) -> Dict[str, Any]:
        if self._capture_fn is not None:
            return self._capture_fn(source, use_vlm, trigger_hid)
        with self._lock:
            hs = self.horizon_monitor.last_state
            cm = self.composition_guard.last_metrics
            metrics_dict = cm.to_dict() if cm is not None else {}
            if hs is not None:
                metrics_dict["roll_deg"] = round(hs.roll_deg, 2)
                metrics_dict["pitch_deg"] = round(hs.pitch_deg, 2)
            entry = self.slate_manager.record_moment(
                trigger_source=source,
                roll_deg=hs.roll_deg if hs is not None else 0.0,
                pitch_deg=hs.pitch_deg if hs is not None else 0.0,
                metrics_dict=metrics_dict,
                jpeg_bytes=None,
                use_vlm=use_vlm,
                run_async=True,
            )
            return {"ok": True, "entry": entry.to_dict(), "hid_triggered": False}

    def apply_guide(self, payload: Dict[str, Any]) -> Dict[str, Any]:
        changed: Dict[str, Any] = {}
        with self._lock:
            cc = self.composition_guard.config
            hc = self.horizon_monitor.config

            # 原子事务校验：全部字段先解析与验证通过后再一次性提交，杜绝半截污染运行时配置
            new_msg: Optional[str] = None
            new_scene: Optional[str] = None
            new_shot: Optional[str] = None
            update_shot = False
            new_hr_min = cc.headroom_min
            new_hr_max = cc.headroom_max
            new_roll_alert = hc.roll_alert_deg
            new_pitch_min = hc.pitch_sweet_min_deg
            new_pitch_max = hc.pitch_sweet_max_deg
            new_hid = cc.enable_hid_shutter

            if "message" in payload:
                new_msg = str(payload.get("message") or "").strip()[:80]
                changed["message"] = new_msg
            if "scene" in payload or "shot" in payload:
                update_shot = True
                new_scene = str(payload.get("scene") or "").strip() or None
                new_shot = str(payload.get("shot") or "").strip() or None
            if "headroom_min" in payload:
                new_hr_min = _parse_bounded_float(payload["headroom_min"], "headroom_min", 0.0, 0.35)
                changed["headroom_min"] = new_hr_min
            if "headroom_max" in payload:
                new_hr_max = _parse_bounded_float(payload["headroom_max"], "headroom_max", 0.05, 0.50)
                changed["headroom_max"] = new_hr_max
            if new_hr_min >= new_hr_max:
                raise ValueError("invalid_headroom_range")
            if "roll_alert_deg" in payload:
                new_roll_alert = _parse_bounded_float(payload["roll_alert_deg"], "roll_alert_deg", 0.5, 15.0)
                changed["roll_alert_deg"] = new_roll_alert
            if "pitch_sweet_min_deg" in payload:
                new_pitch_min = _parse_bounded_float(payload["pitch_sweet_min_deg"], "pitch_sweet_min_deg", -35.0, 15.0)
                changed["pitch_sweet_min_deg"] = new_pitch_min
            if "pitch_sweet_max_deg" in payload:
                new_pitch_max = _parse_bounded_float(payload["pitch_sweet_max_deg"], "pitch_sweet_max_deg", -15.0, 35.0)
                changed["pitch_sweet_max_deg"] = new_pitch_max
            if new_pitch_min >= new_pitch_max:
                raise ValueError("invalid_pitch_range")
            if "enable_hid_shutter" in payload:
                # 敏感硬件触发开关仅接受严格 JSON 布尔值
                new_hid = _parse_strict_bool(payload["enable_hid_shutter"], "enable_hid_shutter", allow_string=False)
                changed["enable_hid_shutter"] = new_hid

            # 全部校验通过，原子提交
            if new_msg is not None:
                self.director_message = new_msg
            if update_shot:
                self.slate_manager.next_shot(scene=new_scene, shot=new_shot)
                changed["scene"] = self.slate_manager.scene
                changed["shot"] = self.slate_manager.shot
            cc.headroom_min = new_hr_min
            cc.headroom_max = new_hr_max
            hc.roll_alert_deg = new_roll_alert
            hc.pitch_sweet_min_deg = new_pitch_min
            hc.pitch_sweet_max_deg = new_pitch_max
            cc.enable_hid_shutter = new_hid
            return {"ok": True, "changed": changed, "metrics": self.get_metrics()}


class DirectorToolServer:
    """可嵌入 PineLens 主进程后台线程的轻量 O5 HTTP Tool Server。"""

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
        self._thread = threading.Thread(target=self._httpd.serve_forever, daemon=True, name="pinelens-director-http")
        self._thread.start()

    def stop(self) -> None:
        try:
            self._httpd.shutdown()
        finally:
            self._httpd.server_close()
            if self._thread is not None:
                self._thread.join(timeout=2.0)
                self._thread = None

    def __enter__(self) -> "DirectorToolServer":
        self.start()
        return self

    def __exit__(self, exc_type: Any, exc: Any, tb: Any) -> None:
        self.stop()


def create_director_server(
    bridge: DirectorStateBridge,
    *,
    host: str = DEFAULT_HOST,
    port: int = DEFAULT_PORT,
    auth_token: str = "",
) -> DirectorToolServer:
    token = (auth_token or "").strip()

    class DirectorHandler(BaseHTTPRequestHandler):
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

        def _read_json(self) -> Tuple[Optional[Dict[str, Any]], Optional[Tuple[int, str]]]:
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
            if path == "/pinelens/metrics":
                self._send_json(200, {"ok": True, **bridge.get_metrics()})
                return
            if path == "/pinelens/slate":
                self._send_json(200, {"ok": True, **bridge.get_slate()})
                return
            if path in ("/pinelens/capture", "/pinelens/guide"):
                self._send_json(405, {"ok": False, "error": "method_not_allowed"})
                return
            self._send_json(404, {"ok": False, "error": "not_found"})

        def do_POST(self) -> None:  # noqa: N802
            if not self._check_auth():
                self._send_json(401, {"ok": False, "error": "unauthorized"})
                return
            path = self.path.split("?", 1)[0]
            if path in ("/pinelens/metrics", "/pinelens/slate"):
                self._send_json(405, {"ok": False, "error": "method_not_allowed"})
                return
            payload, err = self._read_json()
            if err is not None:
                self._send_json(err[0], {"ok": False, "error": err[1]})
                return
            assert payload is not None

            try:
                if path == "/pinelens/capture":
                    use_vlm = _parse_strict_bool(payload["use_vlm"], "use_vlm", allow_string=False) if "use_vlm" in payload else True
                    trigger_hid = _parse_strict_bool(payload["trigger_hid"], "trigger_hid", allow_string=False) if "trigger_hid" in payload else False
                    source = str(payload.get("source") or "o5_tool")[:24]
                    res = bridge.trigger_capture(source=source, use_vlm=use_vlm, trigger_hid=trigger_hid)
                    self._send_json(200, res)
                    return
                if path == "/pinelens/guide":
                    res = bridge.apply_guide(payload)
                    self._send_json(200, res)
                    return
                self._send_json(404, {"ok": False, "error": "not_found"})
            except ValueError as exc:
                self._send_json(400, {"ok": False, "error": str(exc)})
            except Exception as exc:
                self._send_json(500, {"ok": False, "error": f"internal_error:{type(exc).__name__}"})

    httpd = ThreadingHTTPServer((host, int(port)), DirectorHandler)
    httpd.daemon_threads = True
    return DirectorToolServer(httpd)
