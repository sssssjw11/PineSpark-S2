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


LOCKON_HTML = r"""<!doctype html>
<html lang="zh-CN">
<head>
<meta charset="utf-8" />
<meta name="viewport" content="width=device-width,initial-scale=1" />
<title>PineLockOn · 任意物体哨兵监控台</title>
<style>
  :root { --bg:#090d13; --card:#121823; --alt:#1a2232; --brd:#28344b; --acc:#eab308; --ok:#22c55e; --danger:#ef4444; --txt:#f1f5f9; --mut:#8fa3be; }
  * { box-sizing:border-box; margin:0; padding:0; }
  body { font-family:-apple-system,"PingFang SC","Microsoft YaHei",sans-serif; background:var(--bg); color:var(--txt); padding:14px; }
  .wrap { max-width:980px; margin:0 auto; display:flex; flex-direction:column; gap:12px; }
  .top { display:flex; flex-wrap:wrap; justify-content:space-between; align-items:center; gap:8px; background:var(--card); border:1px solid var(--brd); border-radius:14px; padding:12px 16px; }
  .brand { display:flex; align-items:center; gap:10px; font-weight:800; font-size:17px; }
  .dot { width:10px; height:10px; border-radius:50%; background:var(--acc); display:inline-block; }
  .dot.alert { background:var(--danger); }
  .btn { border:1px solid var(--brd); background:var(--alt); color:var(--txt); border-radius:99px; padding:6px 13px; font-size:12px; font-weight:600; cursor:pointer; }
  .btn.acc { background:var(--acc); color:#1a1302; border-color:#fde047; }
  .btn.danger { border-color:var(--danger); color:#fca5a5; background:rgba(239,68,68,.12); }
  .main { display:grid; grid-template-columns:1.25fr 1fr; gap:12px; }
  .card { background:var(--card); border:1px solid var(--brd); border-radius:14px; padding:14px; }
  .card h2 { font-size:14px; margin-bottom:10px; color:#fef08a; }
  .cam { width:100%; aspect-ratio:4/3; background:#06080c; border-radius:10px; border:1px solid var(--brd); overflow:hidden; display:flex; align-items:center; justify-content:center; }
  .cam img { width:100%; height:100%; object-fit:contain; display:block; }
  .row { display:flex; flex-wrap:wrap; gap:6px; align-items:center; margin-top:8px; }
  .kv { display:grid; grid-template-columns:repeat(3,1fr); gap:8px; margin-top:8px; }
  .kpi { background:var(--alt); border:1px solid var(--brd); border-radius:10px; padding:8px 10px; }
  .kpi .k { font-size:11px; color:var(--mut); }
  .kpi .v { font-size:16px; font-weight:800; margin-top:2px; }
  .log { display:flex; flex-direction:column; gap:6px; max-height:250px; overflow:auto; }
  .log-item { font-size:12px; background:var(--alt); border-left:3px solid var(--danger); border-radius:6px; padding:7px 9px; }
  .toast { position:fixed; bottom:18px; left:50%; transform:translateX(-50%); background:#162030; border:1px solid var(--acc); padding:8px 16px; border-radius:99px; font-size:12px; display:none; }
  @media (max-width:780px) { .main { grid-template-columns:1fr; } }
</style>
</head>
<body>
<div class="toast" id="toast"></div>
<div class="wrap">
  <div class="top">
    <div class="brand"><span class="dot" id="stateDot"></span><span>PineLockOn · 任意物体哨兵台</span></div>
    <div class="row" style="margin-top:0">
      <button class="btn" id="jHome">米家 :8787</button>
      <button class="btn" id="jBubble">泡泡 :8789</button>
      <button class="btn" id="jSky">SkyDrive :8785</button>
      <button class="btn" id="jDive">Dive :8786</button>
      <button class="btn acc" id="ackBtn">静音复位</button>
    </div>
  </div>
  <div class="main">
    <div class="card">
      <h2>实时布防画面（MixFormerV2）</h2>
      <div class="cam"><img id="camImg" alt="哨兵实时图" src="/api/latest.jpg" /></div>
      <div class="kv">
        <div class="kpi"><div class="k">状态</div><div class="v" id="kState">待锁定</div></div>
        <div class="kpi"><div class="k">位移偏移</div><div class="v" id="kDisp">0 px</div></div>
        <div class="kpi"><div class="k">面积倍率</div><div class="v" id="kArea">1.00×</div></div>
      </div>
      <div class="row" id="presetBar">
        <button class="btn" data-p="boil_watch">溢锅看护</button>
        <button class="btn" data-p="desk_guard">桌面防盗</button>
        <button class="btn" data-p="pet_fence">萌宠禁区</button>
        <button class="btn" data-p="print_watch">打印监工</button>
      </div>
      <div class="row">
        <button class="btn acc" id="armBtn">锁定居中</button>
        <button class="btn danger" id="disarmBtn">撤防</button>
        <button class="btn" id="mijiaBtn">米家联动：开</button>
      </div>
    </div>
    <div class="card">
      <h2>四维告警日志</h2>
      <div class="log" id="alertLog"></div>
    </div>
  </div>
</div>
<script>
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
  function jump(port) {
    var proto = window.location.protocol || "http:";
    var host = window.location.hostname || "127.0.0.1";
    window.open(proto + "//" + host + ":" + port, "_blank", "noopener");
  }
  document.getElementById("jHome").addEventListener("click", function () { jump(8787); });
  document.getElementById("jBubble").addEventListener("click", function () { jump(8789); });
  document.getElementById("jSky").addEventListener("click", function () { jump(8785); });
  document.getElementById("jDive").addEventListener("click", function () { jump(8786); });

  function render(st) {
    var dot = document.getElementById("stateDot");
    var stateMap = { idle: "待锁定", tracking: "追踪布防", alert: "告警触发!" };
    document.getElementById("kState").textContent = stateMap[st.state] || st.state;
    dot.className = st.state === "alert" ? "dot alert" : "dot";
    document.getElementById("kDisp").textContent = Math.round(st.displacement_px || 0) + " px";
    document.getElementById("kArea").textContent = Number(st.area_ratio || 1).toFixed(2) + "×";
    document.getElementById("mijiaBtn").textContent = st.mijia_link ? "米家联动：开" : "米家联动：关";
    document.querySelectorAll("[data-p]").forEach(function (b) {
      b.className = b.getAttribute("data-p") === st.preset ? "btn acc" : "btn";
    });
    var log = document.getElementById("alertLog");
    log.textContent = "";
    var list = (st.alerts || []).slice().reverse();
    if (!list.length) {
      var empty = document.createElement("div");
      empty.className = "log-item";
      empty.style.borderLeftColor = "#22c55e";
      empty.textContent = "暂无告警，哨兵运行正常。";
      log.appendChild(empty);
    }
    list.forEach(function (a) {
      var item = document.createElement("div");
      item.className = "log-item";
      item.textContent = "[" + a.kind_zh + "] " + a.message + " (conf=" + Math.round((a.score || 0) * 100) + "%)";
      log.appendChild(item);
    });
  }

  function poll() {
    api("GET", "/api/state").then(function (r) { if (r.status === 200) render(r.data); }).catch(function () {});
    var img = document.getElementById("camImg");
    img.src = "/api/latest.jpg?t=" + Date.now();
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
</script>
</body>
</html>
"""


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
