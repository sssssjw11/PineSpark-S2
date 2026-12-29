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

from pinecore.web_theme import (
    MATRIX_NAV_JS,
    build_base_css,
    build_footer_html,
    build_header_html,
)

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


_BUBBLE_EXTRA_CSS = r"""
.bb-grid { display: grid; grid-template-columns: 1.15fr 1fr; gap: 14px; }
.bb-modes { display: grid; grid-template-columns: repeat(auto-fill, minmax(128px, 1fr)); gap: 8px; }
.bb-tile {
  position: relative;
  border: 1px solid var(--hairline);
  background: var(--bg-elevated);
  color: var(--ink-primary);
  border-radius: var(--r-inner);
  padding: 10px 11px;
  text-align: left;
  cursor: pointer;
  display: flex;
  flex-direction: column;
  gap: 3px;
  font-family: var(--font-sans);
  box-shadow: var(--specular-top);
  transition: border-color 0.14s ease, background 0.14s ease;
}
.bb-tile:hover { background: var(--bg-hover); border-color: var(--hairline-hi); }
.bb-tile.is-active { background: var(--accent-soft); border-color: var(--accent-border); }
.bb-tile-head { display: flex; align-items: center; gap: 6px; font-size: 14px; font-weight: 600; color: var(--ink-primary); }
.bb-tile-dot { width: 6px; height: 6px; border-radius: 50%; background: var(--hairline-hi); flex-shrink: 0; }
.bb-tile.is-active .bb-tile-dot { background: var(--accent); }
.bb-tile-sub { font-size: 12px; color: var(--ink-secondary); line-height: 1.4; }
.bb-tabs { display: flex; flex-wrap: wrap; gap: 6px; margin-bottom: 10px; }
.bb-form { display: flex; flex-direction: column; gap: 14px; }
.bb-field { display: flex; flex-direction: column; gap: 6px; }
.bb-label { font-size: 13px; font-weight: 500; color: var(--ink-secondary); }
.bb-file-row { display: flex; flex-wrap: wrap; align-items: center; gap: 8px; }
.bb-file-input { position: absolute; width: 1px; height: 1px; opacity: 0; overflow: hidden; }
.bb-file-input:focus-visible + label { outline: 2px solid var(--accent); outline-offset: 2px; }
.bb-file-name { font-size: 13px; color: var(--ink-secondary); }
.bb-divider { height: 1px; background: var(--hairline); }
.bb-divider-gap { margin: 14px 0 12px; }
.bb-sec-h2 { margin: 0; font-size: 14px; }
.bb-cat-meta { font-size: 12px; color: var(--ink-muted); font-weight: 500; }
.bb-grow { flex: 1; min-width: 180px; }
@media(max-width:860px) { .bb-grid { grid-template-columns: 1fr; } }
"""

BUBBLE_HTML = (
    '<!doctype html><html lang="zh-CN"><head><meta charset="utf-8" />'
    '<meta name="viewport" content="width=device-width,initial-scale=1" />'
    "<title>PineBubble · 24合一潮玩泡泡工坊</title>"
    f"<style>{build_base_css('pinebubble', _BUBBLE_EXTRA_CSS)}</style>"
    "</head><body>"
    '<div class="ps-toast" id="toast" role="status" aria-live="polite"></div>'
    '<div class="ps-wrap">'
    + build_header_html(
        "pinebubble",
        "PineBubble · 24 合一潮玩工坊",
        subtitle="OPPO Bubble 社区爆改合集与松果真机传感器融合控制台",
        badge_id="modePill",
        badge_text="泡泡首页",
        dot_id="modeDot",
    )
    + r"""
  <section class="ps-kpi-grid" aria-label="实时状态概览">
    <div class="ps-kpi"><div class="ps-kpi-label">当前玩法</div><div class="ps-kpi-val" id="kMode">泡泡首页</div></div>
    <div class="ps-kpi"><div class="ps-kpi-label">累计功德</div><div class="ps-kpi-val" id="kMerit">0</div></div>
    <div class="ps-kpi"><div class="ps-kpi-label">萌宠好感</div><div class="ps-kpi-val" id="kPet">20</div></div>
    <div class="ps-kpi"><div class="ps-kpi-label">痛屏素材</div><div class="ps-kpi-val" id="kBadge">4 张</div></div>
  </section>

  <main class="bb-grid">
    <section class="ps-panel">
      <div class="ps-sec-title">
        <h2 class="ps-sec-lead bb-sec-h2">24 合一模式遥控</h2>
        <span class="bb-cat-meta" id="catHint">全部 24 项</span>
      </div>
      <div class="bb-tabs" id="catTabs"></div>
      <div class="bb-modes" id="modeGrid"></div>
      <div class="bb-divider bb-divider-gap"></div>
      <div class="ps-row">
        <button type="button" class="ps-btn ps-btn--sm" id="btnHub">回首页</button>
        <button type="button" class="ps-btn ps-btn--sm" id="btnPet">撸泡泡酱 +2</button>
        <button type="button" class="ps-btn ps-btn--sm" id="btnMuyu">敲木鱼 +1</button>
        <button type="button" class="ps-btn ps-btn--sm" id="btnSpin">摇吃啥转盘</button>
        <button type="button" class="ps-btn ps-btn--sm" id="btnNext">切换下一张</button>
      </div>
    </section>

    <section class="ps-panel">
      <h2 class="ps-sec-title"><span class="ps-sec-lead">自定义上屏工坊</span></h2>
      <div class="bb-form">
        <div class="bb-field">
          <label class="bb-label" for="badgeFile">1. 电子吧唧痛屏图片（JPG / PNG）</label>
          <div class="bb-file-row">
            <input class="bb-file-input" type="file" id="badgeFile" accept="image/png,image/jpeg" />
            <label class="ps-btn ps-btn--sm" for="badgeFile">选择图片</label>
            <span class="bb-file-name" id="filePicked">未选择文件</span>
            <button type="button" class="ps-btn ps-btn--primary ps-btn--sm" id="btnUpload">上传上屏</button>
          </div>
        </div>
        <div class="bb-divider"></div>
        <div class="bb-field">
          <label class="bb-label" for="txtQuick">2. 电子嘴替 / 手持弹幕 / 双语翻译</label>
          <input class="ps-input" type="text" id="txtQuick" placeholder="输入一句宣言、弹幕或要翻译的短句" />
          <div class="ps-row">
            <button type="button" class="ps-btn ps-btn--sm" id="btnMouth">设为嘴替</button>
            <button type="button" class="ps-btn ps-btn--sm" id="btnDanmaku">发手持弹幕</button>
            <button type="button" class="ps-btn ps-btn--sm" id="btnTrans">双语大字翻译</button>
          </div>
        </div>
        <div class="bb-divider"></div>
        <div class="bb-field">
          <label class="bb-label" for="txtPrompt">3. 口播提词稿（说话滚动，停顿悬停）</label>
          <textarea class="ps-textarea" id="txtPrompt" placeholder="粘贴你的口播台词，推送后自动切换到提词器"></textarea>
          <div class="ps-row">
            <button type="button" class="ps-btn ps-btn--sm" id="btnPrompt">推送提词稿</button>
          </div>
        </div>
        <div class="bb-divider"></div>
        <div class="bb-field">
          <label class="bb-label" for="txtFood">4. 今天吃啥菜单（逗号隔开）</label>
          <div class="ps-row">
            <input class="ps-input bb-grow" type="text" id="txtFood" placeholder="如：火锅，烤肉，拉面，轻食" />
            <button type="button" class="ps-btn ps-btn--sm" id="btnFood">更新并开转</button>
          </div>
        </div>
        <div class="bb-divider"></div>
        <div class="bb-field">
          <label class="bb-label" for="txtQr">5. 自定义名片二维码</label>
          <div class="ps-row">
            <input class="ps-input bb-grow" type="text" id="txtQr" placeholder="输入网址、微信号或文本" />
            <button type="button" class="ps-btn ps-btn--sm" id="btnQr">生成名片码</button>
          </div>
        </div>
      </div>
    </section>
  </main>
"""
    + build_footer_html("pinebubble")
    + '</div><script>'
    + MATRIX_NAV_JS
    + r"""
(function () {
  var toastTimer = null;
  var activeCat = "all";
  var allModes = [];
  var allCats = [];
  var currentMode = "hub";
  var tileNodes = {};
  var catBuilt = false;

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

  function syncActiveTiles() {
    Object.keys(tileNodes).forEach(function (mid) {
      var node = tileNodes[mid];
      var isOn = mid === currentMode;
      node.className = isOn ? "bb-tile is-active" : "bb-tile";
      node.setAttribute("aria-pressed", isOn ? "true" : "false");
    });
  }

  function buildModeGrid() {
    var grid = document.getElementById("modeGrid");
    while (grid.firstChild) grid.removeChild(grid.firstChild);
    tileNodes = {};
    var visibleCount = 0;
    allModes.forEach(function (m) {
      if (activeCat !== "all" && m.category !== activeCat) return;
      visibleCount += 1;
      var btn = document.createElement("button");
      btn.type = "button";
      btn.className = "bb-tile";
      var head = document.createElement("div");
      head.className = "bb-tile-head";
      var dot = document.createElement("span");
      dot.className = "bb-tile-dot";
      var title = document.createElement("span");
      title.textContent = m.title;
      head.appendChild(dot);
      head.appendChild(title);
      var sub = document.createElement("div");
      sub.className = "bb-tile-sub";
      sub.textContent = m.subtitle;
      btn.appendChild(head);
      btn.appendChild(sub);
      btn.addEventListener("click", function () {
        api("POST", "/api/mode", { mode: m.mode_id }).then(function (d) {
          if (d.ok) {
            currentMode = m.mode_id;
            syncActiveTiles();
            showToast("已切换到：" + m.title);
            refresh();
          }
        }).catch(function () { showToast("切换失败，请检查板端连接"); });
      });
      tileNodes[m.mode_id] = btn;
      grid.appendChild(btn);
    });
    document.getElementById("catHint").textContent = "显示 " + visibleCount + " 项";
    syncActiveTiles();
  }

  function buildCatTabs() {
    var box = document.getElementById("catTabs");
    while (box.firstChild) box.removeChild(box.firstChild);
    var items = [{ id: "all", name: "全部 24" }].concat(allCats);
    items.forEach(function (c) {
      var b = document.createElement("button");
      b.type = "button";
      b.className = activeCat === c.id ? "ps-btn ps-btn--active ps-btn--sm" : "ps-btn ps-btn--ghost ps-btn--sm";
      b.textContent = c.name;
      b.addEventListener("click", function () {
        activeCat = c.id;
        buildCatTabs();
        buildModeGrid();
      });
      box.appendChild(b);
    });
    catBuilt = true;
  }

  function refresh() {
    api("GET", "/api/status").then(function (d) {
      currentMode = d.mode || "hub";
      var modeLabel = d.mode_title || currentMode;
      document.getElementById("kMode").textContent = modeLabel;
      document.getElementById("modePill").textContent = modeLabel;
      document.getElementById("kMerit").textContent = String(d.merit || 0);
      document.getElementById("kPet").textContent = String(d.pet_affection || 0);
      document.getElementById("kBadge").textContent = String(d.badge_count || 4) + " 张";
      if (!allModes.length && Array.isArray(d.modes)) {
        allModes = d.modes;
        allCats = d.categories || [];
        if (!catBuilt) buildCatTabs();
        buildModeGrid();
      } else {
        syncActiveTiles();
      }
    }).catch(function () {
      document.getElementById("modePill").textContent = "离线";
    });
  }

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
    api("POST", "/api/action", { action: "food_spin" }).then(function (d) { showToast(d.message || "转盘已启动"); refresh(); });
  });
  document.getElementById("btnNext").addEventListener("click", function () {
    api("POST", "/api/action", { action: "next_item" }).then(function (d) { showToast(d.message || "已切换"); refresh(); });
  });

  document.getElementById("badgeFile").addEventListener("change", function (e) {
    var files = e.target.files;
    document.getElementById("filePicked").textContent = (files && files.length) ? files[0].name : "未选择文件";
  });

  document.getElementById("btnMouth").addEventListener("click", function () {
    var v = document.getElementById("txtQuick").value.trim();
    if (!v) return showToast("先输入一句话");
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
    var v = document.getElementById("txtFood").value.trim();
    if (!v) return showToast("输入菜名并以逗号隔开");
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
</script></body></html>"""
)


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
