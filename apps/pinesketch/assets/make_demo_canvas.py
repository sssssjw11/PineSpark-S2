"""离线生成 PineSketch 零道具高对比度标准手绘风测试画板 `demo_canvas.png`。

严格零 Pillow 依赖，仅使用 `cv2` 与 `numpy`，可 100% 确定性复现。
画板同时支持：
- OpenCV 白纸四角自动检测（深色桌面背景 + 明亮白纸四边形）
- 模式 A（白纸即控制器）：上半部 4 个清晰闭合黑色方框按钮（PLAY / NEXT / SHOT / PAGE）
- 模式 B（白纸即物理关卡）：下半部清晰连续高对比黑线平台、台阶、悬崖桥梁与终点区
"""

from __future__ import annotations

from pathlib import Path

import cv2
import numpy as np


def _draw_sketch_rect(
    img: np.ndarray,
    x1: int,
    y1: int,
    x2: int,
    y2: int,
    color: tuple[int, int, int] = (20, 22, 26),
    thickness: int = 5,
    rng: np.random.Generator | None = None,
) -> None:
    """绘制轻微手绘质感但闭合严密的高对比矩形框（保证轮廓检测 100% 检出）。"""
    g = rng or np.random.default_rng(7)
    corners = [(x1, y1), (x2, y1), (x2, y2), (x1, y2)]
    for i in range(4):
        p0 = corners[i]
        p1 = corners[(i + 1) % 4]
        segs = 6
        pts = []
        for s in range(segs + 1):
            t = s / segs
            jitter = 0 if (s == 0 or s == segs) else int(g.integers(-1, 2))
            px = round(p0[0] + (p1[0] - p0[0]) * t) + jitter
            py = round(p0[1] + (p1[1] - p0[1]) * t) + jitter
            pts.append([px, py])
        cv2.polylines(img, [np.array(pts, dtype=np.int32)], False, color, thickness, cv2.LINE_AA)


def build_demo_canvas_image(width: int = 960, height: int = 720) -> np.ndarray:
    """生成带深色桌面边距的高对比白纸测试画板 BGR 图像。"""
    rng = np.random.default_rng(2026)

    # 深色木纹风桌面背景，突出白纸边界便于自动锁纸
    canvas = np.full((height, width, 3), (38, 42, 48), dtype=np.uint8)
    for y in range(0, height, 6):
        tone = 34 + (y * 7) % 12
        cv2.line(canvas, (0, y), (width, y), (tone, tone + 4, tone + 9), 2)

    # 纸张阴影与纯白 A4 横版画纸
    px1, py1, px2, py2 = 72, 46, width - 72, height - 46
    cv2.rectangle(canvas, (px1 + 10, py1 + 12), (px2 + 10, py2 + 12), (18, 20, 24), -1)
    cv2.rectangle(canvas, (px1, py1), (px2, py2), (249, 249, 245), -1)

    # 极细纸面颗粒感（不影响 Otsu 墨迹阈值）
    noise = rng.integers(-3, 4, size=(py2 - py1, px2 - px1, 1), dtype=np.int16)
    paper_roi = canvas[py1:py2, px1:px2].astype(np.int16) + noise
    canvas[py1:py2, px1:px2] = np.clip(paper_roi, 0, 255).astype(np.uint8)

    ink = (18, 20, 24)
    # 纸面标题栏（极浅辅助文字，绝不触发暗墨阈值/按钮识别）
    cv2.putText(canvas, "PINESKETCH  DEMO  CANVAS", (px1 + 36, py1 + 52), cv2.FONT_HERSHEY_SIMPLEX, 1.0, (212, 216, 222), 2, cv2.LINE_AA)
    cv2.line(canvas, (px1 + 32, py1 + 68), (px2 - 32, py1 + 68), (222, 226, 232), 2, cv2.LINE_AA)

    # 模式 A：上半部分 4 个清晰手绘实体按钮框
    btn_specs = [
        ("PLAY", "SPACE", (px1 + 44, py1 + 98, px1 + 214, py1 + 242)),
        ("NEXT", "CTRL+>", (px1 + 236, py1 + 98, px1 + 406, py1 + 242)),
        ("SHOT", "WIN+S", (px1 + 428, py1 + 98, px1 + 598, py1 + 242)),
        ("PAGE", "PGDN", (px1 + 620, py1 + 98, px1 + 772, py1 + 242)),
    ]
    for title, sub, (bx1, by1, bx2, by2) in btn_specs:
        _draw_sketch_rect(canvas, bx1, by1, bx2, by2, color=ink, thickness=6, rng=rng)
        # 按钮内居中绘制简约图标与标签
        cx = (bx1 + bx2) // 2
        if title == "PLAY":
            tri = np.array([[cx - 18, by1 + 28], [cx - 18, by1 + 70], [cx + 22, by1 + 49]], dtype=np.int32)
            cv2.fillPoly(canvas, [tri], ink, cv2.LINE_AA)
        elif title == "NEXT":
            tri1 = np.array([[cx - 24, by1 + 30], [cx - 24, by1 + 68], [cx + 2, by1 + 49]], dtype=np.int32)
            tri2 = np.array([[cx + 2, by1 + 30], [cx + 2, by1 + 68], [cx + 28, by1 + 49]], dtype=np.int32)
            cv2.fillPoly(canvas, [tri1, tri2], ink, cv2.LINE_AA)
        elif title == "SHOT":
            cv2.rectangle(canvas, (cx - 24, by1 + 32), (cx + 24, by1 + 68), ink, 4, cv2.LINE_AA)
            cv2.circle(canvas, (cx, by1 + 50), 10, ink, 3, cv2.LINE_AA)
        elif title == "PAGE":
            cv2.rectangle(canvas, (cx - 18, by1 + 28), (cx + 18, by1 + 70), ink, 4, cv2.LINE_AA)
            cv2.line(canvas, (cx - 10, by1 + 44), (cx + 10, by1 + 44), ink, 3)
            cv2.line(canvas, (cx - 10, by1 + 56), (cx + 10, by1 + 56), ink, 3)
        tw, _ = cv2.getTextSize(title, cv2.FONT_HERSHEY_SIMPLEX, 0.78, 2)[0]
        cv2.putText(canvas, title, (cx - tw // 2, by2 - 40), cv2.FONT_HERSHEY_SIMPLEX, 0.78, ink, 2, cv2.LINE_AA)
        sw, _ = cv2.getTextSize(sub, cv2.FONT_HERSHEY_SIMPLEX, 0.48, 1)[0]
        cv2.putText(canvas, sub, (cx - sw // 2, by2 - 16), cv2.FONT_HERSHEY_SIMPLEX, 0.48, (80, 84, 92), 1, cv2.LINE_AA)

    # 分隔虚线（浅淡高亮度灰，避免被自适应墨迹阈值误判为碰撞墙体）
    mid_y = py1 + 282
    for x in range(px1 + 36, px2 - 36, 26):
        cv2.line(canvas, (x, mid_y), (min(px2 - 36, x + 12), mid_y), (228, 231, 236), 2)

    # 模式 B：下半部分清晰黑色墨迹物理关卡（起跑台 -> 斜坡桥 -> 中高平台 -> 终点星台）
    # 1. 左起跑平台
    cv2.line(canvas, (px1 + 42, py1 + 470), (px1 + 245, py1 + 470), ink, 14, cv2.LINE_AA)
    # 2. 低台阶
    cv2.line(canvas, (px1 + 280, py1 + 440), (px1 + 420, py1 + 440), ink, 14, cv2.LINE_AA)
    # 3. 斜坡桥梁
    cv2.line(canvas, (px1 + 420, py1 + 440), (px1 + 565, py1 + 392), ink, 14, cv2.LINE_AA)
    # 4. 终点平台
    cv2.line(canvas, (px1 + 565, py1 + 392), (px1 + 768, py1 + 392), ink, 14, cv2.LINE_AA)
    # 5. 下方安全托底短板（展示跳跃落点）
    cv2.line(canvas, (px1 + 205, py1 + 545), (px1 + 355, py1 + 545), ink, 12, cv2.LINE_AA)
    # 6. 起点与终点提示（浅灰高亮度标注，保证绝不触发自适应暗墨碰撞）
    cv2.putText(canvas, "START", (px1 + 60, py1 + 448), cv2.FONT_HERSHEY_SIMPLEX, 0.56, (236, 238, 240), 2, cv2.LINE_AA)
    cv2.putText(canvas, "GOAL", (px1 + 682, py1 + 368), cv2.FONT_HERSHEY_SIMPLEX, 0.56, (236, 238, 240), 2, cv2.LINE_AA)

    return canvas


def main() -> int:
    out_path = Path(__file__).resolve().parent / "demo_canvas.png"
    img = build_demo_canvas_image()
    ok, buf = cv2.imencode(".png", img)
    if not ok:
        raise RuntimeError(f"PNG 编码失败: {out_path}")
    # 使用 Path.write_bytes 兼容 Windows 含中文路径
    out_path.write_bytes(buf.tobytes())
    print(f"generated {out_path} ({img.shape[1]}x{img.shape[0]})")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
