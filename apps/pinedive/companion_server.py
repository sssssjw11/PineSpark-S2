"""PineDive 双服务层：`:8786` Freefall 伴侣墨迹控制台 + `:18786` MCP/HTTP Tool Server。

安全设计：
- HTML/CSS/JS 零外网 CDN、严格纯 DOM `textContent` 防 XSS（绝不使用 `innerHTML`）；
- `:8786` 图像流强制返回经过 `PrivacyBlackout` 涂黑的帧，绝不泄露密码框；
- `:8786` 支持键盘双击 `Esc`（1 秒窗）远程急停；
- `:18786` 强制 JSON 布尔校验 `approved: true`（防 `"false"` 绕过），支持可选 Bearer Token。
"""

from __future__ import annotations

import hmac
import json
import socket
import threading
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from typing import Any, Dict, Optional, Tuple
from urllib.parse import urlparse

if __package__:
    from .action_dsl import InkAnnotation
    from .session_brain import SessionBrain
else:  # pragma: no cover - MaixApp 独立脚本启动路径
    from action_dsl import InkAnnotation  # type: ignore
    from session_brain import SessionBrain  # type: ignore

DEFAULT_WEB_HOST = "0.0.0.0"
DEFAULT_WEB_PORT = 8786
DEFAULT_MCP_HOST = "127.0.0.1"
DEFAULT_MCP_PORT = 18786
MAX_BODY_BYTES = 2 * 1024 * 1024


def _detect_lan_ip() -> str:
    s = socket.socket(socket.AF_INET, socket.SOCK_DGRAM)
    try:
        s.connect(("192.168.31.1", 80))
        ip = s.getsockname()[0]
        if ip and not ip.startswith("127."):
            return ip
    except OSError:
        pass
    finally:
        s.close()
    return "127.0.0.1"


def _parse_strict_bool(value: Any, name: str, *, allow_string: bool = True) -> bool:
    if isinstance(value, bool):
        return value
    if allow_string and isinstance(value, str):
        low = value.strip().lower()
        if low in ("true", "1", "yes"):
            return True
        if low in ("false", "0", "no"):
            return False
    raise ValueError(f"invalid_bool:{name}")


def _snapshot_dict(brain: SessionBrain) -> Dict[str, Any]:
    snap = brain.snapshot()
    return {
        "mode": snap.mode.value,
        "mode_label": snap.mode.label,
        "state": snap.state.value,
        "allow_drive": snap.allow_drive,
        "title": snap.title,
        "utterance": snap.utterance,
        "say_text": snap.say_text,
        "status_message": snap.status_message,
        "scene": snap.scene,
        "source": snap.source,
        "privacy_redactions": snap.privacy_redactions,
        "element_count": snap.element_count,
        "frame_changed": snap.frame_changed,
        "rejected_count": snap.rejected_count,
        "pending_action": (
            {"verb": snap.pending_action.verb, "display_zh": snap.pending_action.display_zh}
            if snap.pending_action is not None
            else None
        ),
        "ink_items": [
            {
                "kind": i.kind,
                "x1": i.x1,
                "y1": i.y1,
                "x2": i.x2,
                "y2": i.y2,
                "radius": i.radius,
                "label": i.label,
                "color": i.color,
            }
            for i in snap.ink_items
        ],
        "action_log": [{"verb": v, "risk": r, "text": t} for v, r, t in snap.action_log],
        "audit_events": list(snap.audit_events),
    }


COMPANION_HTML = r"""<!doctype html>
<html lang="zh-CN">
<head>
<meta charset="utf-8" />
<meta name="viewport" content="width=device-width,initial-scale=1" />
<title>PineDive · 手机版 Skydive 伴侣控制台</title>
<style>
  :root { --bg:#090c11; --card:#121823; --alt:#1a2232; --brd:#28344b; --acc:#fb923c; --yel:#facc15; --ok:#34d399; --danger:#ef4444; --txt:#f1f5f9; --mut:#8fa3be; }
  * { box-sizing:border-box; margin:0; padding:0; }
  body { font-family:-apple-system,"PingFang SC","Microsoft YaHei",sans-serif; background:var(--bg); color:var(--txt); padding:14px; }
  .wrap { max-width:980px; margin:0 auto; display:flex; flex-direction:column; gap:12px; }
  .pillbar { display:flex; flex-wrap:wrap; align-items:center; gap:8px; background:var(--card); border:1px solid var(--brd); border-radius:99px; padding:8px 14px; }
  .mark { font-weight:800; color:var(--acc); font-size:17px; letter-spacing:-.5px; }
  .pillbar input { flex:1; min-width:170px; background:#0b0f17; border:1px solid var(--brd); border-radius:99px; color:var(--txt); padding:7px 14px; font-size:13px; outline:none; }
  .btn { border:1px solid var(--brd); background:var(--alt); color:var(--txt); border-radius:99px; padding:6px 12px; font-size:12px; font-weight:600; cursor:pointer; }
  .btn.acc { background:var(--acc); color:#140c04; border-color:#fdba74; }
  .btn.on { border-color:var(--acc); background:rgba(251,146,60,.18); color:#fed7aa; }
  .btn.danger { border-color:var(--danger); color:#fca5a5; background:rgba(239,68,68,.12); }
  .main { display:grid; grid-template-columns:340px 1fr; gap:12px; }
  .card { background:var(--card); border:1px solid var(--brd); border-radius:16px; padding:14px; }
  .stage { position:relative; width:100%; aspect-ratio:360/640; background:#06080c; border-radius:14px; overflow:hidden; border:1px solid var(--brd); }
  .stage img { width:100%; height:100%; object-fit:contain; display:block; }
  .stage svg { position:absolute; inset:0; width:100%; height:100%; pointer-events:none; }
  .modes { display:flex; flex-wrap:wrap; gap:6px; margin-bottom:10px; }
  .row { display:flex; align-items:center; gap:8px; background:var(--alt); border-radius:8px; padding:7px 10px; margin-bottom:6px; font-size:12px; border-left:3px solid var(--acc); }
  .row.confirm { border-left-color:var(--yel); color:#fde68a; }
  .row.blocked { border-left-color:var(--danger); color:#fca5a5; }
  .tag { font-size:10px; font-weight:700; color:var(--acc); min-width:52px; }
  .sub { font-size:12px; color:var(--mut); margin-top:6px; }
  .banner { display:none; padding:10px 12px; border-radius:10px; border:1px solid var(--yel); background:rgba(250,204,21,.12); margin-bottom:10px; font-size:12px; justify-content:space-between; align-items:center; gap:8px; }
  .toast { position:fixed; bottom:18px; left:50%; transform:translateX(-50%); background:#1e2638; border:1px solid var(--acc); padding:7px 16px; border-radius:99px; font-size:12px; display:none; }
  @media (max-width:760px) { .main { grid-template-columns:1fr; } }
</style>
</head>
<body>
<div class="toast" id="toast"></div>
<div class="wrap">
  <div class="pillbar">
    <span class="mark">pd.</span>
    <input type="text" id="promptInput" placeholder="输入自然语言指令，如：教我关掉自动续费 / 微信发消息…" />
    <button class="btn acc" id="runBtn">规划执行</button>
    <button class="btn" id="clearBtn">清墨迹</button>
    <button class="btn danger" id="stopBtn">急停 (Esc×2)</button>
  </div>
  <div class="main">
    <div class="card">
      <div class="stage">
        <img id="screenImg" alt="手机实时镜像" src="/api/screen.jpg" />
        <svg id="inkSvg" viewBox="0 0 1000 1000" preserveAspectRatio="none"></svg>
      </div>
      <div class="sub" id="privInfo">隐私盾：读取中…</div>
    </div>
    <div class="card">
      <div class="modes" id="modeBar">
        <button class="btn" data-mode="dry_run">DRY 演练</button>
        <button class="btn" data-mode="guide">GUIDE 引导</button>
        <button class="btn" data-mode="background">BG 无障碍</button>
        <button class="btn" data-mode="drive">DRIVE 接管</button>
      </div>
      <div class="banner" id="confirmBox">
        <span id="confirmMsg">高危动作待确认</span>
        <div style="display:flex;gap:6px">
          <button class="btn acc" id="approveBtn">确认放行</button>
          <button class="btn danger" id="denyBtn">拒绝</button>
        </div>
      </div>
      <div style="font-size:14px;font-weight:700;color:var(--acc);margin-bottom:8px" id="taskTitle">PineDive</div>
      <div id="logList"></div>
      <div class="sub" id="sayLine"></div>
    </div>
  </div>
</div>
<script>
(() => {
  const $ = (id) => document.getElementById(id);
  let lastEsc = 0;
  function toast(msg) { const t = $("toast"); t.textContent = String(msg || ""); t.style.display = "block"; setTimeout(() => t.style.display = "none", 2200); }
  async function api(url, method = "GET", body = null) {
    const opts = { method };
    if (body !== null) { opts.headers = { "Content-Type": "application/json" }; opts.body = JSON.stringify(body); }
    const r = await fetch(url, opts);
    return await r.json();
  }
  function makeSvgEl(tag, attrs) {
    const el = document.createElementNS("http://www.w3.org/2000/svg", tag);
    Object.keys(attrs).forEach((k) => el.setAttribute(k, String(attrs[k])));
    return el;
  }
  function renderInk(items) {
    const svg = $("inkSvg");
    while (svg.firstChild) svg.removeChild(svg.firstChild);
    (items || []).forEach((it) => {
      const col = it.color === "cyan" ? "#38bdf8" : (it.color === "orange" ? "#fb923c" : "#facc15");
      if (it.kind === "circle" || it.kind === "point" || it.kind === "ripple") {
        svg.appendChild(makeSvgEl("circle", { cx: it.x1, cy: it.y1, r: it.radius || 46, fill: "none", stroke: col, "stroke-width": 10 }));
        if (it.label) {
          const tx = makeSvgEl("text", { x: Math.max(20, Math.min(720, it.x1 - 40)), y: Math.max(40, it.y1 - 54), fill: col, "font-size": 42, "font-weight": "bold" });
          tx.textContent = it.label;
          svg.appendChild(tx);
        }
      } else if (it.kind === "arrow") {
        svg.appendChild(makeSvgEl("line", { x1: it.x1, y1: it.y1, x2: it.x2, y2: it.y2, stroke: col, "stroke-width": 12, "stroke-linecap": "round" }));
        svg.appendChild(makeSvgEl("circle", { cx: it.x2, cy: it.y2, r: 16, fill: col }));
      } else if (it.kind === "highlight") {
        svg.appendChild(makeSvgEl("rect", { x: it.x1, y: it.y1, width: Math.max(10, it.x2 - it.x1), height: Math.max(10, it.y2 - it.y1), fill: "rgba(56,189,248,.12)", stroke: "#38bdf8", "stroke-width": 8, rx: 14 }));
      }
    });
  }
  async function refresh() {
    const s = await api("/api/status");
    $("taskTitle").textContent = s.title || "PineDive";
    $("sayLine").textContent = (s.say_text || "") + (s.status_message ? " · " + s.status_message : "");
    $("privInfo").textContent = "隐私黑块: " + (s.privacy_redactions || 0) + " · 控件: #" + (s.element_count || 0) + " · 来源: " + (s.source || "");
    document.querySelectorAll("#modeBar button").forEach((b) => b.classList.toggle("on", b.dataset.mode === s.mode));
    const list = $("logList");
    while (list.firstChild) list.removeChild(list.firstChild);
    (s.action_log || []).forEach((item) => {
      const row = document.createElement("div");
      row.className = "row " + (item.risk || "safe");
      const tag = document.createElement("span");
      tag.className = "tag";
      tag.textContent = item.verb;
      const txt = document.createElement("span");
      txt.textContent = item.text;
      row.appendChild(tag); row.appendChild(txt); list.appendChild(row);
    });
    if (s.pending_action) {
      $("confirmBox").style.display = "flex";
      $("confirmMsg").textContent = "高危待确认: " + s.pending_action.display_zh;
    } else {
      $("confirmBox").style.display = "none";
    }
    renderInk(s.ink_items);
    $("screenImg").src = "/api/screen.jpg?t=" + Date.now();
  }
  $("runBtn").addEventListener("click", async () => {
    const r = await api("/api/task", "POST", { utterance: $("promptInput").value.trim() });
    toast(r.awaiting_confirmation ? "高危动作等待确认" : "已完成流式规划");
    refresh();
  });
  $("clearBtn").addEventListener("click", async () => { await api("/api/clear_ink", "POST", {}); refresh(); });
  $("stopBtn").addEventListener("click", async () => { await api("/api/stop", "POST", { reason: "web_stop" }); toast("已急停并回桌面"); refresh(); });
  $("approveBtn").addEventListener("click", async () => { await api("/api/confirm", "POST", { approved: true }); refresh(); });
  $("denyBtn").addEventListener("click", async () => { await api("/api/confirm", "POST", { approved: false }); refresh(); });
  document.querySelectorAll("#modeBar button").forEach((b) => {
    b.addEventListener("click", async () => {
      const r = await api("/api/mode", "POST", { mode: b.dataset.mode });
      if (!r.ok) toast(r.message || r.error);
      refresh();
    });
  });
  document.addEventListener("keydown", async (e) => {
    if (e.key === "Escape") {
      const now = Date.now();
      if (now - lastEsc <= 1000) { await api("/api/stop", "POST", { reason: "esc_double_tap" }); toast("Esc×2 急停已触发"); refresh(); }
      lastEsc = now;
    }
  });
  refresh();
  setInterval(refresh, 2500);
})();
</script>
</body>
</html>
"""


class _BgHttpServer:
    def __init__(self, httpd: ThreadingHTTPServer, name: str, advertised_ip: str = "127.0.0.1") -> None:
        self._httpd = httpd
        self._name = name
        self._thread: Optional[threading.Thread] = None
        self.advertised_ip = advertised_ip

    @property
    def port(self) -> int:
        return int(self._httpd.server_address[1])

    @property
    def url(self) -> str:
        return f"http://{self.advertised_ip}:{self.port}"

    def start(self) -> None:
        if self._thread is not None and self._thread.is_alive():
            return
        self._thread = threading.Thread(target=self._httpd.serve_forever, daemon=True, name=self._name)
        self._thread.start()

    def stop(self) -> None:
        try:
            self._httpd.shutdown()
        finally:
            self._httpd.server_close()
            if self._thread is not None:
                self._thread.join(timeout=2.0)
                self._thread = None

    def __enter__(self) -> "_BgHttpServer":
        self.start()
        return self

    def __exit__(self, exc_type: Any, exc: Any, tb: Any) -> None:
        self.stop()


def create_companion_web_server(
    brain: SessionBrain,
    *,
    host: str = DEFAULT_WEB_HOST,
    port: int = DEFAULT_WEB_PORT,
) -> _BgHttpServer:
    class Handler(BaseHTTPRequestHandler):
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

        def _read_json(self) -> Tuple[Optional[Dict[str, Any]], Optional[Tuple[int, str]]]:
            try:
                length = int(self.headers.get("Content-Length") or "0")
            except ValueError:
                return None, (400, "invalid_content_length")
            if length < 0 or length > MAX_BODY_BYTES:
                return None, (413, "payload_too_large")
            if length == 0:
                return {}, None
            try:
                parsed = json.loads(self.rfile.read(length).decode("utf-8"))
            except (UnicodeDecodeError, ValueError):
                return None, (400, "invalid_json")
            if not isinstance(parsed, dict):
                return None, (400, "json_object_required")
            return parsed, None

        def do_GET(self) -> None:  # noqa: N802
            path = urlparse(self.path).path
            if path in ("/", "/index.html"):
                raw = COMPANION_HTML.encode("utf-8")
                self.send_response(200)
                self.send_header("Content-Type", "text/html; charset=utf-8")
                self.send_header("Content-Length", str(len(raw)))
                self.end_headers()
                self.wfile.write(raw)
                return
            if path == "/api/status":
                self._send_json(200, {"ok": True, **_snapshot_dict(brain)})
                return
            if path == "/api/screen.jpg":
                jpg = brain.get_masked_jpeg()
                if not jpg:
                    self._send_json(503, {"ok": False, "error": "no_frame"})
                    return
                self.send_response(200)
                self.send_header("Content-Type", "image/jpeg")
                self.send_header("Content-Length", str(len(jpg)))
                self.send_header("Cache-Control", "no-store")
                self.end_headers()
                self.wfile.write(jpg)
                return
            self._send_json(404, {"ok": False, "error": "not_found"})

        def do_POST(self) -> None:  # noqa: N802
            path = urlparse(self.path).path
            payload, err = self._read_json()
            if err is not None:
                self._send_json(err[0], {"ok": False, "error": err[1]})
                return
            assert payload is not None

            if path == "/api/mode":
                try:
                    res = brain.set_mode(str(payload.get("mode") or "guide"))
                except ValueError:
                    self._send_json(400, {"ok": False, "error": "invalid_mode"})
                    return
                self._send_json(200 if res.get("ok") else 409, res)
                return
            if path == "/api/task":
                utt = str(payload.get("utterance") or "").strip()
                res = brain.run_utterance(utt, demo_key=payload.get("demo_key"))
                self._send_json(200, {**res, "snapshot": _snapshot_dict(brain)})
                return
            if path == "/api/confirm":
                try:
                    approved = _parse_strict_bool(payload.get("approved"), "approved", allow_string=False)
                except ValueError as exc:
                    self._send_json(400, {"ok": False, "error": str(exc)})
                    return
                res = brain.confirm(approved=approved)
                self._send_json(200, {**res, "snapshot": _snapshot_dict(brain)})
                return
            if path == "/api/stop":
                res = brain.emergency_stop(reason=str(payload.get("reason") or "web_stop")[:40])
                self._send_json(200, res)
                return
            if path == "/api/clear_ink":
                brain.clear_ink()
                self._send_json(200, {"ok": True})
                return
            self._send_json(404, {"ok": False, "error": "not_found"})

    httpd = ThreadingHTTPServer((host, int(port)), Handler)
    httpd.daemon_threads = True
    adv_ip = "127.0.0.1" if host == "127.0.0.1" else _detect_lan_ip()
    return _BgHttpServer(httpd, "pinedive-web", advertised_ip=adv_ip)


def create_mcp_http_server(
    brain: SessionBrain,
    *,
    host: str = DEFAULT_MCP_HOST,
    port: int = DEFAULT_MCP_PORT,
    auth_token: str = "",
) -> _BgHttpServer:
    """对标 `freefall mcp --http` 的本地控制面 HTTP Server。"""
    token = (auth_token or "").strip()

    class McpHandler(BaseHTTPRequestHandler):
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

        def _authed(self) -> bool:
            if not token:
                return True
            hdr = (self.headers.get("Authorization") or "").strip()
            return hmac.compare_digest(hdr.encode("utf-8"), f"Bearer {token}".encode("utf-8"))

        def _read_json(self) -> Tuple[Optional[Dict[str, Any]], Optional[Tuple[int, str]]]:
            try:
                length = int(self.headers.get("Content-Length") or "0")
            except ValueError:
                return None, (400, "invalid_content_length")
            if length < 0 or length > MAX_BODY_BYTES:
                return None, (413, "payload_too_large")
            if length == 0:
                return {}, None
            try:
                parsed = json.loads(self.rfile.read(length).decode("utf-8"))
            except (UnicodeDecodeError, ValueError):
                return None, (400, "invalid_json")
            if not isinstance(parsed, dict):
                return None, (400, "json_object_required")
            return parsed, None

        def do_GET(self) -> None:  # noqa: N802
            if not self._authed():
                self._send_json(401, {"ok": False, "error": "unauthorized"})
                return
            if urlparse(self.path).path == "/pinedive/status":
                self._send_json(200, {"ok": True, **_snapshot_dict(brain)})
                return
            self._send_json(404, {"ok": False, "error": "not_found"})

        def do_POST(self) -> None:  # noqa: N802
            if not self._authed():
                self._send_json(401, {"ok": False, "error": "unauthorized"})
                return
            path = urlparse(self.path).path
            payload, err = self._read_json()
            if err is not None:
                self._send_json(err[0], {"ok": False, "error": err[1]})
                return
            assert payload is not None

            if path == "/pinedive/observe":
                obs = brain.observe(scene_hint=payload.get("scene"))
                self._send_json(200, {"ok": True, "element_count": len(obs.elements), **_snapshot_dict(brain)})
                return
            if path == "/pinedive/run_task":
                res = brain.run_utterance(str(payload.get("utterance") or ""), demo_key=payload.get("demo_key"))
                self._send_json(200, {**res, "snapshot": _snapshot_dict(brain)})
                return
            if path == "/pinedive/decide":
                ok_addr, reason = brain.decider.is_addressed_to_agent(str(payload.get("utterance") or ""))
                self._send_json(200, {"ok": True, "addressed": ok_addr, "reason": reason})
                return
            if path == "/pinedive/point":
                x = max(0, min(1000, int(payload.get("x", 500))))
                y = max(0, min(1000, int(payload.get("y", 500))))
                lbl = str(payload.get("label") or "")[:12]
                with brain._lock:
                    brain._ink.append(InkAnnotation(kind="point", x1=x, y1=y, radius=42, label=lbl, color="yellow"))
                self._send_json(200, {"ok": True, "x": x, "y": y})
                return
            if path == "/pinedive/set_mode":
                try:
                    res = brain.set_mode(str(payload.get("mode") or "guide"))
                except ValueError:
                    self._send_json(400, {"ok": False, "error": "invalid_mode"})
                    return
                self._send_json(200 if res.get("ok") else 409, res)
                return
            if path == "/pinedive/confirm":
                if "approved" not in payload:
                    self._send_json(400, {"ok": False, "error": "missing_approved"})
                    return
                try:
                    approved = _parse_strict_bool(payload.get("approved"), "approved", allow_string=False)
                except ValueError as exc:
                    self._send_json(400, {"ok": False, "error": str(exc)})
                    return
                res = brain.confirm(approved=approved)
                self._send_json(200, {**res, "snapshot": _snapshot_dict(brain)})
                return
            if path == "/pinedive/stop":
                res = brain.emergency_stop(reason=str(payload.get("reason") or "mcp_stop")[:40])
                self._send_json(200, res)
                return
            self._send_json(404, {"ok": False, "error": "not_found"})

    httpd = ThreadingHTTPServer((host, int(port)), McpHandler)
    httpd.daemon_threads = True
    return _BgHttpServer(httpd, "pinedive-mcp", advertised_ip=host)
