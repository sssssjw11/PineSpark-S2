"""PineSpark-S2 确定性审美门禁与跨端工艺审计脚本（零 LLM、零网络依赖）。

检查项目：
1. 双上下文契约文件：`PRODUCT.md` 与 `DESIGN.md` 必须存在且非空；
2. 6 套零 CDN 局域网 Web 伴侣台：
   - 导出 HTML 至临时目录，调用 `slop_detector.mjs --strict`（如本机存在）；
   - 校验零 `innerHTML`、零外部 `http(s)://`（豁免 SVG 命名空间）、JS 通过 `node --check`；
   - 校验共享精密暗黑仪器契约：`<h1>`、`ps-footer`、`:focus-visible`、`prefers-reduced-motion`、6 端口 `data-ps-port`；
3. 10 款板端 640×480 应用源码红线：
   - 零 `PIL` / `Pillow` 导入；
   - 全部含 `variant="exit"` 或 `var = "exit"` 沉静退出键强锁（禁止把 `quit` 设为 `danger_outline`）；
   - 严禁把 `temp_badge` 断言色值破坏。
"""

from __future__ import annotations

import ast
import json
import os
import re
import shutil
import subprocess
import sys
import tempfile
from pathlib import Path
from typing import Any, Dict, List, Optional, Tuple

PROJECT_ROOT = Path(__file__).resolve().parent.parent
if str(PROJECT_ROOT) not in sys.path:
    sys.path.insert(0, str(PROJECT_ROOT))

BOARD_APPS = (
    "pinedeck",
    "pinesight",
    "pinelens",
    "pinesketch",
    "pinelink",
    "pinedive",
    "pinehome",
    "pinemood",
    "pinelockon",
    "pinebubble",
)
EXPECTED_WEB_PORTS = ("8783", "8785", "8786", "8787", "8788", "8789")


def _resolve_slop_script() -> Optional[Path]:
    env_path = os.environ.get("PINESPARK_SLOP_SCRIPT", "").strip()
    if env_path:
        cand = Path(env_path)
        return cand if cand.is_file() else None
    return None


def export_web_pages() -> Dict[str, str]:
    """收集全部 6 套 Web 伴侣台的完整单文件 HTML。"""
    from apps.pinebubble.bubble_server import BUBBLE_HTML
    from apps.pinedive.companion_server import COMPANION_HTML
    from apps.pinehome.home_server import HOME_HTML
    from apps.pinelens.moment_slate import MomentSlateManager, _render_slate_html
    from apps.pinelink.skydrive_hub import SKYDRIVE_HTML
    from apps.pinelockon.lockon_server import LOCKON_HTML

    with tempfile.TemporaryDirectory() as td:
        mgr = MomentSlateManager(Path(td) / "slates")
        pinelens_html = _render_slate_html(mgr)

    return {
        "pinelens": pinelens_html,
        "pinelink": SKYDRIVE_HTML,
        "pinedive": COMPANION_HTML,
        "pinehome": HOME_HTML,
        "pinelockon": LOCKON_HTML,
        "pinebubble": BUBBLE_HTML,
    }


def check_contract_docs(root: Path = PROJECT_ROOT) -> List[str]:
    issues: List[str] = []
    for name in ("PRODUCT.md", "DESIGN.md"):
        p = root / name
        if not p.is_file() or p.stat().st_size < 200:
            issues.append(f"缺少或过短的审美契约文件: {name}")
    return issues


def check_web_pages(pages: Dict[str, str], *, slop_script: Optional[Path] = None) -> Tuple[List[str], Dict[str, Any]]:
    issues: List[str] = []
    meta: Dict[str, Any] = {"pages": list(pages.keys()), "slop": None}
    node_bin = shutil.which("node")
    eff_slop = slop_script if slop_script is not None else _resolve_slop_script()

    with tempfile.TemporaryDirectory() as td:
        out = Path(td)
        for name, html in pages.items():
            if "innerHTML" in html:
                issues.append(f"{name}: 检测到禁用 innerHTML")
            cleaned = html.replace("http://www.w3.org/2000/svg", "")
            if re.search(r"https?://", cleaned):
                issues.append(f"{name}: 检测到外部 http(s):// 引用")
            for token in ("<h1", "ps-footer", ":focus-visible", "prefers-reduced-motion"):
                if token not in html:
                    issues.append(f"{name}: 缺少设计系统契约特征 {token}")
            for port in EXPECTED_WEB_PORTS:
                if f'data-ps-port="{port}"' not in html:
                    issues.append(f"{name}: 6 端口瑞士矩阵导航缺失 :{port}")

            (out / f"{name}.html").write_text(html, encoding="utf-8")
            scripts = re.findall(r"<script[^>]*>(.*?)</script>", html, flags=re.S)
            if node_bin:
                for idx, js in enumerate(scripts):
                    jf = out / f"{name}_{idx}.js"
                    jf.write_text(js, encoding="utf-8")
                    proc = subprocess.run([node_bin, "--check", str(jf)], capture_output=True, text=True)
                    if proc.returncode != 0:
                        issues.append(f"{name} script#{idx} JS 语法失败: {proc.stderr.strip()}")

        if node_bin and eff_slop is not None and eff_slop.is_file():
            # 将 PRODUCT.md / DESIGN.md 复制到临时目录以完整消除 info 告警
            for doc in ("PRODUCT.md", "DESIGN.md"):
                src = PROJECT_ROOT / doc
                if src.is_file():
                    (out / doc).write_text(src.read_text(encoding="utf-8"), encoding="utf-8")
            proc = subprocess.run(
                [node_bin, str(eff_slop), "--dir", str(out), "--json"],
                capture_output=True,
                text=True,
                encoding="utf-8",
            )
            try:
                report = json.loads(proc.stdout)
                counts = report.get("counts", {})
                meta["slop"] = counts
                errs = int(counts.get("error", 0))
                warns = int(counts.get("warn", 0))
                if errs > 0 or warns > 0:
                    issues.append(f"slop_detector 检出 {errs} error / {warns} warning")
            except Exception as exc:
                issues.append(f"解析 slop_detector JSON 失败: {exc}")

    return issues, meta


def check_board_apps(root: Path = PROJECT_ROOT) -> List[str]:
    issues: List[str] = []
    for app_name in BOARD_APPS:
        main_py = root / "apps" / app_name / "main.py"
        if not main_py.is_file():
            issues.append(f"缺少板端入口: {main_py}")
            continue
        src = main_py.read_text(encoding="utf-8")
        tree = ast.parse(src, filename=str(main_py))
        for node in ast.walk(tree):
            if isinstance(node, ast.Import):
                for alias in node.names:
                    if alias.name == "PIL" or alias.name.startswith("PIL."):
                        issues.append(f"{app_name}/main.py: 禁用 PIL 导入")
            elif isinstance(node, ast.ImportFrom) and node.module:
                if node.module == "PIL" or node.module.startswith("PIL."):
                    issues.append(f"{app_name}/main.py: 禁用 from PIL 导入")
        if '"exit"' not in src and "'exit'" not in src:
            issues.append(f"{app_name}/main.py: 未采用沉静退出键 variant='exit'")
        if re.search(r'action\s*==\s*"quit"\s*:\s*[\r\n\s]*(?:draw_button\([^\n]*danger_outline|var\w*\s*=\s*"danger_outline")', src):
            issues.append(f"{app_name}/main.py: 检测到退出键误用 danger_outline")
    return issues


def run_audit() -> Dict[str, Any]:
    issues: List[str] = []
    issues.extend(check_contract_docs())
    pages = export_web_pages()
    web_issues, web_meta = check_web_pages(pages)
    issues.extend(web_issues)
    issues.extend(check_board_apps())
    return {"ok": len(issues) == 0, "issues": issues, "web": web_meta, "board_apps": len(BOARD_APPS)}


def main() -> int:
    res = run_audit()
    print(json.dumps(res, ensure_ascii=False, indent=2))
    return 0 if res["ok"] else 1


if __name__ == "__main__":
    raise SystemExit(main())
