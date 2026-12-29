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

from pinecore.web_theme import (
    MATRIX_NAV_JS,
    build_base_css,
    build_footer_html,
    build_header_html,
)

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


_DIVE_EXTRA_CSS = r"""
.pd-cmd-bar { display: flex; flex-wrap: wrap; gap: 8px; align-items: center; }
.pd-cmd-input { flex: 1; min-width: 210px; }
.pd-grid { display: grid; grid-template-columns: 356px 1fr; gap: 14px; align-items: start; }
.pd-stage { position: relative; width: 100%; aspect-ratio: 360 / 640; background: var(--bg-inset); border-radius: var(--r-inner); overflow: hidden; border: 1px solid var(--hairline); }
.pd-stage img { width: 100%; height: 100%; object-fit: contain; display: block; }
.pd-stage svg { position: absolute; inset: 0; width: 100%; height: 100%; pointer-events: none; }
.pd-stage-fallback { position: absolute; inset: 0; display: none; align-items: center; justify-content: center; text-align: center; padding: 18px; color: var(--ink-secondary); font-size: 13px; background: var(--bg-inset); }
.pd-stage-fallback.is-show { display: flex; }
.pd-meta-line { margin-top: 10px; font-size: 12px; color: var(--ink-secondary); font-family: var(--font-mono); font-variant-numeric: tabular-nums; }
.pd-modes { display: flex; flex-wrap: wrap; gap: 6px; margin-bottom: 12px; }
.pd-confirm { display: none; justify-content: space-between; align-items: center; gap: 10px; flex-wrap: wrap; padding: 10px 12px; border-radius: var(--r-inner); border: 1px solid var(--warn-border); background: var(--warn-soft); margin-bottom: 12px; font-size: 13px; color: var(--ink-primary); }
.pd-confirm.is-open { display: flex; }
.pd-task-title { font-size: 15px; font-weight: 700; color: var(--ink-primary); margin-bottom: 10px; }
.pd-log { display: flex; flex-direction: column; gap: 7px; }
.pd-row { display: flex; align-items: center; gap: 10px; background: var(--bg-elevated); border: 1px solid var(--hairline); border-left: 3px solid var(--accent); border-radius: var(--r-control); padding: 9px 12px; font-size: 14px; color: var(--ink-primary); }
.pd-row.confirm { border-left-color: var(--warn); }
.pd-row.blocked { border-left-color: var(--danger); }
.pd-tag { font-size: 12px; font-weight: 700; font-family: var(--font-mono); color: var(--accent); min-width: 56px; padding: 2px 6px; border-radius: 5px; background: var(--accent-soft); text-align: center; }
.pd-row.confirm .pd-tag { color: var(--warn); background: var(--warn-soft); }
.pd-row.blocked .pd-tag { color: var(--danger); background: var(--danger-soft); }
.pd-say { margin-top: 10px; font-size: 13px; color: var(--ink-secondary); }
@media(max-width:780px) { .pd-grid { grid-template-columns: 1fr; } }
"""

COMPANION_HTML = (
    '<!doctype html><html lang="zh-CN"><head><meta charset="utf-8" />'
    '<meta name="viewport" content="width=device-width,initial-scale=1" />'
    "<title>PineDive · 手机版 Skydive 伴侣控制台</title>"
    f"<style>{build_base_css('pinedive', _DIVE_EXTRA_CSS)}</style>"
    "</head><body>"
    '<div class="ps-toast" id="toast" role="status" aria-live="polite"></div>'
    '<div class="ps-wrap">'
    + build_header_html(
        "pinedive",
        "PineDive · 手机版 Skydive 伴侣台",
        subtitle="双脑流式引导墨迹、实时隐私黑块遮罩与三重安全急停控制台",
        badge_id="statePill",
        badge_text="就绪",
        dot_id="stateDot",
    )
    + r"""
  <section class="ps-panel" aria-label="自然语言任务输入">
    <div class="pd-cmd-bar">
      <input class="ps-input pd-cmd-input" type="text" id="promptInput" placeholder="输入自然语言指令，例如：教我关掉自动续费 / 微信发消息" />
      <button type="button" class="ps-btn ps-btn--primary" id="runBtn">规划执行</button>
      <button type="button" class="ps-btn" id="clearBtn">清墨迹</button>
      <button type="button" class="ps-btn ps-btn--danger" id="stopBtn">急停 (Esc×2)</button>
    </div>
  </section>

  <main class="pd-grid">
    <section class="ps-panel">
      <h2 class="ps-sec-title"><span class="ps-sec-lead">手机实时镜像与隐私盾</span></h2>
      <div class="pd-stage">
        <img id="screenImg" alt="手机实时镜像" src="/api/screen.jpg" />
        <div class="pd-stage-fallback" id="imgFallback">等待松果回传隐私脱敏镜像</div>
        <svg id="inkSvg" viewBox="0 0 1000 1000" preserveAspectRatio="none"></svg>
      </div>
      <div class="pd-meta-line" id="privInfo">隐私盾：读取中…</div>
    </section>

    <section class="ps-panel">
      <h2 class="ps-sec-title"><span class="ps-sec-lead">双脑流式执行看板</span></h2>
      <div class="pd-modes" id="modeBar">
        <button type="button" class="ps-btn ps-btn--sm ps-btn--ghost" data-mode="dry_run">安全演练</button>
        <button type="button" class="ps-btn ps-btn--sm ps-btn--ghost" data-mode="guide">引导标注</button>
        <button type="button" class="ps-btn ps-btn--sm ps-btn--ghost" data-mode="background">无障碍辅助</button>
        <button type="button" class="ps-btn ps-btn--sm ps-btn--ghost" data-mode="drive">完全接管</button>
      </div>
      <div class="pd-confirm" id="confirmBox">
        <span id="confirmMsg">高危动作待确认</span>
        <div class="ps-row">
          <button type="button" class="ps-btn ps-btn--sm ps-btn--active" id="approveBtn">确认放行</button>
          <button type="button" class="ps-btn ps-btn--sm ps-btn--danger" id="denyBtn">拒绝</button>
        </div>
      </div>
      <div class="pd-task-title" id="taskTitle">PineDive</div>
      <div class="pd-log" id="logList"></div>
      <div class="pd-say" id="sayLine"></div>
    </section>
  </main>
"""
    + build_footer_html("pinedive")
    + '</div><script>'
    + MATRIX_NAV_JS
    + r"""
(() => {
  const $ = (id) => document.getElementById(id);
  let lastEsc = 0;
  let toastTimer = null;
  const VERB_ZH = { POINT: "定位", ARROW: "指引", CIRCLE: "圈选", SAY: "提示", PRESS: "点击", TAP: "点击", HIGHLIGHT: "高亮" };

  function toast(msg) {
    const t = $("toast");
    t.textContent = String(msg || "");
    t.style.display = "block";
    clearTimeout(toastTimer);
    toastTimer = setTimeout(() => { t.style.display = "none"; }, 2200);
  }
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
      const col = it.color === "cyan" ? "#40b2e8" : (it.color === "orange" ? "#ee8e40" : "#e2ae24");
      if (it.kind === "circle" || it.kind === "point" || it.kind === "ripple") {
        svg.appendChild(makeSvgEl("circle", { cx: it.x1, cy: it.y1, r: it.radius || 46, fill: "none", stroke: col, "stroke-width": 8 }));
        if (it.label) {
          const tx = makeSvgEl("text", {
            x: Math.max(20, Math.min(720, it.x1 - 40)),
            y: Math.max(46, it.y1 - 54),
            fill: col,
            stroke: "#0b0e14",
            "stroke-width": 10,
            "paint-order": "stroke",
            "font-size": 40,
            "font-weight": "bold",
          });
          tx.textContent = it.label;
          svg.appendChild(tx);
        }
      } else if (it.kind === "arrow") {
        svg.appendChild(makeSvgEl("line", { x1: it.x1, y1: it.y1, x2: it.x2, y2: it.y2, stroke: col, "stroke-width": 8, "stroke-linecap": "round" }));
        svg.appendChild(makeSvgEl("circle", { cx: it.x2, cy: it.y2, r: 12, fill: col }));
      } else if (it.kind === "highlight") {
        svg.appendChild(makeSvgEl("rect", { x: it.x1, y: it.y1, width: Math.max(10, it.x2 - it.x1), height: Math.max(10, it.y2 - it.y1), fill: "rgba(64,178,232,.12)", stroke: "#40b2e8", "stroke-width": 6, rx: 14 }));
      }
    });
  }
  function preloadScreen() {
    const src = "/api/screen.jpg?t=" + Date.now();
    const loader = new Image();
    loader.onload = () => {
      $("screenImg").src = src;
      $("imgFallback").classList.remove("is-show");
    };
    loader.onerror = () => { $("imgFallback").classList.add("is-show"); };
    loader.src = src;
  }
  async function refresh() {
    try {
      const s = await api("/api/status");
      $("statePill").textContent = s.mode_label || s.mode || "就绪";
      $("taskTitle").textContent = s.title || "PineDive";
      $("sayLine").textContent = (s.say_text || "") + (s.status_message ? " · " + s.status_message : "");
      $("privInfo").textContent = "隐私黑块: " + (s.privacy_redactions || 0) + " · 控件: " + (s.element_count || 0) + " 项 · 来源: " + (s.source || "-");
      document.querySelectorAll("#modeBar button").forEach((b) => {
        const isOn = b.dataset.mode === s.mode;
        b.className = isOn ? "ps-btn ps-btn--sm ps-btn--active" : "ps-btn ps-btn--sm ps-btn--ghost";
      });
      const list = $("logList");
      while (list.firstChild) list.removeChild(list.firstChild);
      const logs = s.action_log || [];
      if (!logs.length) {
        const em = document.createElement("div");
        em.className = "ps-empty";
        em.textContent = "暂无执行步骤，在上方输入指令或切换模式开始规划";
        list.appendChild(em);
      } else {
        logs.forEach((item) => {
          const row = document.createElement("div");
          row.className = "pd-row " + (item.risk || "safe");
          const tag = document.createElement("span");
          tag.className = "pd-tag";
          const vUp = String(item.verb || "").toUpperCase();
          tag.textContent = VERB_ZH[vUp] || item.verb;
          const txt = document.createElement("span");
          txt.textContent = item.text;
          row.appendChild(tag); row.appendChild(txt); list.appendChild(row);
        });
      }
      if (s.pending_action) {
        $("confirmBox").classList.add("is-open");
        $("confirmMsg").textContent = "高危待确认：" + s.pending_action.display_zh;
      } else {
        $("confirmBox").classList.remove("is-open");
      }
      renderInk(s.ink_items);
      preloadScreen();
    } catch (_) {
      $("statePill").textContent = "离线";
    }
  }
  async function runTask() {
    const r = await api("/api/task", "POST", { utterance: $("promptInput").value.trim() });
    toast(r.awaiting_confirmation ? "高危动作等待确认" : "已完成流式规划");
    refresh();
  }
  $("runBtn").addEventListener("click", runTask);
  $("promptInput").addEventListener("keydown", (e) => { if (e.key === "Enter") runTask(); });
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
</script></body></html>"""
)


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
