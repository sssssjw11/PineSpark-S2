"""PineLockOn `:8788` 零外网 CDN 暗色实时哨兵告警监控台。

安全规范：
- 零外部 CDN，全部 DOM 渲染使用 `createElement` / `textContent`（严禁 `innerHTML`）；
- 顶部提供矩阵各伴侣台动态互跳芯片（基于 `window.location.hostname`）。
"""

from __future__ import annotations

import json
import socket
import threading
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from typing import Any, Callable, Dict, Optional

from pinecore.web_theme import (
    MATRIX_NAV_JS,
    build_base_css,
    build_footer_html,
    build_header_html,
)

DEFAULT_HOST = "0.0.0.0"
DEFAULT_PORT = 8788
MAX_BODY_BYTES = 16 * 1024


def detect_lan_ip() -> str:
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


_LOCKON_EXTRA_CSS = r"""
.lo-grid { display: grid; grid-template-columns: 1.3fr 1fr; gap: 14px; align-items: start; }
.lo-cam { position: relative; width: 100%; aspect-ratio: 4 / 3; background: var(--bg-inset); border-radius: var(--r-inner); border: 1px solid var(--hairline); overflow: hidden; display: flex; align-items: center; justify-content: center; }
.lo-cam.is-alert { border-color: var(--danger-border); }
.lo-cam img { width: 100%; height: 100%; object-fit: contain; display: block; }
.lo-cam-empty { position: absolute; inset: 0; display: none; flex-direction: column; align-items: center; justify-content: center; gap: 8px; color: var(--ink-secondary); font-size: 13px; background: var(--bg-inset); }
.lo-cam-empty.is-show { display: flex; }
.lo-cross { width: 36px; height: 36px; border: 1px solid var(--hairline-hi); border-radius: 50%; position: relative; }
.lo-cross::before, .lo-cross::after { content: ""; position: absolute; background: var(--ink-muted); }
.lo-cross::before { left: 17px; top: 6px; width: 1px; height: 22px; }
.lo-cross::after { top: 17px; left: 6px; height: 1px; width: 22px; }
.lo-kpis { display: grid; grid-template-columns: repeat(3, minmax(0, 1fr)); gap: 8px; margin-top: 12px; }
.lo-row { display: flex; flex-wrap: wrap; gap: 8px; align-items: center; margin-top: 12px; }
.lo-log { display: flex; flex-direction: column; gap: 7px; max-height: 360px; overflow: auto; }
.lo-log-item { font-size: 13px; background: var(--bg-elevated); border: 1px solid var(--hairline); border-left: 3px solid var(--danger); border-radius: var(--r-control); padding: 9px 12px; color: var(--ink-primary); }
.lo-log-item--ok { border-left-color: var(--ok); color: var(--ink-secondary); }
@media(max-width:780px) { .lo-grid { grid-template-columns: 1fr; } }
"""

LOCKON_HTML = (
    '<!doctype html><html lang="zh-CN"><head><meta charset="utf-8" />'
    '<meta name="viewport" content="width=device-width,initial-scale=1" />'
    "<title>PineLockOn · 任意物体哨兵监控台</title>"
    f"<style>{build_base_css('pinelockon', _LOCKON_EXTRA_CSS)}</style>"
    "</head><body>"
    '<div class="ps-toast" id="toast" role="status" aria-live="polite"></div>'
    '<div class="ps-wrap">'
    + build_header_html(
        "pinelockon",
        "PineLockOn · 任意物体哨兵台",
        subtitle="MixFormerV2 免训练单指锁定，四维异常实时监测与留证",
        badge_id="statePill",
        badge_text="待锁定",
        dot_id="stateDot",
    )
    + r"""
  <main class="lo-grid">
    <section class="ps-panel">
      <h2 class="ps-sec-title"><span class="ps-sec-lead">实时布防画面（MixFormerV2）</span></h2>
      <div class="lo-cam" id="camBox">
        <img id="camImg" alt="哨兵实时布防图" src="/api/latest.jpg" />
        <div class="lo-cam-empty" id="camEmpty">
          <span class="lo-cross" aria-hidden="true"></span>
          <span>等待松果回传监控帧</span>
        </div>
      </div>
      <div class="lo-kpis">
        <div class="ps-kpi"><div class="ps-kpi-label">布防状态</div><div class="ps-kpi-val" id="kState">待锁定</div></div>
        <div class="ps-kpi"><div class="ps-kpi-label">位移偏移</div><div class="ps-kpi-val" id="kDisp">0 px</div></div>
        <div class="ps-kpi"><div class="ps-kpi-label">面积倍率</div><div class="ps-kpi-val" id="kArea">1.00×</div></div>
      </div>
      <div class="lo-row" id="presetBar">
        <button type="button" class="ps-btn ps-btn--sm ps-btn--ghost" data-p="boil_watch">溢锅看护</button>
        <button type="button" class="ps-btn ps-btn--sm ps-btn--ghost" data-p="desk_guard">桌面防盗</button>
        <button type="button" class="ps-btn ps-btn--sm ps-btn--ghost" data-p="pet_fence">萌宠禁区</button>
        <button type="button" class="ps-btn ps-btn--sm ps-btn--ghost" data-p="print_watch">打印监工</button>
      </div>
      <div class="lo-row">
        <button type="button" class="ps-btn ps-btn--primary" id="armBtn">锁定居中</button>
        <button type="button" class="ps-btn" id="ackBtn">静音复位</button>
        <button type="button" class="ps-btn ps-btn--danger" id="disarmBtn">撤防</button>
        <button type="button" class="ps-btn ps-btn--ghost" id="mijiaBtn">米家联动：开</button>
      </div>
    </section>

    <section class="ps-panel">
      <h2 class="ps-sec-title"><span class="ps-sec-lead">四维告警日志</span></h2>
      <div class="lo-log" id="alertLog"></div>
    </section>
  </main>
"""
    + build_footer_html("pinelockon")
    + '</div><script>'
    + MATRIX_NAV_JS
    + r"""
(function () {
  var toastTimer = null;
  function showToast(msg) {
    var el = document.getElementById("toast");
    el.textContent = String(msg || "");
    el.style.display = "block";
    clearTimeout(toastTimer);
    toastTimer = setTimeout(function () { el.style.display = "none"; }, 2400);
  }
  function api(method, url, body) {
    var opts = { method: method, headers: { "Content-Type": "application/json" } };
    if (body !== undefined) opts.body = JSON.stringify(body);
    return fetch(url, opts).then(function (r) {
      return r.json().then(function (data) { return { status: r.status, data: data }; });
    });
  }

  function render(st) {
    var stateMap = { idle: "待锁定", tracking: "追踪中", alert: "告警触发" };
    var zhState = stateMap[st.state] || st.state;
    var isAlert = st.state === "alert";
    document.getElementById("kState").textContent = zhState;
    document.getElementById("statePill").textContent = zhState;
    document.getElementById("statePill").className = isAlert ? "ps-pill ps-pill--danger" : (st.state === "tracking" ? "ps-pill ps-pill--ok" : "ps-pill ps-pill--accent");
    document.getElementById("camBox").className = isAlert ? "lo-cam is-alert" : "lo-cam";
    document.getElementById("kDisp").textContent = Math.round(st.displacement_px || 0) + " px";
    document.getElementById("kArea").textContent = Number(st.area_ratio || 1).toFixed(2) + "×";
    document.getElementById("mijiaBtn").textContent = st.mijia_link ? "米家联动：开" : "米家联动：关";
    document.querySelectorAll("[data-p]").forEach(function (b) {
      b.className = b.getAttribute("data-p") === st.preset ? "ps-btn ps-btn--sm ps-btn--active" : "ps-btn ps-btn--sm ps-btn--ghost";
    });
    var log = document.getElementById("alertLog");
    log.textContent = "";
    var list = (st.alerts || []).slice().reverse();
    if (!list.length) {
      var empty = document.createElement("div");
      empty.className = "lo-log-item lo-log-item--ok";
      empty.textContent = "暂无告警，哨兵运行正常。";
      log.appendChild(empty);
    }
    list.forEach(function (a) {
      var item = document.createElement("div");
      item.className = "lo-log-item";
      item.textContent = "[" + a.kind_zh + "] " + a.message + " · 置信度 " + Math.round((a.score || 0) * 100) + "%";
      log.appendChild(item);
    });
  }

  function preloadCam() {
    var src = "/api/latest.jpg?t=" + Date.now();
    var loader = new Image();
    loader.onload = function () {
      var img = document.getElementById("camImg");
      img.src = src;
      img.style.display = "block";
      document.getElementById("camEmpty").classList.remove("is-show");
    };
    loader.onerror = function () {
      document.getElementById("camImg").style.display = "none";
      document.getElementById("camEmpty").classList.add("is-show");
    };
    loader.src = src;
  }

  function poll() {
    api("GET", "/api/state").then(function (r) { if (r.status === 200) render(r.data); }).catch(function () {});
    preloadCam();
  }

  document.querySelectorAll("[data-p]").forEach(function (b) {
    b.addEventListener("click", function () {
      api("POST", "/api/preset", { preset: b.getAttribute("data-p") }).then(function (r) {
        showToast(r.data.message || "预设已切换");
        poll();
      });
    });
  });
  document.getElementById("armBtn").addEventListener("click", function () {
    api("POST", "/api/arm", {}).then(function (r) { showToast(r.data.message || "已锁定"); poll(); });
  });
  document.getElementById("disarmBtn").addEventListener("click", function () {
    api("POST", "/api/disarm", {}).then(function (r) { showToast(r.data.message || "已撤防"); poll(); });
  });
  document.getElementById("ackBtn").addEventListener("click", function () {
    api("POST", "/api/ack", {}).then(function (r) { showToast(r.data.message || "已复位"); poll(); });
  });
  document.getElementById("mijiaBtn").addEventListener("click", function () {
    api("POST", "/api/mijia_toggle", {}).then(function (r) { showToast(r.data.message || "已切换"); poll(); });
  });

  poll();
  setInterval(poll, 2000);
})();
</script></body></html>"""
)


class PineLockOnServer:
    """Thread-safe `:8788` 哨兵监控台 HTTP 服务。"""

    def __init__(
        self,
        *,
        get_state_fn: Callable[[], Dict[str, Any]],
        get_jpeg_fn: Callable[[], Optional[bytes]],
        on_action_fn: Callable[[str, Dict[str, Any]], Dict[str, Any]],
        host: str = DEFAULT_HOST,
        port: int = DEFAULT_PORT,
    ) -> None:
        self._get_state_fn = get_state_fn
        self._get_jpeg_fn = get_jpeg_fn
        self._on_action_fn = on_action_fn
        self.host = host
        self.port = int(port)
        self._server: Optional[ThreadingHTTPServer] = None
        self._thread: Optional[threading.Thread] = None

    @property
    def url(self) -> str:
        ip = detect_lan_ip() if self.host == "0.0.0.0" else self.host
        actual_port = self._server.server_address[1] if self._server else self.port
        return f"http://{ip}:{actual_port}"

    def start(self) -> str:
        parent = self

        class _Handler(BaseHTTPRequestHandler):
            def log_message(self, fmt: str, *args: Any) -> None:  # noqa: A002
                return

            def _send_json(self, code: int, obj: Dict[str, Any]) -> None:
                body = json.dumps(obj, ensure_ascii=False).encode("utf-8")
                self.send_response(code)
                self.send_header("Content-Type", "application/json; charset=utf-8")
                self.send_header("Content-Length", str(len(body)))
                self.send_header("Cache-Control", "no-store")
                self.end_headers()
                self.wfile.write(body)

            def _read_json(self) -> Dict[str, Any]:
                length = int(self.headers.get("Content-Length") or 0)
                if length > MAX_BODY_BYTES:
                    raise ValueError("payload_too_large")
                if length <= 0:
                    return {}
                data = json.loads(self.rfile.read(length).decode("utf-8", errors="replace"))
                if not isinstance(data, dict):
                    raise ValueError("invalid_json_object")
                return data

            def do_GET(self) -> None:  # noqa: N802
                path = self.path.split("?", 1)[0]
                if path in ("/", "/index.html"):
                    raw = LOCKON_HTML.encode("utf-8")
                    self.send_response(200)
                    self.send_header("Content-Type", "text/html; charset=utf-8")
                    self.send_header("Content-Length", str(len(raw)))
                    self.send_header("Cache-Control", "no-store")
                    self.end_headers()
                    self.wfile.write(raw)
                    return
                if path == "/api/state":
                    self._send_json(200, parent._get_state_fn())
                    return
                if path == "/api/latest.jpg":
                    jpg = parent._get_jpeg_fn()
                    if not jpg:
                        self._send_json(404, {"ok": False, "error": "no_frame"})
                        return
                    self.send_response(200)
                    self.send_header("Content-Type", "image/jpeg")
                    self.send_header("Content-Length", str(len(jpg)))
                    self.send_header("Cache-Control", "no-store")
                    self.end_headers()
                    self.wfile.write(jpg)
                    return
                if path == "/health":
                    self._send_json(200, {"ok": True})
                    return
                self._send_json(404, {"ok": False, "error": "not_found"})

            def do_POST(self) -> None:  # noqa: N802
                path = self.path.split("?", 1)[0]
                try:
                    data = self._read_json()
                except ValueError as exc:
                    self._send_json(400, {"ok": False, "error": str(exc)})
                    return
                action_map = {
                    "/api/preset": "preset",
                    "/api/arm": "arm",
                    "/api/disarm": "disarm",
                    "/api/ack": "ack",
                    "/api/mijia_toggle": "mijia_toggle",
                }
                act = action_map.get(path)
                if not act:
                    self._send_json(404, {"ok": False, "error": "not_found"})
                    return
                res = parent._on_action_fn(act, data)
                self._send_json(200 if res.get("ok", True) else 400, res)

        self._server = ThreadingHTTPServer((self.host, self.port), _Handler)
        self._thread = threading.Thread(target=self._server.serve_forever, daemon=True, name="pinelockon-http")
        self._thread.start()
        return self.url

    def stop(self) -> None:
        if self._server is not None:
            self._server.shutdown()
            self._server.server_close()
            self._server = None
