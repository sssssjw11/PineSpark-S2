"""PineHome `:8787` 局域网零 CDN 暗色伴侣控制台。

安全规范：
- 零外部 CDN，全部 DOM 渲染使用 `createElement` / `textContent`（严禁 `innerHTML`）；
- 二维码通过纯 SVG `<path>` 渲染（使用 `pinecore.qr_matrix`），零第三方脚本；
- 敏感/高危操作强制校验严格 JSON 布尔 `confirmed: true`（防 `"false"` 绕过）；
- 绝不向浏览器返回 `ssecurity` / `service_token` / `pass_token` 明文。
"""

from __future__ import annotations

import json
import socket
import threading
import time
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from typing import Any, Callable, Dict, List, Optional

try:
    from pinecore.mijia_bridge import MijiaBridge
    from pinecore.qr_matrix import encode_qr_matrix
except ImportError:  # pragma: no cover
    import sys
    from pathlib import Path

    _root = Path(__file__).resolve().parent.parent.parent
    if str(_root) not in sys.path:
        sys.path.insert(0, str(_root))
    from pinecore.mijia_bridge import MijiaBridge  # noqa: E402
    from pinecore.qr_matrix import encode_qr_matrix  # noqa: E402

DEFAULT_HOST = "0.0.0.0"
DEFAULT_PORT = 8787
MAX_BODY_BYTES = 64 * 1024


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


def _parse_strict_bool(value: Any, name: str) -> bool:
    if isinstance(value, bool):
        return value
    if value is None:
        return False
    if isinstance(value, str):
        low = value.strip().lower()
        if low in ("true", "1", "yes"):
            return True
        if low in ("false", "0", "no"):
            return False
    raise ValueError(f"invalid_bool:{name}")


def _matrix_to_compact_rows(matrix: List[List[bool]]) -> List[str]:
    return ["".join("1" if cell else "0" for cell in row) for row in matrix]


HOME_HTML = r"""<!doctype html>
<html lang="zh-CN">
<head>
<meta charset="utf-8" />
<meta name="viewport" content="width=device-width,initial-scale=1" />
<title>PineHome · 米家空间控制台</title>
<style>
  :root { --bg:#090d13; --card:#121823; --alt:#1a2232; --brd:#28344b; --acc:#00c4a7; --ok:#22c55e; --warn:#f59e0b; --danger:#ef4444; --txt:#f1f5f9; --mut:#8fa3be; }
  * { box-sizing:border-box; margin:0; padding:0; }
  body { font-family:-apple-system,"PingFang SC","Microsoft YaHei",sans-serif; background:var(--bg); color:var(--txt); padding:14px; }
  .wrap { max-width:1040px; margin:0 auto; display:flex; flex-direction:column; gap:12px; }
  .top { display:flex; flex-wrap:wrap; align-items:center; justify-content:space-between; gap:10px; background:var(--card); border:1px solid var(--brd); border-radius:14px; padding:12px 16px; }
  .brand { display:flex; align-items:center; gap:10px; font-weight:800; font-size:17px; }
  .dot { width:10px; height:10px; border-radius:50%; background:var(--acc); display:inline-block; }
  .badge { font-size:12px; font-weight:700; padding:3px 10px; border-radius:99px; border:1px solid var(--brd); background:var(--alt); color:var(--acc); }
  .badge.live { color:#86efac; border-color:var(--ok); background:rgba(34,197,94,.14); }
  .btn { border:1px solid var(--brd); background:var(--alt); color:var(--txt); border-radius:99px; padding:6px 13px; font-size:12px; font-weight:600; cursor:pointer; }
  .btn:hover { border-color:var(--acc); }
  .btn.acc { background:var(--acc); color:#04201c; border-color:#5eead4; }
  .btn.warn { border-color:var(--warn); color:#fcd34d; background:rgba(245,158,11,.12); }
  .btn.danger { border-color:var(--danger); color:#fca5a5; background:rgba(239,68,68,.12); }
  .grid-main { display:grid; grid-template-columns:300px 1fr; gap:12px; }
  .card { background:var(--card); border:1px solid var(--brd); border-radius:14px; padding:14px; }
  .card h2 { font-size:14px; margin-bottom:10px; color:#dbeafe; }
  .qrbox { background:#fff; border-radius:12px; padding:10px; display:flex; align-items:center; justify-content:center; min-height:220px; }
  .qrbox svg { width:210px; height:210px; display:block; }
  .rooms { display:flex; flex-wrap:wrap; gap:6px; margin-bottom:10px; }
  .dev-grid { display:grid; grid-template-columns:repeat(auto-fill,minmax(220px,1fr)); gap:10px; }
  .dev { background:var(--alt); border:1px solid var(--brd); border-radius:12px; padding:11px; display:flex; flex-direction:column; gap:8px; }
  .dev.on { border-color:var(--acc); }
  .dev.confirm { border-color:var(--warn); }
  .dev.blocked { border-color:var(--danger); }
  .dev-head { display:flex; justify-content:space-between; align-items:center; gap:6px; }
  .dev-name { font-size:14px; font-weight:700; }
  .risk { font-size:11px; padding:2px 7px; border-radius:99px; font-weight:700; }
  .risk.safe { background:rgba(0,196,167,.16); color:#5eead4; }
  .risk.confirm { background:rgba(245,158,11,.18); color:#fcd34d; }
  .risk.blocked { background:rgba(239,68,68,.18); color:#fca5a5; }
  .sub { font-size:12px; color:var(--mut); line-height:1.45; }
  .ctrl-row { display:flex; flex-wrap:wrap; gap:6px; align-items:center; }
  input[type=range] { width:100%; accent-color:var(--acc); }
  .scene-grid { display:grid; grid-template-columns:repeat(auto-fill,minmax(160px,1fr)); gap:8px; }
  .log { display:flex; flex-direction:column; gap:5px; max-height:200px; overflow:auto; }
  .log-item { font-size:12px; background:var(--alt); border-left:3px solid var(--acc); padding:6px 9px; border-radius:6px; }
  .log-item.err { border-left-color:var(--danger); color:#fecaca; }
  .toast { position:fixed; bottom:18px; left:50%; transform:translateX(-50%); background:#162030; border:1px solid var(--acc); padding:8px 16px; border-radius:99px; font-size:12px; display:none; z-index:99; }
  @media (max-width:780px) { .grid-main { grid-template-columns:1fr; } }
</style>
</head>
<body>
<div class="toast" id="toast"></div>
<div class="wrap">
  <div class="top">
    <div class="brand"><span class="dot"></span><span>PineHome · 米家空间控制台</span><span class="badge" id="modeBadge">演示全屋</span></div>
    <div class="ctrl-row">
      <button class="btn" id="jumpSkyBtn" title="随身 SkyDrive">SkyDrive :8785</button>
      <button class="btn" id="jumpDiveBtn" title="PineDive 引导">Dive :8786</button>
      <button class="btn" id="jumpLockBtn" title="PineLockOn 哨兵">LockOn :8788</button>
      <button class="btn" id="jumpBubbleBtn" title="PineBubble 泡泡工坊">泡泡 :8789</button>
      <button class="btn" id="jumpLensBtn" title="PineLens 场记">场记 :8783</button>
      <span class="sub" id="userLabel">未绑定账号</span>
      <button class="btn" id="syncBtn">同步设备</button>
      <button class="btn danger" id="logoutBtn">退出绑定</button>
    </div>
  </div>
  <div class="card" style="padding:10px 14px;">
    <div class="ctrl-row" style="gap:8px;">
      <input type="text" id="nlInput" placeholder="自然语言控全屋：如 客厅灯 40% / 客厅空调 24度 / 影院观影 / 打开门锁…" style="flex:1;min-width:220px;background:#0b0f17;border:1px solid var(--brd);border-radius:99px;color:var(--txt);padding:7px 14px;font-size:13px;outline:none;" />
      <button class="btn acc" id="nlRunBtn">执行指令</button>
      <button class="btn" data-nl="客厅灯 40%">客厅灯 40%</button>
      <button class="btn" data-nl="客厅空调 24度">空调 24°</button>
      <button class="btn" data-nl="影院观影">影院观影</button>
      <button class="btn danger" data-nl="打开门锁">验门锁拦截</button>
    </div>
  </div>
  <div class="grid-main">
    <div class="card">
      <h2>米家 App 扫码登录</h2>
      <div class="qrbox" id="qrBox"><span class="sub" style="color:#334155;">点击下方按钮生成米家二维码</span></div>
      <div class="sub" id="qrMsg" style="margin-top:8px;">支持手机米家 App 扫码绑定，会话仅以 0600 存本机。</div>
      <div class="ctrl-row" style="margin-top:10px;">
        <button class="btn acc" id="qrStartBtn">生成/刷新二维码</button>
      </div>
    </div>
    <div style="display:flex;flex-direction:column;gap:12px;">
      <div class="card">
        <h2>房间与设备控制</h2>
        <div class="rooms" id="roomTabs"></div>
        <div class="dev-grid" id="devGrid"></div>
      </div>
      <div class="card">
        <h2>一键场景与松果甩机绑定</h2>
        <div class="scene-grid" id="sceneGrid"></div>
      </div>
    </div>
  </div>
  <div class="card">
    <h2>安全审计日志</h2>
    <div class="log" id="auditLog"></div>
  </div>
</div>
<script>
(function () {
  var currentRoom = "全部";
  var lastState = null;

  function showToast(msg) {
    var el = document.getElementById("toast");
    el.textContent = String(msg || "");
    el.style.display = "block";
    window.clearTimeout(window.__phToast);
    window.__phToast = window.setTimeout(function () { el.style.display = "none"; }, 2600);
  }

  function el(tag, cls, text) {
    var node = document.createElement(tag);
    if (cls) node.className = cls;
    if (text !== undefined && text !== null) node.textContent = String(text);
    return node;
  }

  function clearNode(node) {
    while (node.firstChild) node.removeChild(node.firstChild);
  }

  function renderQrSvg(rows) {
    var box = document.getElementById("qrBox");
    clearNode(box);
    if (!rows || !rows.length) {
      box.appendChild(el("span", "sub", "点击下方按钮生成米家二维码"));
      return;
    }
    var n = rows.length;
    var q = 4;
    var total = n + q * 2;
    var ns = "http://www.w3.org/2000/svg";
    var svg = document.createElementNS(ns, "svg");
    svg.setAttribute("viewBox", "0 0 " + total + " " + total);
    svg.setAttribute("shape-rendering", "crispEdges");
    var bg = document.createElementNS(ns, "rect");
    bg.setAttribute("width", String(total));
    bg.setAttribute("height", String(total));
    bg.setAttribute("fill", "#ffffff");
    svg.appendChild(bg);
    var dParts = [];
    for (var r = 0; r < n; r++) {
      var line = rows[r];
      var c = 0;
      while (c < line.length) {
        if (line.charAt(c) === "1") {
          var st = c;
          while (c < line.length && line.charAt(c) === "1") c++;
          dParts.push("M" + (st + q) + "," + (r + q) + "h" + (c - st) + "v1h-" + (c - st) + "z");
        } else {
          c++;
        }
      }
    }
    var path = document.createElementNS(ns, "path");
    path.setAttribute("d", dParts.join(""));
    path.setAttribute("fill", "#090d13");
    svg.appendChild(path);
    box.appendChild(svg);
  }

  function apiJson(method, url, body) {
    var opts = { method: method, headers: { "Content-Type": "application/json" } };
    if (body !== undefined) opts.body = JSON.stringify(body);
    return fetch(url, opts).then(function (r) {
      return r.json().then(function (data) { return { status: r.status, data: data }; });
    });
  }

  function sendControl(dev, action, value) {
    var confirmed = false;
    if (dev.risk_level === "blocked") {
      if (!window.confirm("高危安防设备【" + dev.name + "】受安全锁保护，确认执行？")) return;
      confirmed = true;
    } else if (dev.risk_level === "confirm") {
      if (!window.confirm("敏感设备【" + dev.name + "】需要二次确认，继续操作？")) return;
      confirmed = true;
    }
    apiJson("POST", "/api/device/control", { did: dev.did, action: action, value: value, confirmed: confirmed })
      .then(function (res) {
        showToast(res.data.message || "已发送");
        fetchState();
      })
      .catch(function () { showToast("请求失败"); });
  }

  function runScene(sc) {
    var confirmed = false;
    if (sc.risk_level !== "safe") {
      if (!window.confirm("场景【" + sc.name + "】需要二次确认，继续执行？")) return;
      confirmed = true;
    }
    apiJson("POST", "/api/scene/run", { scene_id: sc.scene_id, confirmed: confirmed })
      .then(function (res) {
        showToast(res.data.message || "场景已执行");
        fetchState();
      })
      .catch(function () { showToast("请求失败"); });
  }

  function bindShake(sc) {
    apiJson("POST", "/api/shake_scene", { scene_id: sc.scene_id })
      .then(function (res) {
        showToast(res.data.message || "已更新甩机绑定");
        fetchState();
      });
  }

  function renderState(st) {
    lastState = st;
    var badge = document.getElementById("modeBadge");
    badge.textContent = st.is_live ? "真实米家" : "演示全屋";
    badge.className = st.is_live ? "badge live" : "badge";
    var userLabel = document.getElementById("userLabel");
    userLabel.textContent = st.session && st.session.valid ? ("账号 " + st.session.user_id_masked) : "未绑定账号";

    if (st.qr_matrix && st.qr_matrix.length) {
      renderQrSvg(st.qr_matrix);
    }
    var qrMsg = document.getElementById("qrMsg");
    if (st.qr) {
      qrMsg.textContent = st.qr.message + "（剩余 " + st.qr.remaining_sec + "s）";
    } else if (st.is_live) {
      qrMsg.textContent = "已连接真实米家云，可随时同步或退出。";
    }

    var roomTabs = document.getElementById("roomTabs");
    clearNode(roomTabs);
    var rooms = ["全部"].concat(st.rooms || []);
    rooms.forEach(function (rm) {
      var b = el("button", rm === currentRoom ? "btn acc" : "btn", rm);
      b.addEventListener("click", function () { currentRoom = rm; renderState(lastState); });
      roomTabs.appendChild(b);
    });

    var grid = document.getElementById("devGrid");
    clearNode(grid);
    (st.devices || []).forEach(function (dev) {
      if (currentRoom !== "全部" && dev.room_name !== currentRoom) return;
      var card = el("div", "dev " + (dev.risk_level !== "safe" ? dev.risk_level : (dev.power_on ? "on" : "")));
      var head = el("div", "dev-head");
      head.appendChild(el("span", "dev-name", dev.name));
      var rkText = dev.risk_level === "blocked" ? "高危锁" : (dev.risk_level === "confirm" ? "需确认" : (dev.power_on ? "已开" : "已关"));
      head.appendChild(el("span", "risk " + dev.risk_level, rkText));
      card.appendChild(head);
      card.appendChild(el("div", "sub", dev.room_name + " · " + dev.category));

      var ctrl = el("div", "ctrl-row");
      var tg = el("button", dev.risk_level === "blocked" ? "btn danger" : (dev.risk_level === "confirm" ? "btn warn" : "btn acc"), dev.power_on ? "关闭" : "开启");
      tg.addEventListener("click", function () { sendControl(dev, "toggle", null); });
      ctrl.appendChild(tg);
      card.appendChild(ctrl);

      if (dev.category === "light" && dev.brightness !== null && dev.brightness !== undefined) {
        var sl = el("input");
        sl.type = "range"; sl.min = "1"; sl.max = "100"; sl.value = String(dev.brightness);
        sl.addEventListener("change", function () { sendControl(dev, "set_brightness", Number(sl.value)); });
        card.appendChild(el("div", "sub", "亮度 " + dev.brightness + "%"));
        card.appendChild(sl);
      } else if (dev.category === "ac" && dev.temperature !== null && dev.temperature !== undefined) {
        var tRow = el("div", "ctrl-row");
        tRow.appendChild(el("span", "sub", "目标 " + dev.temperature + "°C"));
        var dn = el("button", "btn", "-1°C");
        dn.addEventListener("click", function () { sendControl(dev, "delta_temp", -1); });
        var up = el("button", "btn", "+1°C");
        up.addEventListener("click", function () { sendControl(dev, "delta_temp", 1); });
        tRow.appendChild(dn); tRow.appendChild(up);
        card.appendChild(tRow);
      } else if (dev.category === "curtain") {
        var cRow = el("div", "ctrl-row");
        var op = el("button", "btn", "拉开");
        op.addEventListener("click", function () { sendControl(dev, "curtain_open", null); });
        var cl = el("button", "btn", "关闭");
        cl.addEventListener("click", function () { sendControl(dev, "curtain_close", null); });
        cRow.appendChild(op); cRow.appendChild(cl);
        card.appendChild(cRow);
      }
      grid.appendChild(card);
    });

    var scGrid = document.getElementById("sceneGrid");
    clearNode(scGrid);
    (st.scenes || []).forEach(function (sc) {
      var box = el("div", "dev " + (sc.risk_level !== "safe" ? sc.risk_level : ""));
      box.appendChild(el("div", "dev-name", sc.name));
      var actRow = el("div", "ctrl-row");
      var runBtn = el("button", sc.risk_level === "safe" ? "btn acc" : "btn warn", "执行");
      runBtn.addEventListener("click", function () { runScene(sc); });
      actRow.appendChild(runBtn);
      if (sc.risk_level === "safe") {
        var bound = st.shake_scene_id === sc.scene_id;
        var sb = el("button", bound ? "btn acc" : "btn", bound ? "已绑甩机" : "绑甩机");
        sb.addEventListener("click", function () { bindShake(sc); });
        actRow.appendChild(sb);
      }
      box.appendChild(actRow);
      scGrid.appendChild(box);
    });

    var logEl = document.getElementById("auditLog");
    clearNode(logEl);
    var items = (st.audit_log || []).slice(-18).reverse();
    items.forEach(function (it) {
      logEl.appendChild(el("div", it.ok ? "log-item" : "log-item err", "[" + it.event + "] " + it.message));
    });
  }

  function fetchState() {
    apiJson("GET", "/api/state").then(function (res) {
      if (res.status === 200) renderState(res.data);
    }).catch(function () {});
  }

  document.getElementById("qrStartBtn").addEventListener("click", function () {
    apiJson("POST", "/api/qr/start", {}).then(function (res) {
      if (res.status === 200 && res.data.qr_matrix) {
        renderQrSvg(res.data.qr_matrix);
        showToast("二维码已刷新，请用米家 App 扫码");
      } else {
        showToast(res.data.error || res.data.message || "生成失败");
      }
      fetchState();
    }).catch(function () { showToast("请求失败"); });
  });

  document.getElementById("syncBtn").addEventListener("click", function () {
    apiJson("POST", "/api/sync", {}).then(function (res) {
      showToast(res.data.message || "已同步");
      fetchState();
    });
  });

  document.getElementById("logoutBtn").addEventListener("click", function () {
    apiJson("POST", "/api/qr/logout", {}).then(function (res) {
      showToast(res.data.message || "已退出");
      renderQrSvg([]);
      fetchState();
    });
  });

  function jumpPort(port) {
    var proto = window.location.protocol || "http:";
    var host = window.location.hostname || "127.0.0.1";
    window.open(proto + "//" + host + ":" + port, "_blank", "noopener");
  }
  document.getElementById("jumpSkyBtn").addEventListener("click", function () { jumpPort(8785); });
  document.getElementById("jumpDiveBtn").addEventListener("click", function () { jumpPort(8786); });
  document.getElementById("jumpLockBtn").addEventListener("click", function () { jumpPort(8788); });
  document.getElementById("jumpBubbleBtn").addEventListener("click", function () { jumpPort(8789); });
  document.getElementById("jumpLensBtn").addEventListener("click", function () { jumpPort(8783); });

  function runNatural(text, confirmed) {
    var t = String(text || "").trim();
    if (!t) { showToast("请输入指令"); return; }
    apiJson("POST", "/api/command", { text: t, confirmed: Boolean(confirmed) }).then(function (res) {
      if (res.status === 403 && (res.data.needs_confirm || res.data.blocked)) {
        if (!confirmed && window.confirm("安全拦截：" + (res.data.message || "敏感/高危操作") + "\n是否人工显式确认执行？")) {
          runNatural(t, true);
          return;
        }
      }
      showToast(res.data.message || res.data.error || "已处理");
      fetchState();
    }).catch(function () { showToast("指令执行失败"); });
  }
  document.getElementById("nlRunBtn").addEventListener("click", function () {
    runNatural(document.getElementById("nlInput").value, false);
  });
  document.getElementById("nlInput").addEventListener("keydown", function (e) {
    if (e.key === "Enter") runNatural(e.target.value, false);
  });
  document.querySelectorAll("[data-nl]").forEach(function (btn) {
    btn.addEventListener("click", function () {
      var cmd = btn.getAttribute("data-nl");
      document.getElementById("nlInput").value = cmd;
      runNatural(cmd, false);
    });
  });

  fetchState();
  window.setInterval(fetchState, 3000);
})();
</script>
</body>
</html>
"""


class PineHomeServer:
    """Thread-safe 局域网伴侣页 HTTP 服务（默认 `:8787`）。"""

    def __init__(
        self,
        bridge: MijiaBridge,
        *,
        host: str = DEFAULT_HOST,
        port: int = DEFAULT_PORT,
        on_state_change: Optional[Callable[[], None]] = None,
    ) -> None:
        self.bridge = bridge
        self.host = host
        self.port = int(port)
        self.on_state_change = on_state_change
        self._server: Optional[ThreadingHTTPServer] = None
        self._thread: Optional[threading.Thread] = None
        self._poll_stop = threading.Event()
        self._poll_thread: Optional[threading.Thread] = None

    @property
    def url(self) -> str:
        ip = detect_lan_ip() if self.host == "0.0.0.0" else self.host
        actual_port = self._server.server_address[1] if self._server else self.port
        return f"http://{ip}:{actual_port}"

    def _start_qr_poller(self, ticket) -> None:
        self._poll_stop.set()
        self._poll_stop = threading.Event()
        stop_evt = self._poll_stop

        def _worker() -> None:
            while not stop_evt.is_set() and ticket.status == "pending":
                st = self.bridge.poll_qr_login(ticket, timeout_sec=10.0)
                if st == "success":
                    try:
                        self.bridge.sync_home(fetch_specs=False)
                    except Exception:
                        pass
                    if self.on_state_change:
                        self.on_state_change()
                    return
                if st in ("expired", "error"):
                    if self.on_state_change:
                        self.on_state_change()
                    return
                time.sleep(0.5)

        self._poll_thread = threading.Thread(target=_worker, daemon=True, name="pinehome-qr-poll")
        self._poll_thread.start()

    def _build_state_payload(self) -> Dict[str, Any]:
        snap = self.bridge.snapshot()
        qr_info = snap.get("qr")
        qr_matrix_rows: List[str] = []
        if isinstance(qr_info, dict) and qr_info.get("login_url") and qr_info.get("status") == "pending":
            try:
                qr_matrix_rows = _matrix_to_compact_rows(encode_qr_matrix(str(qr_info["login_url"]), ecc="M"))
            except ValueError:
                qr_matrix_rows = []
        snap["qr_matrix"] = qr_matrix_rows
        return snap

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
                raw = self.rfile.read(length).decode("utf-8", errors="replace")
                data = json.loads(raw)
                if not isinstance(data, dict):
                    raise ValueError("invalid_json_object")
                return data

            def do_GET(self) -> None:  # noqa: N802
                path = self.path.split("?", 1)[0]
                if path in ("/", "/index.html"):
                    html = HOME_HTML.encode("utf-8")
                    self.send_response(200)
                    self.send_header("Content-Type", "text/html; charset=utf-8")
                    self.send_header("Content-Length", str(len(html)))
                    self.send_header("Cache-Control", "no-store")
                    self.end_headers()
                    self.wfile.write(html)
                    return
                if path == "/api/state":
                    self._send_json(200, parent._build_state_payload())
                    return
                if path == "/health":
                    self._send_json(200, {"ok": True, "mode": parent.bridge.mode})
                    return
                self._send_json(404, {"ok": False, "error": "not_found"})

            def do_POST(self) -> None:  # noqa: N802
                path = self.path.split("?", 1)[0]
                try:
                    data = self._read_json()
                except ValueError as exc:
                    self._send_json(400, {"ok": False, "error": str(exc)})
                    return

                if path == "/api/qr/start":
                    try:
                        ticket = parent.bridge.start_qr_login()
                        parent._start_qr_poller(ticket)
                        rows = _matrix_to_compact_rows(encode_qr_matrix(ticket.login_url, ecc="M"))
                        self._send_json(
                            200,
                            {
                                "ok": True,
                                "login_url": ticket.login_url,
                                "timeout_sec": ticket.timeout_sec,
                                "qr_matrix": rows,
                            },
                        )
                    except Exception as exc:
                        self._send_json(502, {"ok": False, "error": str(exc)})
                    return

                if path == "/api/qr/logout":
                    parent._poll_stop.set()
                    parent.bridge.logout()
                    if parent.on_state_change:
                        parent.on_state_change()
                    self._send_json(200, {"ok": True, "message": "已退出米家并切回演示全屋"})
                    return

                if path == "/api/sync":
                    try:
                        devs, scenes = parent.bridge.sync_home(fetch_specs=False)
                        if parent.on_state_change:
                            parent.on_state_change()
                        self._send_json(200, {"ok": True, "message": f"已同步 {len(devs)} 台设备、{len(scenes)} 个场景"})
                    except Exception as exc:
                        self._send_json(502, {"ok": False, "error": str(exc)})
                    return

                if path == "/api/device/control":
                    did = str(data.get("did") or "").strip()
                    action = str(data.get("action") or "toggle").strip()
                    value = data.get("value")
                    try:
                        confirmed = _parse_strict_bool(data.get("confirmed"), "confirmed")
                    except ValueError as exc:
                        self._send_json(400, {"ok": False, "error": str(exc)})
                        return
                    src = "web_confirm" if confirmed else "web"
                    res = parent.bridge.control_device(did, action, value, confirmed=confirmed, source=src)
                    if parent.on_state_change:
                        parent.on_state_change()
                    code = 200 if res.ok else (403 if (res.blocked or res.needs_confirm) else 400)
                    self._send_json(code, res.to_dict())
                    return

                if path == "/api/scene/run":
                    sid = str(data.get("scene_id") or "").strip()
                    try:
                        confirmed = _parse_strict_bool(data.get("confirmed"), "confirmed")
                    except ValueError as exc:
                        self._send_json(400, {"ok": False, "error": str(exc)})
                        return
                    src = "web_confirm" if confirmed else "web"
                    res = parent.bridge.run_scene(sid, confirmed=confirmed, source=src)
                    if parent.on_state_change:
                        parent.on_state_change()
                    code = 200 if res.ok else (403 if (res.blocked or res.needs_confirm) else 400)
                    self._send_json(code, res.to_dict())
                    return

                if path == "/api/shake_scene":
                    sid = str(data.get("scene_id") or "").strip()
                    res = parent.bridge.set_shake_scene(sid)
                    if parent.on_state_change:
                        parent.on_state_change()
                    code = 200 if res.ok else 403
                    self._send_json(code, res.to_dict())
                    return

                if path == "/api/command":
                    text = str(data.get("text") or "").strip()
                    if not text:
                        self._send_json(400, {"ok": False, "error": "empty_command", "message": "指令不能为空"})
                        return
                    try:
                        confirmed = _parse_strict_bool(data.get("confirmed"), "confirmed")
                    except ValueError as exc:
                        self._send_json(400, {"ok": False, "error": str(exc)})
                        return
                    src = "web_confirm" if confirmed else "web"
                    res = parent.bridge.execute_natural_command(text, confirmed=confirmed, source=src)
                    if parent.on_state_change:
                        parent.on_state_change()
                    code = 200 if res.ok else (403 if (res.blocked or res.needs_confirm) else 400)
                    self._send_json(code, res.to_dict())
                    return

                self._send_json(404, {"ok": False, "error": "not_found"})

        self._server = ThreadingHTTPServer((self.host, self.port), _Handler)
        self._thread = threading.Thread(target=self._server.serve_forever, daemon=True, name="pinehome-http")
        self._thread.start()
        return self.url

    def stop(self) -> None:
        self._poll_stop.set()
        if self._server is not None:
            self._server.shutdown()
            self._server.server_close()
            self._server = None
