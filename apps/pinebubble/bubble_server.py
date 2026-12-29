"""PineBubble `:8789` 零外网 CDN 暗色泡泡伴侣工坊。

功能：
- 手机扫码直连，一键遥控切换全部 24 种玩法模式；
- 上传任意 JPG/PNG 图片至板端「电子吧唧」相册轮播；
- 一键推送电子嘴替、手持弹幕、口播提词稿、双语翻译、二维码名片、吃啥菜单、PC 状态指标与行情；
- 顶部矩阵互跳芯片直达 `:8785` SkyDrive / `:8786` PineDive / `:8787` 米家 / `:8788` 万能哨兵；
- 严格零外部 CDN、严禁 `innerHTML`（全 DOM `createElement`/`textContent`）、通过 `node --check`。
"""

from __future__ import annotations

import base64
import json
import socket
import threading
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from typing import Any, Callable, Dict, Optional

DEFAULT_HOST = "0.0.0.0"
DEFAULT_PORT = 8789
MAX_JSON_BYTES = 6 * 1024 * 1024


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


BUBBLE_HTML = r"""<!doctype html>
<html lang="zh-CN">
<head>
<meta charset="utf-8" />
<meta name="viewport" content="width=device-width,initial-scale=1" />
<title>PineBubble · 24合一潮玩泡泡工坊</title>
<style>
  :root { --bg:#090d14; --card:#121826; --alt:#1a2235; --brd:#2a3550; --acc:#e879f9; --acc2:#38bdf8; --ok:#22c55e; --warn:#f59e0b; --txt:#f1f5f9; --mut:#94a3b8; }
  * { box-sizing:border-box; margin:0; padding:0; }
  body { font-family:-apple-system,"PingFang SC","Microsoft YaHei",sans-serif; background:var(--bg); color:var(--txt); padding:14px; }
  .wrap { max-width:1040px; margin:0 auto; display:flex; flex-direction:column; gap:12px; }
  .top { display:flex; flex-wrap:wrap; justify-content:space-between; align-items:center; gap:8px; background:var(--card); border:1px solid var(--brd); border-radius:16px; padding:12px 16px; }
  .brand { display:flex; align-items:center; gap:10px; font-weight:800; font-size:17px; }
  .orb { width:14px; height:14px; border-radius:50%; background:radial-gradient(circle at 30% 30%,#f5d0fe,#e879f9 55%,#7e22ce); display:inline-block; }
  .row { display:flex; flex-wrap:wrap; gap:8px; align-items:center; }
  .btn { border:1px solid var(--brd); background:var(--alt); color:var(--txt); border-radius:99px; padding:7px 13px; font-size:12px; font-weight:600; cursor:pointer; }
  .btn.acc { background:var(--acc); color:#1f0728; border-color:#f5d0fe; }
  .btn.sky { background:rgba(56,189,248,.16); border-color:var(--acc2); color:#bae6fd; }
  .btn.active { border-color:var(--acc); background:rgba(232,121,249,.22); color:#fae8ff; }
  .grid { display:grid; grid-template-columns:1.15fr 1fr; gap:12px; }
  .card { background:var(--card); border:1px solid var(--brd); border-radius:16px; padding:14px; display:flex; flex-direction:column; gap:10px; }
  .card h2 { font-size:14px; color:#f5d0fe; display:flex; justify-content:space-between; align-items:center; }
  .modes { display:grid; grid-template-columns:repeat(auto-fill,minmax(108px,1fr)); gap:7px; }
  .tile { border:1px solid var(--brd); background:var(--alt); color:var(--txt); border-radius:12px; padding:9px 8px; text-align:left; cursor:pointer; display:flex; flex-direction:column; gap:3px; }
  .tile .t { font-size:13px; font-weight:700; }
  .tile .s { font-size:11px; color:var(--mut); }
  .tile.on { border-color:var(--acc); background:rgba(232,121,249,.20); }
  .field { display:flex; flex-direction:column; gap:5px; }
  .field label { font-size:12px; color:var(--mut); }
  input[type=text], textarea { width:100%; background:#0c111c; border:1px solid var(--brd); color:var(--txt); border-radius:10px; padding:8px 10px; font-size:13px; outline:none; }
  textarea { min-height:66px; resize:vertical; }
  .kpi-bar { display:grid; grid-template-columns:repeat(4,1fr); gap:8px; }
  .kpi { background:var(--alt); border:1px solid var(--brd); border-radius:12px; padding:8px 10px; }
  .kpi .k { font-size:11px; color:var(--mut); }
  .kpi .v { font-size:15px; font-weight:800; margin-top:2px; }
  .toast { position:fixed; bottom:18px; left:50%; transform:translateX(-50%); background:#1c1328; border:1px solid var(--acc); color:#fae8ff; padding:8px 18px; border-radius:99px; font-size:12px; display:none; z-index:99; }
  @media (max-width:820px) { .grid { grid-template-columns:1fr; } .kpi-bar { grid-template-columns:repeat(2,1fr); } }
</style>
</head>
<body>
<div class="toast" id="toast"></div>
<div class="wrap">
  <div class="top">
    <div class="brand"><span class="orb"></span><span>PineBubble · 24合一潮玩工坊</span></div>
    <div class="row">
      <button class="btn" id="jHome">米家 :8787</button>
      <button class="btn" id="jLock">哨兵 :8788</button>
      <button class="btn" id="jSky">SkyDrive :8785</button>
      <button class="btn" id="jDive">Dive :8786</button>
      <button class="btn acc" id="btnHub">回泡泡首页</button>
    </div>
  </div>

  <div class="kpi-bar">
    <div class="kpi"><div class="k">当前玩法</div><div class="v" id="kMode">泡泡首页</div></div>
    <div class="kpi"><div class="k">累计功德</div><div class="v" id="kMerit">0</div></div>
    <div class="kpi"><div class="k">萌宠好感</div><div class="v" id="kPet">20</div></div>
    <div class="kpi"><div class="k">痛屏素材</div><div class="v" id="kBadge">4 张</div></div>
  </div>

  <div class="grid">
    <div class="card">
      <h2><span>24 合一遥控器（点击秒切板端屏幕）</span><span style="font-size:11px;color:#94a3b8" id="catHint">全部分类</span></h2>
      <div class="row" id="catTabs"></div>
      <div class="modes" id="modeGrid"></div>
      <div class="row">
        <button class="btn acc" id="btnPet">撸泡泡酱 +2</button>
        <button class="btn sky" id="btnMuyu">敲木鱼 +1</button>
        <button class="btn" id="btnSpin">摇吃啥转盘</button>
        <button class="btn" id="btnNext">切换下一张</button>
      </div>
    </div>

    <div class="card">
      <h2>自定义上屏工坊（实时推送松果）</h2>
      <div class="field">
        <label>1. 上传电子吧唧 / 痛屏图片（JPG/PNG，自动切换展示）</label>
        <div class="row">
          <input type="file" id="badgeFile" accept="image/png,image/jpeg" style="color:#94a3b8;font-size:12px" />
          <button class="btn acc" id="btnUpload">上传上屏</button>
        </div>
      </div>
      <div class="field">
        <label>2. 电子嘴替 / 手持应援弹幕</label>
        <input type="text" id="txtQuick" placeholder="例如：别催了在写了 / PINE SPARK 全场焦点!" />
        <div class="row">
          <button class="btn sky" id="btnMouth">设为电子嘴替</button>
          <button class="btn acc" id="btnDanmaku">发手持弹幕</button>
          <button class="btn" id="btnTrans">双语大字翻译</button>
        </div>
      </div>
      <div class="field">
        <label>3. 口播提词稿（说话滚动，喝水自动暂停）</label>
        <textarea id="txtPrompt" placeholder="粘贴你的口播台词，推送后自动切到提词器..."></textarea>
        <div class="row">
          <button class="btn sky" id="btnPrompt">推送提词稿</button>
          <button class="btn" id="btnFood">更新吃啥菜单(逗号隔开)</button>
        </div>
      </div>
      <div class="field">
        <label>4. 自定义二维码名片内容（微信/小红书/链接/Wi-Fi）</label>
        <div class="row">
          <input type="text" id="txtQr" placeholder="输入文本或链接..." style="flex:1" />
          <button class="btn acc" id="btnQr">生成名片码</button>
        </div>
      </div>
    </div>
  </div>
</div>
<script>
(function () {
  var toastTimer = null;
  var activeCat = "all";
  var allModes = [];
  var currentMode = "hub";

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
    return fetch(url, opts).then(function (r) { return r.json(); });
  }

  function jumpPort(port) {
    var host = window.location.hostname || "127.0.0.1";
    window.open(window.location.protocol + "//" + host + ":" + String(port) + "/", "_blank");
  }

  function renderModes() {
    var grid = document.getElementById("modeGrid");
    while (grid.firstChild) grid.removeChild(grid.firstChild);
    allModes.forEach(function (m) {
      if (activeCat !== "all" && m.category !== activeCat) return;
      var btn = document.createElement("button");
      btn.className = "tile" + (m.mode_id === currentMode ? " on" : "");
      var t = document.createElement("div");
      t.className = "t";
      t.textContent = m.title;
      var s = document.createElement("div");
      s.className = "s";
      s.textContent = m.subtitle;
      btn.appendChild(t);
      btn.appendChild(s);
      btn.addEventListener("click", function () {
        api("POST", "/api/mode", { mode: m.mode_id }).then(function (d) {
          if (d.ok) {
            currentMode = m.mode_id;
            showToast("已切换到：" + m.title);
            refresh();
          }
        });
      });
      grid.appendChild(btn);
    });
  }

  function renderCats(cats) {
    var box = document.getElementById("catTabs");
    while (box.firstChild) box.removeChild(box.firstChild);
    var items = [{ id: "all", name: "全部 24" }].concat(cats || []);
    items.forEach(function (c) {
      var b = document.createElement("button");
      b.className = "btn" + (activeCat === c.id ? " active" : "");
      b.textContent = c.name;
      b.addEventListener("click", function () {
        activeCat = c.id;
        renderCats(cats);
        renderModes();
      });
      box.appendChild(b);
    });
  }

  function refresh() {
    api("GET", "/api/status").then(function (d) {
      currentMode = d.mode || "hub";
      document.getElementById("kMode").textContent = d.mode_title || currentMode;
      document.getElementById("kMerit").textContent = String(d.merit || 0);
      document.getElementById("kPet").textContent = String(d.pet_affection || 0);
      document.getElementById("kBadge").textContent = String(d.badge_count || 4) + " 张";
      if (!allModes.length && Array.isArray(d.modes)) {
        allModes = d.modes;
        renderCats(d.categories || []);
      }
      renderModes();
    }).catch(function () {});
  }

  document.getElementById("jHome").addEventListener("click", function () { jumpPort(8787); });
  document.getElementById("jLock").addEventListener("click", function () { jumpPort(8788); });
  document.getElementById("jSky").addEventListener("click", function () { jumpPort(8785); });
  document.getElementById("jDive").addEventListener("click", function () { jumpPort(8786); });
  document.getElementById("btnHub").addEventListener("click", function () {
    api("POST", "/api/mode", { mode: "hub" }).then(function () { showToast("已返回泡泡首页"); refresh(); });
  });
  document.getElementById("btnPet").addEventListener("click", function () {
    api("POST", "/api/action", { action: "pet_head" }).then(function (d) { showToast(d.message || "好感 +2"); refresh(); });
  });
  document.getElementById("btnMuyu").addEventListener("click", function () {
    api("POST", "/api/action", { action: "muyu_strike" }).then(function (d) { showToast(d.message || "功德 +1"); refresh(); });
  });
  document.getElementById("btnSpin").addEventListener("click", function () {
    api("POST", "/api/action", { action: "food_spin" }).then(function (d) { showToast(d.message || "转盘启动"); refresh(); });
  });
  document.getElementById("btnNext").addEventListener("click", function () {
    api("POST", "/api/action", { action: "next_item" }).then(function (d) { showToast(d.message || "已切换"); refresh(); });
  });

  document.getElementById("btnMouth").addEventListener("click", function () {
    var v = document.getElementById("txtQuick").value.trim();
    if (!v) return showToast("先输入一句话吧");
    api("POST", "/api/mouthpiece", { headline: v }).then(function (d) { showToast(d.message || "嘴替已上屏"); refresh(); });
  });
  document.getElementById("btnDanmaku").addEventListener("click", function () {
    var v = document.getElementById("txtQuick").value.trim();
    if (!v) return showToast("先输入弹幕内容");
    api("POST", "/api/danmaku", { text: v }).then(function (d) { showToast(d.message || "弹幕已开滚"); refresh(); });
  });
  document.getElementById("btnTrans").addEventListener("click", function () {
    var v = document.getElementById("txtQuick").value.trim();
    if (!v) return showToast("先输入要翻译的句子");
    api("POST", "/api/translate", { source: v }).then(function (d) { showToast(d.message || "已上双语屏"); refresh(); });
  });
  document.getElementById("btnPrompt").addEventListener("click", function () {
    var v = document.getElementById("txtPrompt").value.trim();
    if (!v) return showToast("先粘贴提词稿");
    api("POST", "/api/teleprompter", { script: v }).then(function (d) { showToast(d.message || "提词稿已更新"); refresh(); });
  });
  document.getElementById("btnFood").addEventListener("click", function () {
    var v = document.getElementById("txtPrompt").value.trim();
    if (!v) return showToast("在上方框里输入菜名并用逗号隔开");
    var arr = v.split(/[，,\n]+/).map(function (x) { return x.trim(); }).filter(Boolean);
    api("POST", "/api/food", { options: arr }).then(function (d) { showToast(d.message || "菜单已更新"); refresh(); });
  });
  document.getElementById("btnQr").addEventListener("click", function () {
    var v = document.getElementById("txtQr").value.trim();
    if (!v) return showToast("输入二维码内容");
    api("POST", "/api/qrcode", { title: "自定义名片码", payload: v }).then(function (d) { showToast(d.message || "名片码已上屏"); refresh(); });
  });
  document.getElementById("btnUpload").addEventListener("click", function () {
    var inp = document.getElementById("badgeFile");
    if (!inp.files || !inp.files.length) return showToast("请先选择 JPG 或 PNG 图片");
    var file = inp.files[0];
    var reader = new FileReader();
    reader.onload = function () {
      var res = String(reader.result || "");
      var comma = res.indexOf(",");
      var b64 = comma >= 0 ? res.slice(comma + 1) : res;
      api("POST", "/api/badge/upload", { filename: file.name, data_b64: b64 }).then(function (d) {
        showToast(d.ok ? ("上传成功：" + d.id) : ("上传失败：" + (d.error || "格式不符")));
        refresh();
      });
    };
    reader.readAsDataURL(file);
  });

  refresh();
  setInterval(refresh, 3000);
})();
</script>
</body>
</html>
"""


class PineBubbleServer:
    """松果端 `:8789` 零 CDN 泡泡工坊 HTTP 控制器。"""

    def __init__(
        self,
        *,
        on_status: Callable[[], Dict[str, Any]],
        on_command: Callable[[str, Dict[str, Any]], Dict[str, Any]],
        host: str = DEFAULT_HOST,
        port: int = DEFAULT_PORT,
    ) -> None:
        self.on_status = on_status
        self.on_command = on_command
        self.host = host
        self.port = int(port)
        self._httpd: Optional[ThreadingHTTPServer] = None
        self._thread: Optional[threading.Thread] = None

    def start(self) -> int:
        if self._httpd is not None:
            return self.port
        parent = self

        class Handler(BaseHTTPRequestHandler):
            def log_message(self, fmt: str, *args: Any) -> None:  # noqa: ARG002
                return

            def _send_json(self, code: int, payload: Dict[str, Any]) -> None:
                raw = json.dumps(payload, ensure_ascii=False).encode("utf-8")
                self.send_response(code)
                self.send_header("Content-Type", "application/json; charset=utf-8")
                self.send_header("Content-Length", str(len(raw)))
                self.end_headers()
                self.wfile.write(raw)

            def _read_json(self) -> Dict[str, Any]:
                length = int(self.headers.get("Content-Length", "0") or "0")
                if length <= 0:
                    return {}
                if length > MAX_JSON_BYTES:
                    raise ValueError("请求体超过限制")
                body = self.rfile.read(length)
                data = json.loads(body.decode("utf-8"))
                if not isinstance(data, dict):
                    raise ValueError("JSON 必须为对象")
                return data

            def do_GET(self) -> None:
                path = self.path.split("?", 1)[0]
                if path in ("/", "/index.html"):
                    raw = BUBBLE_HTML.encode("utf-8")
                    self.send_response(200)
                    self.send_header("Content-Type", "text/html; charset=utf-8")
                    self.send_header("Content-Length", str(len(raw)))
                    self.end_headers()
                    self.wfile.write(raw)
                    return
                if path == "/api/status":
                    self._send_json(200, parent.on_status())
                    return
                self._send_json(404, {"ok": False, "error": "not found"})

            def do_POST(self) -> None:
                path = self.path.split("?", 1)[0]
                try:
                    data = self._read_json()
                except Exception as exc:
                    self._send_json(400, {"ok": False, "error": str(exc)})
                    return
                if path == "/api/badge/upload":
                    try:
                        b64 = str(data.get("data_b64") or "")
                        raw = base64.b64decode(b64, validate=True)
                        res = parent.on_command("badge_upload", {"filename": str(data.get("filename") or "badge.jpg"), "raw": raw})
                        self._send_json(200 if res.get("ok") else 400, res)
                    except Exception as exc:
                        self._send_json(400, {"ok": False, "error": f"图片解码失败: {exc}"})
                    return

                route_map = {
                    "/api/mode": "mode",
                    "/api/action": "action",
                    "/api/mouthpiece": "mouthpiece",
                    "/api/danmaku": "danmaku",
                    "/api/teleprompter": "teleprompter",
                    "/api/translate": "translate",
                    "/api/food": "food",
                    "/api/qrcode": "qrcode",
                    "/api/pc_stats": "pc_stats",
                    "/api/ticker": "ticker",
                }
                cmd = route_map.get(path)
                if not cmd:
                    self._send_json(404, {"ok": False, "error": "unknown endpoint"})
                    return
                try:
                    res = parent.on_command(cmd, data)
                    self._send_json(200 if res.get("ok", True) else 400, res)
                except Exception as exc:
                    self._send_json(400, {"ok": False, "error": str(exc)})

        for candidate in (self.port, self.port + 10, 0):
            try:
                self._httpd = ThreadingHTTPServer((self.host, candidate), Handler)
                self.port = int(self._httpd.server_address[1])
                break
            except OSError:
                continue
        if self._httpd is None:
            raise OSError(f"无法监听端口 {self.port}")
        self._thread = threading.Thread(target=self._httpd.serve_forever, name="pinebubble-http", daemon=True)
        self._thread.start()
        return self.port

    def stop(self) -> None:
        if self._httpd is not None:
            try:
                self._httpd.shutdown()
                self._httpd.server_close()
            except Exception:
                pass
            self._httpd = None
        self._thread = None
