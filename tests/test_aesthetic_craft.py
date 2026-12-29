"""PineSpark-S2 跨端审美工艺与设计系统契约单测套件（PC 零硬件可运行）。"""

from __future__ import annotations

import sys
from pathlib import Path

PROJECT_ROOT = Path(__file__).resolve().parent.parent
if str(PROJECT_ROOT) not in sys.path:
    sys.path.insert(0, str(PROJECT_ROOT))

from pinecore.ui import (  # noqa: E402
    APP_ACCENTS,
    BUTTON_VARIANTS,
    Rect,
    THEME,
    draw_panel,
    draw_qr_plate,
    soft_border,
    soft_surface,
)
from pinecore.web_theme import (  # noqa: E402
    WEB_MATRIX_APPS,
    build_base_css,
    build_footer_html,
    build_header_html,
    build_matrix_nav_html,
)
from tools.aesthetic_audit import run_audit  # noqa: E402


def test_aesthetic_contracts_and_zero_slop() -> None:
    """运行确定性审美门禁：契约文档、6 套 Web 0 error/0 warning、10 款板端红线全过。"""
    res = run_audit()
    assert res["ok"], f"审美审计未通过: {res['issues']}"
    if res["web"]["slop"] is not None:
        assert res["web"]["slop"].get("error", 0) == 0
        assert res["web"]["slop"].get("warn", 0) == 0


def test_pinecore_obsidian_ui_primitives() -> None:
    """验证深曜石调色板、6 种按钮变体（含 exit）以及新增表面原语在 PC 环境安全运行。"""
    assert "exit" in BUTTON_VARIANTS
    assert "danger_outline" in BUTTON_VARIANTS
    assert len(APP_ACCENTS) == 10
    # 验证非廉价塑料蓝灰（R/G/B 通道差收敛）
    bg = THEME["bg"]
    assert max(bg) - min(bg) <= 6
    assert "qr_paper" in THEME and THEME["qr_paper"] != (255, 255, 255)

    ss = soft_surface(APP_ACCENTS["pinehome"], 0.14)
    sb = soft_border(APP_ACCENTS["pinelink"], 0.36)
    assert all(0 <= c <= 255 for c in ss + sb)

    # PC 无 maix 时安全 no-op，draw_qr_plate 仍返回有效内框 Rect
    assert draw_panel(None, 0, 0, 120, 80, accent_bar=APP_ACCENTS["pinelens"]) is None
    inner = draw_qr_plate(None, 10, 10, 200, 200, pad=12)
    assert isinstance(inner, Rect)
    assert inner.x == 22 and inner.y == 22 and inner.w == 176 and inner.h == 176


def test_web_theme_matrix_and_zero_external_urls() -> None:
    """验证共享 Web 设计底座零外部链接、零 color-mix 并正确输出 6 端口瑞士矩阵导航。"""
    assert len(WEB_MATRIX_APPS) == 6
    for key, _lbl, port, _acc, _ink, _rgb in WEB_MATRIX_APPS:
        css = build_base_css(key)
        hdr = build_header_html(key, "测试标题", subtitle="测试副标")
        nav = build_matrix_nav_html(key)
        ftr = build_footer_html(key)
        assert "color-mix(" not in css
        assert "http://" not in css and "https://" not in css
        assert "http://" not in hdr and "https://" not in hdr
        assert "http://" not in ftr and "https://" not in ftr
        assert f'aria-current="page" data-ps-port="{port}"' in nav
        assert "prefers-reduced-motion" in css
        assert ":focus-visible" in css
