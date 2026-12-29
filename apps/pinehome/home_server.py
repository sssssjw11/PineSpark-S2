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
    from pinecore.web_theme import MATRIX_NAV_JS, build_base_css, build_footer_html, build_header_html
except ImportError:  # pragma: no cover
    import sys
    from pathlib import Path

    _root = Path(__file__).resolve().parent.parent.parent
    if str(_root) not in sys.path:
        sys.path.insert(0, str(_root))
    from pinecore.mijia_bridge import MijiaBridge  # noqa: E402
    from pinecore.qr_matrix import encode_qr_matrix  # noqa: E402
    from pinecore.web_theme import MATRIX_NAV_JS, build_base_css, build_footer_html, build_header_html  # noqa: E402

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


_HOME_EXTRA_CSS = r"""
.ph-status-strip {
  display: flex;
  flex-wrap: wrap;
  align-items: center;
  justify-content: space-between;
  gap: 8px 12px;
  padding: 10px 14px;
}
.ph-status-left, .ph-status-right {
  display: flex;
  flex-wrap: wrap;
  align-items: center;
  gap: 8px;
}
.ph-nl-row { display: flex; flex-wrap: wrap; align-items: center; gap: 8px; }
.ph-nl-input { flex: 1; min-width: 220px; }
.ph-grid-main { display: grid; grid-template-columns: 296px minmax(0, 1fr); gap: 14px; align-items: start; }
.ph-stack { display: flex; flex-direction: column; gap: 14px; min-width: 0; }
.ph-qrbox {
  background: var(--qr-paper);
  border-radius: var(--r-inner);
  padding: 12px;
  display: flex;
  align-items: center;
  justify-content: center;
  min-height: 228px;
}
.ph-qrbox svg { width: 204px; height: 204px; display: block; }
.ph-qr-placeholder { font-size: 13px; color: var(--bg-canvas); text-align: center; }
.ph-qr-msg { margin: 10px 0 12px; font-size: 13px; color: var(--ink-secondary); line-height: 1.5; }
.ph-rooms { display: flex; flex-wrap: wrap; gap: 6px; margin-bottom: 12px; }
.ph-dev-grid { display: grid; grid-template-columns: repeat(auto-fill, minmax(220px, 1fr)); gap: 10px; }
.ph-dev {
  background: var(--bg-elevated);
  border: 1px solid var(--hairline);
  border-radius: var(--r-inner);
  padding: 12px;
  display: flex;
  flex-direction: column;
  gap: 8px;
  box-shadow: var(--specular-top);
  transition: border-color 0.14s ease, background 0.14s ease;
}
.ph-dev.is-on { border-color: var(--accent-border); background: var(--accent-soft); }
.ph-dev.is-confirm { border-color: var(--warn-border); }
.ph-dev.is-blocked { border-color: var(--danger-border); }
.ph-dev-head { display: flex; justify-content: space-between; align-items: center; gap: 8px; }
.ph-dev-name { font-size: 14px; font-weight: 600; color: var(--ink-primary); }
.ph-dev-meta { font-size: 12px; color: var(--ink-secondary); }
.ph-slider-meta { display: flex; justify-content: space-between; font-size: 12px; color: var(--ink-secondary); }
.ph-range { width: 100%; accent-color: var(--accent); cursor: pointer; }
.ph-scene-grid { display: grid; grid-template-columns: repeat(auto-fill, minmax(176px, 1fr)); gap: 10px; }
.ph-log { display: flex; flex-direction: column; gap: 6px; max-height: 220px; overflow: auto; }
.ph-log-item {
  font-size: 13px;
  background: var(--bg-inset);
  border: 1px solid var(--hairline);
  border-left: 2px solid var(--accent);
  padding: 7px 10px;
  border-radius: var(--r-control);
  color: var(--ink-primary);
}
.ph-log-item.is-err { border-left-color: var(--danger); color: var(--danger); }
.ph-log-evt { font-family: var(--font-mono); font-size: 12px; color: var(--ink-muted); margin-right: 6px; }
.ph-modal {
  position: fixed;
  inset: 0;
  background: var(--bg-overlay);
  display: none;
  align-items: center;
  justify-content: center;
  padding: 18px;
  z-index: 120;
}
.ph-modal.is-open { display: flex; }
.ph-modal-card {
  width: min(420px, 100%);
  background: var(--bg-surface);
  border: 1px solid var(--hairline-hi);
  border-radius: var(--r-panel);
  padding: 18px;
  box-shadow: var(--specular-top), 0 20px 50px rgba(0, 0, 0, 0.55);
  display: flex;
  flex-direction: column;
  gap: 12px;
}
.ph-modal-title { margin: 0; font-size: 16px; font-weight: 700; color: var(--ink-primary); }
.ph-modal-desc { margin: 0; font-size: 14px; color: var(--ink-secondary); line-height: 1.6; }
.ph-modal-actions { display: flex; justify-content: flex-end; gap: 8px; }
.ph-h2 { margin: 0; font-size: 14px; font-weight: 600; }
.ph-chips { display: flex; flex-wrap: wrap; gap: 6px; margin-top: 10px; }
@media(max-width:860px) { .ph-grid-main { grid-template-columns: 1fr; } }
"""

HOME_HTML = (
    '<!doctype html><html lang="zh-CN"><head><meta charset="utf-8" />'
    '<meta name="viewport" content="width=device-width,initial-scale=1" />'
    "<title>PineHome · 米家空间控制台</title>"
    f"<style>{build_base_css('pinehome', _HOME_EXTRA_CSS)}</style>"
    "</head><body>"
    '<div class="ps-toast" id="toast" role="status" aria-live="polite"></div>'
    '<div class="ph-modal" id="confirmModal" role="dialog" aria-modal="true" aria-labelledby="confirmTitle">'
    '<div class="ph-modal-card">'
    '<h2 class="ph-modal-title" id="confirmTitle">需要人工确认</h2>'
    '<p class="ph-modal-desc" id="confirmDesc">该操作涉及敏感或高危设备，请确认是否继续。</p>'
    '<div class="ph-modal-actions">'
    '<button type="button" class="ps-btn ps-btn--ghost" id="confirmCancelBtn">取消</button>'
    '<button type="button" class="ps-btn ps-btn--danger" id="confirmOkBtn">确认执行</button>'
    "</div></div></div>"
    '<div class="ps-wrap">'
    + build_header_html(
        "pinehome",
        "PineHome · 米家空间控制台",
        subtitle="扫码直连米家云端与松果板端甩机联动 · 高危安防操作强制显式二次确认",
        badge_id="modeBadge",
        badge_text="演示全屋",
        dot_id="modeDot",
    )
    + r"""
  <section class="ps-panel ph-status-strip" aria-label="账号与同步状态">
    <div class="ph-status-left">
      <span class="ps-pill" id="userLabel">未绑定账号</span>
      <span class="ps-muted" id="summaryStats">0 台设备 · 0 个场景</span>
    </div>
    <div class="ph-status-right">
      <button type="button" class="ps-btn ps-btn--sm" id="syncBtn">同步设备</button>
      <button type="button" class="ps-btn ps-btn--sm ps-btn--danger" id="logoutBtn">退出绑定</button>
    </div>
  </section>

  <section class="ps-panel" aria-label="自然语言全屋指令">
    <div class="ph-nl-row">
      <input type="text" class="ps-input ph-nl-input" id="nlInput" placeholder="输入自然语言指令：客厅灯 40% / 客厅空调 24度 / 影院观影 / 打开门锁" />
      <button type="button" class="ps-btn ps-btn--primary" id="nlRunBtn">执行指令</button>
    </div>
    <div class="ph-chips">
      <button type="button" class="ps-btn ps-btn--sm ps-btn--ghost" data-nl="客厅灯 40%">客厅灯 40%</button>
      <button type="button" class="ps-btn ps-btn--sm ps-btn--ghost" data-nl="客厅空调 24度">空调 24°C</button>
      <button type="button" class="ps-btn ps-btn--sm ps-btn--ghost" data-nl="影院观影">影院观影</button>
      <button type="button" class="ps-btn ps-btn--sm ps-btn--danger" data-nl="打开门锁">验门锁拦截</button>
    </div>
  </section>

  <main class="ph-grid-main">
    <section class="ps-panel" aria-label="米家 App 扫码登录">
      <div class="ps-sec-title"><h2 class="ps-sec-lead ph-h2">米家 App 扫码登录</h2></div>
      <div class="ph-qrbox" id="qrBox"><span class="ph-qr-placeholder">点击下方按钮生成米家二维码</span></div>
      <p class="ph-qr-msg" id="qrMsg">支持手机米家 App 扫码绑定，会话凭据仅以 0600 权限保存在本机。</p>
      <button type="button" class="ps-btn ps-btn--sm" id="qrStartBtn">生成 / 刷新二维码</button>
    </section>

    <div class="ph-stack">
      <section class="ps-panel" aria-label="房间与设备控制">
        <div class="ps-sec-title"><h2 class="ps-sec-lead ph-h2">房间与设备控制</h2><span class="ps-muted ps-mono" id="roomCount">0 项</span></div>
        <div class="ph-rooms" id="roomTabs"></div>
        <div class="ph-dev-grid" id="devGrid"></div>
      </section>

      <section class="ps-panel" aria-label="一键场景与甩机绑定">
        <div class="ps-sec-title"><h2 class="ps-sec-lead ph-h2">一键场景与松果甩机绑定</h2></div>
        <div class="ph-scene-grid" id="sceneGrid"></div>
      </section>
    </div>
  </main>

  <section class="ps-panel" aria-label="安全审计日志">
    <div class="ps-sec-title"><h2 class="ps-sec-lead ph-h2">安全审计日志</h2><span class="ps-muted">最近 18 条</span></div>
    <div class="ph-log" id="auditLog"></div>
  </section>
"""
    + build_footer_html("pinehome")
    + r"""
</div>
<script>
"""
    + MATRIX_NAV_JS
    + r"""
(function () {
  var currentRoom = "全部";
  var lastState = null;
  var pendingConfirmAction = null;
  var isDraggingRange = false;
  var CAT_ZH = { light: "灯具", ac: "空调", curtain: "窗帘", fan: "风扇", plug: "插座", lock: "门锁", sensor: "传感器", switch: "开关" };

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

  function openConfirm(title, desc, onConfirm) {
    pendingConfirmAction = onConfirm;
    document.getElementById("confirmTitle").textContent = String(title || "需要人工确认");
    document.getElementById("confirmDesc").textContent = String(desc || "确认执行该受保护操作？");
    document.getElementById("confirmModal").classList.add("is-open");
    document.getElementById("confirmCancelBtn").focus();
  }

  function closeConfirm() {
    pendingConfirmAction = null;
    document.getElementById("confirmModal").classList.remove("is-open");
  }

  document.getElementById("confirmCancelBtn").addEventListener("click", closeConfirm);
  document.getElementById("confirmOkBtn").addEventListener("click", function () {
    var fn = pendingConfirmAction;
    closeConfirm();
    if (fn) fn();
  });
  document.getElementById("confirmModal").addEventListener("click", function (e) {
    if (e.target === e.currentTarget) closeConfirm();
  });
  document.addEventListener("keydown", function (e) {
    if (e.key === "Escape" && pendingConfirmAction) closeConfirm();
  });

  function renderQrSvg(rows) {
    var box = document.getElementById("qrBox");
    clearNode(box);
    if (!rows || !rows.length) {
      box.appendChild(el("span", "ph-qr-placeholder", "点击下方按钮生成米家二维码"));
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
    bg.setAttribute("fill", "#eef2f6");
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
    path.setAttribute("fill", "#0b0e14");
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

  function doDeviceControl(dev, action, value, confirmed) {
    apiJson("POST", "/api/device/control", { did: dev.did, action: action, value: value, confirmed: Boolean(confirmed) })
      .then(function (res) {
        showToast(res.data.message || "已发送");
        fetchState(true);
      })
      .catch(function () { showToast("请求失败"); });
  }

  function sendControl(dev, action, value) {
    if (dev.risk_level === "blocked") {
      openConfirm("高危安防确认", "高危安防设备「" + dev.name + "」受安全锁保护，确认执行操作？", function () {
        doDeviceControl(dev, action, value, true);
      });
      return;
    }
    if (dev.risk_level === "confirm") {
      openConfirm("敏感设备确认", "敏感设备「" + dev.name + "」需要二次确认，继续操作？", function () {
        doDeviceControl(dev, action, value, true);
      });
      return;
    }
    doDeviceControl(dev, action, value, false);
  }

  function doRunScene(sc, confirmed) {
    apiJson("POST", "/api/scene/run", { scene_id: sc.scene_id, confirmed: Boolean(confirmed) })
      .then(function (res) {
        showToast(res.data.message || "场景已执行");
        fetchState();
      })
      .catch(function () { showToast("请求失败"); });
  }

  function runScene(sc) {
    if (sc.risk_level !== "safe") {
      openConfirm("场景执行确认", "场景「" + sc.name + "」涉及受保护动作，确认继续执行？", function () {
        doRunScene(sc, true);
      });
      return;
    }
    doRunScene(sc, false);
  }

  function bindShake(sc) {
    apiJson("POST", "/api/shake_scene", { scene_id: sc.scene_id })
      .then(function (res) {
        showToast(res.data.message || "已更新甩机绑定");
        fetchState();
      });
  }

  function renderState(st, forceRebuild) {
    lastState = st;
    var badgeWrap = document.getElementById("modeBadgeWrap");
    var badge = document.getElementById("modeBadge");
    var modeDot = document.getElementById("modeDot");
    if (badge) badge.textContent = st.is_live ? "真实米家" : "演示全屋";
    if (badgeWrap) badgeWrap.className = st.is_live ? "ps-pill ps-pill--ok" : "ps-pill ps-pill--accent";
    if (modeDot) modeDot.className = st.is_live ? "ps-dot ps-dot--ok" : "ps-dot";

    var userLabel = document.getElementById("userLabel");
    userLabel.textContent = st.session && st.session.valid ? ("账号 " + st.session.user_id_masked) : "未绑定账号";
    var devs = st.devices || [];
    var scenes = st.scenes || [];
    document.getElementById("summaryStats").textContent = devs.length + " 台设备 · " + scenes.length + " 个场景";

    if (st.qr_matrix && st.qr_matrix.length) {
      renderQrSvg(st.qr_matrix);
    }
    var qrMsg = document.getElementById("qrMsg");
    if (st.qr) {
      qrMsg.textContent = st.qr.message + "（剩余 " + st.qr.remaining_sec + "s）";
    } else if (st.is_live) {
      qrMsg.textContent = "已连接真实米家云端，可随时同步设备或退出绑定。";
    }

    var grid = document.getElementById("devGrid");
    var roomTabs = document.getElementById("roomTabs");
    var scGrid = document.getElementById("sceneGrid");
    var activeEl = document.activeElement;
    var holdDom = !forceRebuild && (
      isDraggingRange ||
      (grid && activeEl && grid.contains(activeEl)) ||
      (roomTabs && activeEl && roomTabs.contains(activeEl)) ||
      (scGrid && activeEl && scGrid.contains(activeEl))
    );

    if (!holdDom) {
      clearNode(roomTabs);
      var rooms = ["全部"].concat(st.rooms || []);
      rooms.forEach(function (rm) {
        var b = el("button", rm === currentRoom ? "ps-btn ps-btn--sm ps-btn--active" : "ps-btn ps-btn--sm ps-btn--ghost", rm);
        b.type = "button";
        b.addEventListener("click", function () { currentRoom = rm; renderState(lastState, true); });
        roomTabs.appendChild(b);
      });

      clearNode(grid);
      var visibleCount = 0;
      devs.forEach(function (dev) {
        if (currentRoom !== "全部" && dev.room_name !== currentRoom) return;
        visibleCount++;
        var stateCls = dev.risk_level !== "safe" ? ("is-" + dev.risk_level) : (dev.power_on ? "is-on" : "");
        var card = el("div", "ph-dev " + stateCls);
        var head = el("div", "ph-dev-head");
        head.appendChild(el("span", "ph-dev-name", dev.name));
        var rkCls = dev.risk_level === "blocked" ? "ps-pill ps-pill--danger" : (dev.risk_level === "confirm" ? "ps-pill ps-pill--warn" : (dev.power_on ? "ps-pill ps-pill--ok" : "ps-pill"));
        var rkText = dev.risk_level === "blocked" ? "高危锁" : (dev.risk_level === "confirm" ? "需确认" : (dev.power_on ? "已开" : "已关"));
        head.appendChild(el("span", rkCls, rkText));
        card.appendChild(head);
        var catZh = CAT_ZH[dev.category] || dev.category;
        card.appendChild(el("div", "ph-dev-meta", dev.room_name + " · " + catZh));

        var ctrl = el("div", "ps-row");
        var tgCls = dev.risk_level === "blocked" ? "ps-btn ps-btn--sm ps-btn--danger" : (dev.power_on ? "ps-btn ps-btn--sm ps-btn--active" : "ps-btn ps-btn--sm");
        var tg = el("button", tgCls, dev.power_on ? "关闭" : "开启");
        tg.type = "button";
        tg.addEventListener("click", function () { sendControl(dev, "toggle", null); });
        ctrl.appendChild(tg);
        card.appendChild(ctrl);

        if (dev.category === "light" && dev.brightness !== null && dev.brightness !== undefined) {
          var sMeta = el("div", "ph-slider-meta");
          sMeta.appendChild(el("span", "", "亮度"));
          var sVal = el("span", "ps-mono", dev.brightness + "%");
          sMeta.appendChild(sVal);
          var sl = el("input", "ph-range");
          sl.type = "range"; sl.min = "1"; sl.max = "100"; sl.value = String(dev.brightness);
          sl.addEventListener("pointerdown", function () { isDraggingRange = true; });
          sl.addEventListener("pointerup", function () { isDraggingRange = false; });
          sl.addEventListener("blur", function () { isDraggingRange = false; });
          sl.addEventListener("input", function () { isDraggingRange = true; sVal.textContent = sl.value + "%"; });
          sl.addEventListener("change", function () { isDraggingRange = false; sendControl(dev, "set_brightness", Number(sl.value)); });
          card.appendChild(sMeta);
          card.appendChild(sl);
        } else if (dev.category === "ac" && dev.temperature !== null && dev.temperature !== undefined) {
          var tRow = el("div", "ps-row");
          tRow.appendChild(el("span", "ph-dev-meta ps-mono", "目标 " + dev.temperature + "°C"));
          var dn = el("button", "ps-btn ps-btn--sm", "-1°C");
          dn.type = "button";
          dn.addEventListener("click", function () { sendControl(dev, "delta_temp", -1); });
          var up = el("button", "ps-btn ps-btn--sm", "+1°C");
          up.type = "button";
          up.addEventListener("click", function () { sendControl(dev, "delta_temp", 1); });
          tRow.appendChild(dn); tRow.appendChild(up);
          card.appendChild(tRow);
        } else if (dev.category === "curtain") {
          var cRow = el("div", "ps-row");
          var op = el("button", "ps-btn ps-btn--sm", "拉开");
          op.type = "button";
          op.addEventListener("click", function () { sendControl(dev, "curtain_open", null); });
          var cl = el("button", "ps-btn ps-btn--sm", "关闭");
          cl.type = "button";
          cl.addEventListener("click", function () { sendControl(dev, "curtain_close", null); });
          cRow.appendChild(op); cRow.appendChild(cl);
          card.appendChild(cRow);
        }
        grid.appendChild(card);
      });
      document.getElementById("roomCount").textContent = visibleCount + " 项";
      if (!visibleCount) {
        grid.appendChild(el("div", "ps-empty", "当前房间暂无可控设备"));
      }

      clearNode(scGrid);
      if (!scenes.length) {
        scGrid.appendChild(el("div", "ps-empty", "暂无可用场景，可先点击顶部「同步设备」"));
      }
      scenes.forEach(function (sc) {
        var box = el("div", "ph-dev " + (sc.risk_level !== "safe" ? ("is-" + sc.risk_level) : ""));
        box.appendChild(el("div", "ph-dev-name", sc.name));
        var actRow = el("div", "ps-row");
        var runBtn = el("button", sc.risk_level === "safe" ? "ps-btn ps-btn--sm" : "ps-btn ps-btn--sm ps-btn--danger", "执行");
        runBtn.type = "button";
        runBtn.addEventListener("click", function () { runScene(sc); });
        actRow.appendChild(runBtn);
        if (sc.risk_level === "safe") {
          var bound = st.shake_scene_id === sc.scene_id;
          var sb = el("button", bound ? "ps-btn ps-btn--sm ps-btn--active" : "ps-btn ps-btn--sm ps-btn--ghost", bound ? "已绑甩机" : "绑甩机");
          sb.type = "button";
          sb.addEventListener("click", function () { bindShake(sc); });
          actRow.appendChild(sb);
        }
        box.appendChild(actRow);
        scGrid.appendChild(box);
      });
    }

    var logEl = document.getElementById("auditLog");
    clearNode(logEl);
    var items = (st.audit_log || []).slice(-18).reverse();
    if (!items.length) {
      logEl.appendChild(el("div", "ps-empty", "暂无安全审计记录"));
    }
    items.forEach(function (it) {
      var row = el("div", it.ok ? "ph-log-item" : "ph-log-item is-err");
      row.appendChild(el("span", "ph-log-evt", "[" + it.event + "]"));
      row.appendChild(document.createTextNode(String(it.message || "")));
      logEl.appendChild(row);
    });
  }

  function fetchState(forceRebuild) {
    apiJson("GET", "/api/state").then(function (res) {
      if (res.status === 200) renderState(res.data, Boolean(forceRebuild));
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

  function runNatural(text, confirmed) {
    var t = String(text || "").trim();
    if (!t) { showToast("请输入指令"); return; }
    apiJson("POST", "/api/command", { text: t, confirmed: Boolean(confirmed) }).then(function (res) {
      if (res.status === 403 && (res.data.needs_confirm || res.data.blocked)) {
        if (!confirmed) {
          openConfirm("安全拦截提示", (res.data.message || "敏感或高危操作") + "，是否人工显式确认执行？", function () {
            runNatural(t, true);
          });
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
</body></html>
"""
)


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
