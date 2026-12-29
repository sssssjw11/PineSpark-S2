"""PineSpark-S2 局域网 6 套 Web 伴侣台共享高定暗黑仪器设计系统（零外部 CDN）。

严格落实 `DESIGN.md`（流派 06 精密暗黑仪器 × 流派 01 瑞士工程极简）：
- 统一深曜石色阶、单光源顶部 1px 微光内描边、同心圆角（14/10/8px；999px 仅限只读胶囊）；
- 统一顶栏（3px 强调竖标 + 唯一 `<h1>` + 全 6 端口瑞士矩阵 `<nav>`）与极简仪器铭牌 `<footer>`；
- 强制无障碍与中文排印底线：`15px / 1.6` 完整 CJK 字体栈、最小 `12px`、`tabular-nums`、
  `:focus-visible`、`@media (prefers-reduced-motion: reduce)`；
- 零外部 CDN、零字面外链、零 `innerHTML`（全纯 DOM 安全拼接）。
"""

from __future__ import annotations

from typing import Dict, Tuple

# (key, label_zh, port, accent_hex, accent_ink_hex, accent_rgb)
WEB_MATRIX_APPS: Tuple[Tuple[str, str, int, str, str, Tuple[int, int, int]], ...] = (
    ("pinelens", "场记", 8783, "#eba01c", "#140d02", (235, 160, 28)),
    ("pinelink", "云盘", 8785, "#9480ec", "#0f0b1c", (148, 128, 236)),
    ("pinedive", "引导", 8786, "#ee8e40", "#170b03", (238, 142, 64)),
    ("pinehome", "米家", 8787, "#14b89e", "#041c19", (20, 184, 158)),
    ("pinelockon", "哨兵", 8788, "#e2ae24", "#171202", (226, 174, 36)),
    ("pinebubble", "泡泡", 8789, "#c676e8", "#1b0621", (198, 118, 232)),
)

WEB_APP_META: Dict[str, Tuple[str, int, str, str, Tuple[int, int, int]]] = {
    k: (lbl, port, acc, ink, rgb) for k, lbl, port, acc, ink, rgb in WEB_MATRIX_APPS
}

_BASE_CSS_TEMPLATE = r""":root {
  --bg-canvas: #0b0e14;
  --bg-surface: #121721;
  --bg-elevated: #181f2c;
  --bg-inset: #0d1118;
  --bg-hover: #1f2737;
  --bg-overlay: rgba(7, 10, 15, 0.86);
  --hairline: rgba(226, 236, 255, 0.08);
  --hairline-hi: rgba(226, 236, 255, 0.16);
  --specular-top: inset 0 1px 0 rgba(255, 255, 255, 0.06);
  --shadow-panel: 0 1px 2px rgba(0, 0, 0, 0.36), 0 8px 24px rgba(0, 0, 0, 0.22);
  --ink-primary: #e8edf5;
  --ink-secondary: #9aa7bc;
  --ink-muted: #76859c;
  --ok: #34d399;
  --ok-soft: rgba(52, 211, 153, 0.12);
  --ok-border: rgba(52, 211, 153, 0.36);
  --warn: #eba01c;
  --warn-soft: rgba(235, 160, 28, 0.13);
  --warn-border: rgba(235, 160, 28, 0.42);
  --danger: #f87171;
  --danger-soft: rgba(248, 113, 113, 0.12);
  --danger-border: rgba(248, 113, 113, 0.40);
  --qr-paper: #eef2f6;
  --accent: __ACCENT__;
  --accent-ink: __ACCENT_INK__;
  --accent-soft: rgba(__ACCENT_RGB__, 0.13);
  --accent-border: rgba(__ACCENT_RGB__, 0.46);
  --r-panel: 14px;
  --r-inner: 10px;
  --r-control: 8px;
  --r-pill: 999px;
  --font-sans: "PingFang SC", "Hiragino Sans GB", "Microsoft YaHei", "Noto Sans CJK SC", system-ui, -apple-system, sans-serif;
  --font-mono: ui-monospace, "SF Mono", "Cascadia Mono", Consolas, monospace;
}
*, *::before, *::after { box-sizing: border-box; }
html { color-scheme: dark; }
body {
  margin: 0;
  padding: 20px 18px 28px;
  min-height: 100vh;
  background: var(--bg-canvas);
  color: var(--ink-primary);
  font-family: var(--font-sans);
  font-size: 15px;
  line-height: 1.6;
  -webkit-font-smoothing: antialiased;
}
.ps-wrap {
  max-width: 1120px;
  margin: 0 auto;
  display: flex;
  flex-direction: column;
  gap: 14px;
}
.ps-wrap--wide { max-width: 1240px; }
.ps-panel {
  background: var(--bg-surface);
  border: 1px solid var(--hairline);
  border-radius: var(--r-panel);
  padding: 16px;
  box-shadow: var(--specular-top), var(--shadow-panel);
}
.ps-header {
  display: flex;
  flex-wrap: wrap;
  align-items: center;
  justify-content: space-between;
  gap: 12px 16px;
  padding: 14px 16px;
}
.ps-brand {
  display: flex;
  align-items: center;
  gap: 12px;
  min-width: 0;
}
.ps-accent-bar {
  width: 3px;
  height: 22px;
  border-radius: 2px;
  background: var(--accent);
  flex-shrink: 0;
}
.ps-brand-text { display: flex; flex-direction: column; gap: 2px; min-width: 0; }
.ps-brand-row { display: flex; flex-wrap: wrap; align-items: center; gap: 10px; }
.ps-brand h1 {
  margin: 0;
  font-size: 18px;
  font-weight: 700;
  line-height: 1.3;
  letter-spacing: -0.01em;
  color: var(--ink-primary);
}
.ps-sub {
  margin: 0;
  font-size: 13px;
  color: var(--ink-secondary);
  line-height: 1.5;
}
.ps-nav {
  display: flex;
  flex-wrap: wrap;
  gap: 6px;
  align-items: center;
}
.ps-nav-item {
  border: 1px solid transparent;
  background: transparent;
  color: var(--ink-secondary);
  border-radius: var(--r-control);
  padding: 6px 10px;
  min-height: 32px;
  font-size: 13px;
  font-weight: 500;
  font-family: var(--font-sans);
  cursor: pointer;
  display: inline-flex;
  align-items: center;
  gap: 5px;
  transition: background 0.14s ease, color 0.14s ease, border-color 0.14s ease;
}
.ps-nav-item .ps-port {
  font-family: var(--font-mono);
  font-size: 12px;
  opacity: 0.72;
  font-variant-numeric: tabular-nums;
}
.ps-nav-item:hover {
  background: var(--bg-elevated);
  color: var(--ink-primary);
  border-color: var(--hairline);
}
.ps-nav-item[aria-current="page"] {
  background: var(--accent-soft);
  color: var(--ink-primary);
  border-color: var(--accent-border);
  cursor: default;
}
.ps-sec-title {
  margin: 0 0 12px;
  font-size: 14px;
  font-weight: 600;
  color: var(--ink-primary);
  display: flex;
  align-items: center;
  justify-content: space-between;
  gap: 8px;
}
.ps-sec-lead { display: inline-flex; align-items: center; gap: 8px; }
.ps-sec-lead::before {
  content: "";
  width: 2px;
  height: 13px;
  border-radius: 2px;
  background: var(--accent);
  display: inline-block;
}
.ps-row { display: flex; flex-wrap: wrap; gap: 8px; align-items: center; }
.ps-btn, a.ps-btn {
  display: inline-flex;
  align-items: center;
  justify-content: center;
  gap: 6px;
  min-height: 36px;
  padding: 7px 14px;
  border-radius: var(--r-control);
  border: 1px solid var(--hairline-hi);
  background: var(--bg-elevated);
  color: var(--ink-primary);
  box-shadow: var(--specular-top);
  text-decoration: none;
  font-family: var(--font-sans);
  font-size: 14px;
  font-weight: 500;
  cursor: pointer;
  white-space: nowrap;
  transition: background 0.14s ease, border-color 0.14s ease, transform 0.08s ease;
}
.ps-btn:hover, a.ps-btn:hover {
  background: var(--bg-hover);
  border-color: var(--hairline-hi);
}
.ps-btn:active, a.ps-btn:active { transform: translateY(1px); }
.ps-btn--primary, a.ps-btn--primary {
  background: var(--accent);
  border-color: var(--accent);
  color: var(--accent-ink);
  font-weight: 600;
}
.ps-btn--primary:hover, a.ps-btn--primary:hover {
  filter: brightness(1.06);
  background: var(--accent);
  border-color: var(--accent);
}
.ps-btn--active {
  background: var(--accent-soft);
  border-color: var(--accent-border);
  color: var(--ink-primary);
  font-weight: 600;
}
.ps-btn--active:hover {
  background: var(--accent-soft);
  border-color: var(--accent);
}
.ps-btn--ghost {
  background: transparent;
  border-color: var(--hairline);
  color: var(--ink-secondary);
  box-shadow: none;
}
.ps-btn--ghost:hover {
  background: var(--bg-elevated);
  color: var(--ink-primary);
}
.ps-btn--danger {
  background: var(--danger-soft);
  border-color: var(--danger-border);
  color: var(--ink-primary);
}
.ps-btn--danger:hover {
  background: var(--danger-soft);
  border-color: var(--danger);
}
.ps-btn--sm, a.ps-btn--sm {
  min-height: 30px;
  padding: 4px 10px;
  font-size: 13px;
}
.ps-input, .ps-textarea {
  width: 100%;
  background: var(--bg-inset);
  border: 1px solid var(--hairline-hi);
  border-radius: var(--r-control);
  color: var(--ink-primary);
  font-family: var(--font-sans);
  font-size: 14px;
  line-height: 1.5;
  padding: 8px 12px;
  transition: border-color 0.14s ease;
}
.ps-input:hover, .ps-textarea:hover { border-color: var(--accent-border); }
.ps-textarea { min-height: 76px; resize: vertical; }
.ps-pill {
  display: inline-flex;
  align-items: center;
  gap: 6px;
  padding: 3px 10px;
  border-radius: var(--r-pill);
  font-size: 12px;
  font-weight: 600;
  border: 1px solid var(--hairline-hi);
  background: var(--bg-elevated);
  color: var(--ink-secondary);
}
.ps-pill--ok { background: var(--ok-soft); border-color: var(--ok-border); color: var(--ok); }
.ps-pill--warn { background: var(--warn-soft); border-color: var(--warn-border); color: var(--warn); }
.ps-pill--danger { background: var(--danger-soft); border-color: var(--danger-border); color: var(--danger); }
.ps-pill--accent { background: var(--accent-soft); border-color: var(--accent-border); color: var(--ink-primary); }
.ps-dot {
  width: 7px;
  height: 7px;
  border-radius: 50%;
  background: var(--accent);
  display: inline-block;
  flex-shrink: 0;
}
.ps-dot--ok { background: var(--ok); }
.ps-dot--danger { background: var(--danger); }
.ps-kpi-grid { display: grid; grid-template-columns: repeat(4, minmax(0, 1fr)); gap: 10px; }
.ps-kpi {
  background: var(--bg-elevated);
  border: 1px solid var(--hairline);
  border-radius: var(--r-inner);
  padding: 12px 14px;
  box-shadow: var(--specular-top);
}
.ps-kpi-label { font-size: 12px; color: var(--ink-secondary); }
.ps-kpi-val {
  margin-top: 4px;
  font-family: var(--font-mono);
  font-variant-numeric: tabular-nums;
  font-size: clamp(20px, 2.2vw, 26px);
  font-weight: 700;
  line-height: 1.2;
  color: var(--ink-primary);
}
.ps-mono { font-family: var(--font-mono); font-variant-numeric: tabular-nums; }
.ps-muted { color: var(--ink-secondary); font-size: 13px; }
.ps-empty {
  padding: 18px 14px;
  text-align: center;
  border-radius: var(--r-inner);
  background: var(--bg-inset);
  border: 1px dashed var(--hairline-hi);
  color: var(--ink-secondary);
  font-size: 13px;
}
.ps-toast {
  position: fixed;
  bottom: 20px;
  left: 50%;
  transform: translateX(-50%);
  background: var(--bg-elevated);
  border: 1px solid var(--accent-border);
  color: var(--ink-primary);
  box-shadow: var(--specular-top), 0 12px 30px rgba(0, 0, 0, 0.45);
  padding: 9px 18px;
  border-radius: var(--r-pill);
  font-size: 13px;
  display: none;
  z-index: 80;
}
.ps-footer {
  display: flex;
  flex-wrap: wrap;
  justify-content: space-between;
  align-items: center;
  gap: 8px 16px;
  margin-top: 6px;
  padding: 14px 4px 0;
  border-top: 1px solid var(--hairline);
  font-size: 12px;
  color: var(--ink-muted);
}
button:focus-visible, a:focus-visible, input:focus-visible, textarea:focus-visible, summary:focus-visible {
  outline: 2px solid var(--accent);
  outline-offset: 2px;
}
@media(max-width:768px) {
  body { padding: 12px 12px 24px; }
  .ps-kpi-grid { grid-template-columns: repeat(2, minmax(0, 1fr)); }
}
@media (prefers-reduced-motion: reduce) {
  *, *::before, *::after {
    transition: none !important;
    animation: none !important;
    scroll-behavior: auto !important;
  }
}
"""


def build_base_css(app_key: str, extra_css: str = "") -> str:
    """按应用身份色生成共享基础 CSS（预计算 RGB 透明度，零 color-mix 兼容风险）。"""
    if app_key not in WEB_APP_META:
        raise KeyError(f"未知 Web 伴侣台 key: {app_key!r}")
    _lbl, _port, acc_hex, ink_hex, (r, g, b) = WEB_APP_META[app_key]
    css = (
        _BASE_CSS_TEMPLATE.replace("__ACCENT__", acc_hex)
        .replace("__ACCENT_INK__", ink_hex)
        .replace("__ACCENT_RGB__", f"{r}, {g}, {b}")
    )
    if extra_css:
        css = f"{css}\n{extra_css.strip()}\n"
    return css


def build_matrix_nav_html(active_key: str) -> str:
    """渲染固定 6 端口瑞士矩阵 `<nav>`，当前页自动标记 `aria-current="page"`。"""
    parts = ['<nav class="ps-nav" aria-label="PineSpark 局域网伴侣矩阵">']
    for key, label, port, _acc, _ink, _rgb in WEB_MATRIX_APPS:
        if key == active_key:
            parts.append(
                f'<button type="button" class="ps-nav-item" aria-current="page" data-ps-port="{port}">'
                f'<span>{label}</span><span class="ps-port">:{port}</span></button>'
            )
        else:
            parts.append(
                f'<button type="button" class="ps-nav-item" data-ps-port="{port}" title="切换到 {label} 伴侣台 (:{port})">'
                f'<span>{label}</span><span class="ps-port">:{port}</span></button>'
            )
    parts.append("</nav>")
    return "".join(parts)


def build_header_html(
    active_key: str,
    title: str,
    *,
    subtitle: str = "",
    badge_id: str = "",
    badge_text: str = "",
    dot_id: str = "",
) -> str:
    """渲染统一精密仪器顶栏（左侧 3px 刻线 + 唯一 `<h1>` + 可选胶囊；右侧 6 端口矩阵 `<nav>`）。"""
    dot_html = f'<span class="ps-dot" id="{dot_id}"></span>' if dot_id else ""
    if badge_id:
        badge_html = (
            f'<span class="ps-pill ps-pill--accent" id="{badge_id}Wrap">'
            f'{dot_html}<span id="{badge_id}">{badge_text}</span></span>'
        )
    elif badge_text:
        badge_html = f'<span class="ps-pill ps-pill--accent">{dot_html}{badge_text}</span>'
    else:
        badge_html = ""
    sub_html = f'<p class="ps-sub">{subtitle}</p>' if subtitle else ""
    nav_html = build_matrix_nav_html(active_key)
    return (
        '<header class="ps-panel ps-header">'
        '<div class="ps-brand">'
        '<span class="ps-accent-bar" aria-hidden="true"></span>'
        '<div class="ps-brand-text">'
        f'<div class="ps-brand-row"><h1>{title}</h1>{badge_html}</div>'
        f"{sub_html}"
        "</div></div>"
        f"{nav_html}"
        "</header>"
    )


def build_footer_html(active_key: str, note: str = "") -> str:
    """渲染极简工业仪器铭牌页尾。"""
    label, port, _acc, _ink, _rgb = WEB_APP_META[active_key]
    right = note or f"{label}伴侣台 :{port} · 零外部 CDN · 本地 DOM 安全渲染"
    return (
        '<footer class="ps-footer">'
        '<span>PineSpark-S2 · MaixCAM2 端云协同硬件矩阵</span>'
        f'<span class="ps-mono">{right}</span>'
        "</footer>"
    )


MATRIX_NAV_JS = r"""
(function () {
  var btns = document.querySelectorAll("[data-ps-port]");
  for (var i = 0; i < btns.length; i++) {
    (function (b) {
      if (b.getAttribute("aria-current") === "page") return;
      b.addEventListener("click", function () {
        var port = b.getAttribute("data-ps-port");
        var proto = window.location.protocol || "http:";
        var host = window.location.hostname || "127.0.0.1";
        window.open(proto + "//" + host + ":" + String(port) + "/", "_blank", "noopener");
      });
    })(btns[i]);
  }
})();
""".strip()
