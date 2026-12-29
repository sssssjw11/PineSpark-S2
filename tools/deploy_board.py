"""PineSpark-S2 应用打包部署与 MaixApp 启动器安全注册工具。

功能：
1. 校验目标应用目录内的 `app.yaml` 与 `main.py`；
2. 将 `pinecore/` 与指定 `apps/<app_id>/` 打包为内存 tar.gz（排除 `__pycache__`、`.pyc`、隐藏临时文件）；
3. 通过 SSH 解压至板端 `/maixapp/apps/<app_id>/`（绝不触碰 `pineaone` 或 `map_*` 等其他应用）；
4. 调用板端既有 `/maixapp/apps/gen_app_info.py /maixapp/apps` 安全刷新启动器索引。
"""

from __future__ import annotations

import argparse
import io
import json
import re
import shlex
import subprocess
import sys
import tarfile
from pathlib import Path
from typing import Dict, List, Optional, Set, Tuple

APP_ID_RE = re.compile(r"^[a-z][a-z0-9_-]{1,47}$")

PROJECT_ROOT = Path(__file__).resolve().parent.parent
KNOWN_APPS = ("pinedeck", "pinesight", "pinelens", "pinesketch", "pinelink", "pinedive", "divelive", "pinehome", "pinemood", "pinelockon", "pinebubble")
RESERVED_APP_IDS = frozenset(
    {
        "launcher",
        "settings",
        "app_store",
        "pineaone",
        "map_vision_cam2",
        "map_ocr_cam2",
        "map_voxcpm_cam2",
        "map_omni_cam2",
        "modelbest_update",
    }
)
EXCLUDED_DIRS = frozenset({"__pycache__", ".pytest_cache", ".git", "tests", ".venv"})
EXCLUDED_SUFFIXES = (".pyc", ".pyo", ".tmp")


def parse_app_yaml_minimal(text: str) -> Dict[str, str]:
    """零依赖解析简单扁平 `app.yaml` 键值对（剥离未加引号的行尾 `#` 注释，不依赖 PyYAML）。"""
    out: Dict[str, str] = {}
    for line in text.splitlines():
        s = line.strip()
        if not s or s.startswith("#") or s.startswith("-") or ":" not in s:
            continue
        if line.startswith((" ", "\t")):
            continue
        key, raw_val = s.split(":", 1)
        val = raw_val.strip()
        if val and val[0] in ('"', "'"):
            quote = val[0]
            end = val.find(quote, 1)
            val = val[1:end] if end > 0 else val.strip(quote)
        else:
            # 仅剥离前有空白的 `#` 行尾注释
            val = re.split(r"\s+#", val, maxsplit=1)[0].strip()
        out[key.strip()] = val
    return out


def validate_app_dir(app_dir: Path) -> Dict[str, str]:
    """校验待部署应用目录满足 MaixApp 规范、无路径穿越且不冲突于系统保留 ID。"""
    if not app_dir.is_dir():
        raise FileNotFoundError(f"应用目录不存在: {app_dir}")
    yaml_path = app_dir / "app.yaml"
    main_path = app_dir / "main.py"
    if not yaml_path.is_file():
        raise ValueError(f"缺少必备文件: {yaml_path}")
    if not main_path.is_file():
        raise ValueError(f"缺少必备文件: {main_path}")
    meta = parse_app_yaml_minimal(yaml_path.read_text(encoding="utf-8"))
    for req in ("id", "name", "version"):
        if not meta.get(req):
            raise ValueError(f"{yaml_path} 缺少必填字段 {req!r}")
    app_id = meta["id"]
    if not APP_ID_RE.fullmatch(app_id):
        raise ValueError(f"非法应用 ID {app_id!r}（仅允许 ^[a-z][a-z0-9_-]{{1,47}}$，防路径穿越）")
    if app_id in RESERVED_APP_IDS:
        raise ValueError(f"禁止覆盖系统或既有应用 ID: {app_id!r}")
    return meta


def collect_deploy_files(app_dir: Path, pinecore_dir: Path) -> List[Tuple[Path, str]]:
    """收集部署文件 `(local_path, archive_rel_path)`，自动过滤缓存与无关文件。"""
    entries: List[Tuple[Path, str]] = []
    seen_rel: Set[str] = set()

    def _walk(base: Path, arc_prefix: str) -> None:
        for path in sorted(base.rglob("*")):
            if path.is_dir():
                continue
            rel_parts = path.relative_to(base).parts
            if any(part in EXCLUDED_DIRS or part.startswith(".") for part in rel_parts):
                continue
            if path.name.endswith(EXCLUDED_SUFFIXES):
                continue
            arc_name = f"{arc_prefix}/{'/'.join(rel_parts)}" if arc_prefix else "/".join(rel_parts)
            if arc_name not in seen_rel:
                seen_rel.add(arc_name)
                entries.append((path, arc_name))

    _walk(app_dir, "")
    _walk(pinecore_dir, "pinecore")
    return entries


def build_tar_bytes(entries: List[Tuple[Path, str]]) -> bytes:
    """打包内存 tar.gz，规范化权限/属主并拒绝绝对路径或 `..` 穿越。"""
    buf = io.BytesIO()
    with tarfile.open(fileobj=buf, mode="w:gz") as tf:
        for local_path, arc_name in entries:
            if arc_name.startswith("/") or ".." in Path(arc_name).parts:
                raise ValueError(f"拒绝不安全的归档路径: {arc_name!r}")
            raw = local_path.read_bytes()
            info = tarfile.TarInfo(name=arc_name)
            info.size = len(raw)
            info.mode = 0o644
            info.uid = 0
            info.gid = 0
            info.uname = "root"
            info.gname = "root"
            tf.addfile(info, io.BytesIO(raw))
    return buf.getvalue()


def deploy_app(
    app_name: str,
    *,
    root_dir: Path = PROJECT_ROOT,
    remote: str = "",
    bind: str = "",
    key: str = "",
    remote_apps_dir: str = "/maixapp/apps",
    dry_run: bool = False,
) -> Dict[str, object]:
    app_dir = root_dir / "apps" / app_name
    pinecore_dir = root_dir / "pinecore"
    meta = validate_app_dir(app_dir)
    if not pinecore_dir.is_dir():
        raise FileNotFoundError(f"缺少共享底座目录: {pinecore_dir}")

    entries = collect_deploy_files(app_dir, pinecore_dir)
    app_id = meta["id"]
    target_dir = f"{remote_apps_dir.rstrip('/')}/{app_id}"
    tar_bytes = build_tar_bytes(entries)

    result: Dict[str, object] = {
        "app_id": app_id,
        "name": meta["name"],
        "version": meta["version"],
        "file_count": len(entries),
        "bundle_bytes": len(tar_bytes),
        "target_dir": target_dir,
        "dry_run": dry_run,
    }
    if dry_run:
        result["files"] = [arc for _, arc in entries]
        return result

    if not remote:
        raise ValueError("非 --dry-run 部署必须提供 --remote（如 root@192.168.31.108）")

    # 安全校验 target_dir 仅限 /maixapp/apps/<id>
    remote_cmd = (
        f"set -e; mkdir -p {shlex.quote(target_dir)}; "
        f"tar -xzf - -C {shlex.quote(target_dir)}; "
        f"python3 {shlex.quote(remote_apps_dir.rstrip('/') + '/gen_app_info.py')} {shlex.quote(remote_apps_dir)}"
    )
    ssh_cmd = ["ssh", "-o", "BatchMode=yes", "-o", "ConnectTimeout=8"]
    if bind:
        ssh_cmd += ["-b", bind]
    if key:
        ssh_cmd += ["-i", key]
    ssh_cmd += [remote, remote_cmd]
    proc = subprocess.run(ssh_cmd, input=tar_bytes, check=False)
    result["exit_code"] = proc.returncode
    if proc.returncode != 0:
        raise RuntimeError(f"SSH 部署失败，exit_code={proc.returncode}")
    return result


def main(argv: Optional[List[str]] = None) -> int:
    parser = argparse.ArgumentParser(description="PineSpark-S2 部署至松果 CAM MaixApp 工具")
    parser.add_argument("--app", required=True, choices=KNOWN_APPS, help="待部署应用名")
    parser.add_argument("--remote", default="", help="SSH 目标（如 root@192.168.31.108）")
    parser.add_argument("--bind", default="", help="SSH -b 绑定本地 IP")
    parser.add_argument("--key", default="", help="SSH 私钥路径")
    parser.add_argument("--dry-run", action="store_true", help="仅打包校验并列出清单")
    args = parser.parse_args(argv)

    summary = deploy_app(
        args.app,
        remote=args.remote,
        bind=args.bind,
        key=args.key,
        dry_run=args.dry_run,
    )
    print(json.dumps(summary, ensure_ascii=False, indent=2))
    return 0


if __name__ == "__main__":
    sys.exit(main())
