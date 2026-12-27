"""松果 CAM 板端安全巡检、备份、USB HID 修复与遗留服务启停工具。

硬红线：
1. 修改 `/opt/scripts/usb-gadget.sh` 前必先备份至 `/root/pinespark_backup/usb-gadget.sh.bak`
   （已存在原厂备份时不覆盖）。
2. 仅将 `functions/hid.GS0/report_length` 的 `echo 6` 精准改为 `echo 8`；不改动 `hid.GS2`（6B 触摸板）。
3. 更新 `/boot/configs` 时严禁关闭 `maix_usb_rndis=1` 或 `maix_usb_ncm=1`；
   仅开启 `maix_usb_hid_keyboard=1` 与 `maix_usb_hid_touchpad=1`。
4. 清理 `/maixapp/modelbest/run/busy` 仅限已确认 PID 死亡的陈旧锁，绝不误杀活进程。
5. 支持 `--dry-run`，本轮阶段 1 严禁未经确认改动板端配置。
"""

from __future__ import annotations

import argparse
import json
import os
import re
import shlex
import shutil
import signal
import subprocess
import sys
import time
from pathlib import Path
from typing import Any, Callable, Dict, List, Optional, Tuple

DEFAULT_USB_GADGET = "/opt/scripts/usb-gadget.sh"
DEFAULT_BOOT_CONFIG = "/boot/configs"
DEFAULT_BACKUP_DIR = "/root/pinespark_backup"
DEFAULT_BUSY_LOCK = "/maixapp/modelbest/run/busy"
LEGACY_STATE_NAME = "legacy_state.json"

# 已实测核实的 systemd 托管遗留服务（Restart=always, RestartSec=2，不可仅 kill PID）
MANAGED_SYSTEMD_UNITS = (
    "pinea-toast-server.service",
    "pinea-tool-server.service",
)

# 允许暂停的已知遗留后台服务特征（仅在 --pause-legacy 时匹配）
LEGACY_PATTERNS = (
    "/root/pinea-one/device/toast/phone_server.py",
    "/root/pinea-one/device/harness/tool_server.py",
    "o5_harness",
)

# 目标 /boot/configs 安全键值（绝不关闭 RNDIS / NCM）
TARGET_BOOT_USB_KV = {
    "maix_usb_rndis": "1",
    "maix_usb_ncm": "1",
    "maix_usb_hid_keyboard": "1",
    "maix_usb_hid_touchpad": "1",
    "maix_usb_hid_mouse": "0",
    "maix_usb_mass_storage": "0",
    "maix_usb_uvc": "0",
    "maix_usb_hid_adb": "0",
}


def _pid_alive(pid: int) -> bool:
    if pid <= 0:
        return False
    if os.name == "posix":
        return Path(f"/proc/{pid}").exists()
    try:
        os.kill(pid, 0)
        return True
    except PermissionError:
        return True
    except OSError:
        return False


def ensure_backups(
    *,
    usb_gadget_path: str | Path = DEFAULT_USB_GADGET,
    boot_config_path: str | Path = DEFAULT_BOOT_CONFIG,
    backup_dir: str | Path = DEFAULT_BACKUP_DIR,
    dry_run: bool = False,
) -> Dict[str, str]:
    """确保原厂 `.bak` 备份存在（不覆盖已有原厂基线备份），并额外保存时间戳快照。"""
    gadget = Path(usb_gadget_path)
    boot_cfg = Path(boot_config_path)
    bdir = Path(backup_dir)
    ts = time.strftime("%Y%m%d_%H%M%S")
    actions: Dict[str, str] = {}

    if not dry_run:
        bdir.mkdir(parents=True, exist_ok=True)

    for src, base_name in ((gadget, "usb-gadget.sh"), (boot_cfg, "boot_configs")):
        if not src.is_file():
            actions[base_name] = f"missing:{src}"
            continue
        primary_bak = bdir / f"{base_name}.bak"
        snap_bak = bdir / f"{base_name}.{ts}.bak"
        if not dry_run:
            if not primary_bak.exists():
                shutil.copy2(src, primary_bak)
                actions[base_name] = f"created:{primary_bak}"
            else:
                shutil.copy2(src, snap_bak)
                actions[base_name] = f"kept_primary:{primary_bak};snapshot:{snap_bak}"
        else:
            actions[base_name] = (
                f"would_create:{primary_bak}" if not primary_bak.exists() else f"would_snapshot:{snap_bak}"
            )
    return actions


def patch_usb_gadget_hid_keyboard(script_text: str) -> Tuple[str, str]:
    """精准将 `hid.GS0`（键盘）的 `report_length` 从 6 改为 8，幂等且不碰 `hid.GS2`。

    返回 `(patched_text, status)`，status 为 `"patched"` 或 `"already_fixed"`。
    """
    # 先确认 hid.GS0 块存在且不含歧义
    block_re = re.compile(
        r'(mkdir\s+-p\s+functions/hid\.GS0\b.*?)(\becho\s+([0-9]+)\s*>\s*functions/hid\.GS0/report_length\b)',
        re.DOTALL,
    )
    matches = list(block_re.finditer(script_text))
    if len(matches) != 1:
        raise ValueError(f"期望在 usb-gadget.sh 中唯一找到 hid.GS0 report_length，实际匹配 {len(matches)} 处")

    m = matches[0]
    current_val = m.group(3)
    if current_val == "8":
        return script_text, "already_fixed"
    if current_val != "6":
        raise ValueError(f"hid.GS0 report_length 当前值为非预期值 {current_val!r}，中止修改以防误操作")

    replacement = f"{m.group(1)}echo 8 > functions/hid.GS0/report_length"
    patched = script_text[: m.start()] + replacement + script_text[m.end() :]
    # 二次核验：确保 hid.GS2 触摸板仍为 6
    if "echo 6 > functions/hid.GS2/report_length" not in patched:
        raise ValueError("异常：补丁后未检测到 hid.GS2 report_length=6，已中止")
    return patched, "patched"


def patch_boot_configs(config_text: str, updates: Optional[Dict[str, str]] = None) -> Tuple[str, Dict[str, str]]:
    """安全更新 `/boot/configs` 的 USB HID 键，强校验不关闭 RNDIS/NCM。"""
    target = dict(TARGET_BOOT_USB_KV if updates is None else updates)
    for protected in ("maix_usb_rndis", "maix_usb_ncm"):
        if protected in target and str(target[protected]) != "1":
            raise ValueError(f"红线拦截：严禁关闭 {protected}=1")

    lines = config_text.splitlines()
    seen: Dict[str, bool] = {}
    changed: Dict[str, str] = {}
    out_lines: List[str] = []

    for line in lines:
        stripped = line.strip()
        if not stripped or stripped.startswith("#") or "=" not in stripped:
            out_lines.append(line)
            continue
        key, old_val = stripped.split("=", 1)
        key = key.strip()
        if key in target:
            new_val = str(target[key])
            seen[key] = True
            if old_val.strip() != new_val:
                changed[key] = f"{old_val.strip()}->{new_val}"
            out_lines.append(f"{key}={new_val}")
        else:
            out_lines.append(line)

    for key, new_val in target.items():
        if key not in seen:
            out_lines.append(f"{key}={new_val}")
            changed[key] = f"<missing>->{new_val}"

    final_kv = {}
    for line in out_lines:
        s = line.strip()
        if s and not s.startswith("#") and "=" in s:
            k, v = s.split("=", 1)
            final_kv[k.strip()] = v.strip()
    if final_kv.get("maix_usb_rndis") != "1" or final_kv.get("maix_usb_ncm") != "1":
        raise ValueError("红线拦截：补丁结果缺少 maix_usb_rndis=1 或 maix_usb_ncm=1")

    result = "\n".join(out_lines) + ("\n" if config_text.endswith("\n") or out_lines else "")
    return result, changed


def apply_fix_hid(
    *,
    usb_gadget_path: str | Path = DEFAULT_USB_GADGET,
    boot_config_path: str | Path = DEFAULT_BOOT_CONFIG,
    backup_dir: str | Path = DEFAULT_BACKUP_DIR,
    dry_run: bool = False,
) -> Dict[str, Any]:
    """执行备份 + usb-gadget.sh:270 修复 + /boot/configs HID 启用。"""
    gadget = Path(usb_gadget_path)
    boot_cfg = Path(boot_config_path)

    backups = ensure_backups(
        usb_gadget_path=gadget,
        boot_config_path=boot_cfg,
        backup_dir=backup_dir,
        dry_run=dry_run,
    )
    gadget_text = gadget.read_text(encoding="utf-8")
    patched_gadget, gadget_status = patch_usb_gadget_hid_keyboard(gadget_text)

    boot_text = boot_cfg.read_text(encoding="utf-8")
    patched_boot, boot_changes = patch_boot_configs(boot_text)

    if not dry_run:
        if gadget_status == "patched":
            tmp_g = gadget.with_suffix(".sh.pinespark.tmp")
            tmp_g.write_text(patched_gadget, encoding="utf-8", newline="\n")
            shutil.copymode(gadget, tmp_g)
            os.replace(tmp_g, gadget)
        if boot_changes:
            tmp_b = boot_cfg.with_suffix(".pinespark.tmp")
            tmp_b.write_text(patched_boot, encoding="utf-8", newline="\n")
            os.replace(tmp_b, boot_cfg)

    return {
        "dry_run": dry_run,
        "backups": backups,
        "usb_gadget_status": gadget_status,
        "boot_config_changes": boot_changes,
        "reboot_required": (gadget_status == "patched" or bool(boot_changes)),
    }


def rollback_hid(
    *,
    usb_gadget_path: str | Path = DEFAULT_USB_GADGET,
    boot_config_path: str | Path = DEFAULT_BOOT_CONFIG,
    backup_dir: str | Path = DEFAULT_BACKUP_DIR,
    dry_run: bool = False,
) -> Dict[str, Any]:
    """从 `/root/pinespark_backup/*.bak` 回滚原厂配置（兼容 vfat `/boot/configs`）。"""
    bdir = Path(backup_dir)
    restored: Dict[str, str] = {}
    for bak_name, dst in (("usb-gadget.sh.bak", Path(usb_gadget_path)), ("boot_configs.bak", Path(boot_config_path))):
        src = bdir / bak_name
        if not src.is_file():
            restored[bak_name] = "missing_backup"
            continue
        if not dry_run:
            # 使用 copyfile 避免 ext4 -> vfat 的 utime/chmod 元数据异常
            shutil.copyfile(src, dst)
            if bak_name == "usb-gadget.sh.bak":
                try:
                    shutil.copymode(src, dst)
                except OSError:
                    pass
            restored[bak_name] = f"restored->{dst}"
        else:
            restored[bak_name] = f"would_restore->{dst}"
    return {"dry_run": dry_run, "restored": restored}


def clean_stale_busy_lock(
    busy_path: str | Path = DEFAULT_BUSY_LOCK,
    *,
    dry_run: bool = False,
    pid_alive_fn=_pid_alive,
) -> Dict[str, Any]:
    """仅清理已确认 PID 不再存活的陈旧 busy 锁。"""
    p = Path(busy_path)
    if not p.exists():
        return {"status": "absent"}
    raw = p.read_text(encoding="utf-8").strip()
    try:
        pid = int(raw)
    except ValueError:
        return {"status": "invalid_content", "raw": raw}
    if pid_alive_fn(pid):
        return {"status": "active_kept", "pid": pid}
    if not dry_run:
        p.unlink()
        return {"status": "stale_removed", "pid": pid}
    return {"status": "would_remove_stale", "pid": pid}


def _scan_legacy_processes() -> List[Dict[str, Any]]:
    """通过 `/proc` 扫描匹配 `LEGACY_PATTERNS` 的运行中进程（仅 POSIX）。"""
    found: List[Dict[str, Any]] = []
    if os.name != "posix":
        return found
    my_pid = os.getpid()
    for entry in os.listdir("/proc"):
        if not entry.isdigit():
            continue
        pid = int(entry)
        if pid == my_pid:
            continue
        try:
            raw = Path(f"/proc/{pid}/cmdline").read_bytes()
            args = [a.decode("utf-8", "replace") for a in raw.split(b"\x00") if a]
            cmd_str = " ".join(args)
            cwd = os.readlink(f"/proc/{pid}/cwd")
        except OSError:
            continue
        if any(pat in cmd_str for pat in LEGACY_PATTERNS):
            found.append({"pid": pid, "argv": args, "cwd": cwd})
    return found


def _active_systemd_units(
    units: Tuple[str, ...] = MANAGED_SYSTEMD_UNITS,
    *,
    runner: Callable[..., subprocess.CompletedProcess] = subprocess.run,
) -> List[str]:
    """探测当前处于 active 状态的托管 systemd unit（兼容无 systemctl 环境）。"""
    if os.name != "posix" or shutil.which("systemctl") is None:
        return []
    active: List[str] = []
    for unit in units:
        proc = runner(["systemctl", "is-active", unit], capture_output=True, text=True, check=False)
        if proc.returncode == 0 and proc.stdout.strip() == "active":
            active.append(unit)
    return active


def _load_existing_legacy_state(state_file: Path) -> Dict[str, Any]:
    if not state_file.is_file():
        return {"units": [], "processes": []}
    try:
        data = json.loads(state_file.read_text(encoding="utf-8"))
        if not isinstance(data, dict):
            return {"units": [], "processes": []}
        units = list(data.get("units") or [])
        procs = list(data.get("processes") or [])
        return {"units": units, "processes": procs}
    except (OSError, ValueError):
        return {"units": [], "processes": []}


def pause_legacy(
    *,
    backup_dir: str | Path = DEFAULT_BACKUP_DIR,
    busy_path: str | Path = DEFAULT_BUSY_LOCK,
    dry_run: bool = False,
    units_fn: Callable[[], List[str]] = _active_systemd_units,
    procs_fn: Callable[[], List[Dict[str, Any]]] = _scan_legacy_processes,
    runner: Callable[..., subprocess.CompletedProcess] = subprocess.run,
) -> Dict[str, Any]:
    """暂停冲突的遗留服务（优先 systemctl stop 托管 unit），记录状态供 `--restore-legacy` 恢复。"""
    bdir = Path(backup_dir)
    state_file = bdir / LEGACY_STATE_NAME
    active_units = units_fn()
    busy_res = clean_stale_busy_lock(busy_path, dry_run=dry_run)

    stopped_units: List[str] = []
    if not dry_run and active_units:
        for unit in active_units:
            proc = runner(["systemctl", "stop", unit], capture_output=True, text=True, check=False)
            if proc.returncode == 0:
                stopped_units.append(unit)
        time.sleep(0.3)

    # systemctl stop 完成后再扫描仍存活的非托管遗留进程
    procs = procs_fn()
    # dry-run 下可能包含将由 unit 停止的进程，明确标注
    if not dry_run and procs:
        for item in procs:
            try:
                os.kill(int(item["pid"]), signal.SIGTERM)
            except OSError:
                pass
        time.sleep(0.6)
        for item in procs:
            pid = int(item["pid"])
            if _pid_alive(pid):
                try:
                    os.kill(pid, signal.SIGKILL)
                except OSError:
                    pass

    if not dry_run and (stopped_units or procs):
        bdir.mkdir(parents=True, exist_ok=True)
        existing = _load_existing_legacy_state(state_file)
        merged_units = list(existing["units"])
        for u in stopped_units:
            if u not in merged_units:
                merged_units.append(u)
        seen_cmds = {tuple(p.get("argv") or []) for p in existing["processes"]}
        merged_procs = list(existing["processes"])
        for p in procs:
            sig = tuple(p.get("argv") or [])
            if sig and sig not in seen_cmds:
                merged_procs.append(p)
                seen_cmds.add(sig)
        state_file.write_text(
            json.dumps(
                {
                    "paused_at": time.strftime("%Y-%m-%dT%H:%M:%S"),
                    "units": merged_units,
                    "processes": merged_procs,
                },
                ensure_ascii=False,
                indent=2,
            ),
            encoding="utf-8",
        )

    return {
        "dry_run": dry_run,
        "state_file": str(state_file),
        "stopped_units": active_units if dry_run else stopped_units,
        "paused": [{"pid": p["pid"], "cmd": " ".join(p["argv"])[:120]} for p in procs],
        "busy_lock": busy_res,
    }


def restore_legacy(
    *,
    backup_dir: str | Path = DEFAULT_BACKUP_DIR,
    dry_run: bool = False,
    runner: Callable[..., subprocess.CompletedProcess] = subprocess.run,
) -> Dict[str, Any]:
    """按 `legacy_state.json` 优先通过 `systemctl start` 恢复托管服务，再拉起独立进程。"""
    state_file = Path(backup_dir) / LEGACY_STATE_NAME
    if not state_file.is_file():
        return {"status": "no_state_file", "state_file": str(state_file)}
    data = json.loads(state_file.read_text(encoding="utf-8"))
    units = data.get("units") or []
    entries = data.get("processes") or []
    restored_units: List[str] = []
    started: List[str] = []
    failed_units: List[str] = []

    for unit in units:
        if dry_run:
            restored_units.append(f"would_start_unit:{unit}")
        else:
            proc = runner(["systemctl", "start", str(unit)], capture_output=True, text=True, check=False)
            if proc.returncode == 0:
                restored_units.append(f"started_unit:{unit}")
            else:
                failed_units.append(str(unit))

    for item in entries:
        argv = item.get("argv") or []
        cwd = item.get("cwd") or "/"
        if not argv:
            continue
        cmd_label = " ".join(str(x) for x in argv)[:120]
        if dry_run:
            started.append(f"would_start:{cmd_label}")
        else:
            subprocess.Popen(
                argv,
                cwd=cwd if Path(cwd).is_dir() else "/",
                stdin=subprocess.DEVNULL,
                stdout=subprocess.DEVNULL,
                stderr=subprocess.DEVNULL,
                start_new_session=True,
            )
            started.append(f"started:{cmd_label}")

    if not dry_run and not failed_units:
        state_file.unlink(missing_ok=True)
    return {
        "dry_run": dry_run,
        "restored_units": restored_units,
        "failed_units": failed_units,
        "restored": started,
    }


def inspect_board(
    *,
    usb_gadget_path: str | Path = DEFAULT_USB_GADGET,
    boot_config_path: str | Path = DEFAULT_BOOT_CONFIG,
    backup_dir: str | Path = DEFAULT_BACKUP_DIR,
    busy_path: str | Path = DEFAULT_BUSY_LOCK,
) -> Dict[str, Any]:
    """纯只读巡检板端当前状态（绝不打印敏感值）。"""
    gadget = Path(usb_gadget_path)
    boot_cfg = Path(boot_config_path)
    bdir = Path(backup_dir)

    gs0_len = None
    gs2_len = None
    if gadget.is_file():
        txt = gadget.read_text(encoding="utf-8", errors="replace")
        m0 = re.search(r"echo\s+([0-9]+)\s*>\s*functions/hid\.GS0/report_length", txt)
        m2 = re.search(r"echo\s+([0-9]+)\s*>\s*functions/hid\.GS2/report_length", txt)
        gs0_len = m0.group(1) if m0 else None
        gs2_len = m2.group(1) if m2 else None

    safe_boot: Dict[str, str] = {}
    if boot_cfg.is_file():
        for line in boot_cfg.read_text(encoding="utf-8", errors="replace").splitlines():
            s = line.strip()
            if "=" not in s or s.startswith("#"):
                continue
            k, v = s.split("=", 1)
            if any(tok in k.lower() for tok in ("usb", "hid", "ai_isp", "light")):
                safe_boot[k] = v

    busy_info = clean_stale_busy_lock(busy_path, dry_run=True)
    dev_hidg = sorted(f"/dev/{f}" for f in os.listdir("/dev") if f.startswith("hidg")) if Path("/dev").is_dir() else []

    return {
        "usb_gadget_gs0_report_len": gs0_len,
        "usb_gadget_gs2_report_len": gs2_len,
        "boot_usb_flags": safe_boot,
        "dev_hidg": dev_hidg,
        "backup_dir_exists": bdir.is_dir(),
        "backup_files": sorted(os.listdir(bdir)) if bdir.is_dir() else [],
        "busy_lock": busy_info,
        "active_systemd_units": _active_systemd_units(),
        "legacy_processes": [{"pid": p["pid"], "cmd": " ".join(p["argv"])[:100]} for p in _scan_legacy_processes()],
    }


def _run_remote(args: argparse.Namespace) -> int:
    """将本脚本经 SSH stdin 喂给板端 `python3 -`，避开 Windows 32KB 命令行长度限制。"""
    remote_flags: List[str] = []
    if args.inspect:
        remote_flags.append("--inspect")
    if args.backup:
        remote_flags.append("--backup")
    if args.fix_hid:
        remote_flags.append("--fix-hid")
    if args.rollback_hid:
        remote_flags.append("--rollback-hid")
    if args.pause_legacy:
        remote_flags.append("--pause-legacy")
    if args.restore_legacy:
        remote_flags.append("--restore-legacy")
    if args.dry_run:
        remote_flags.append("--dry-run")

    script_bytes = Path(__file__).read_bytes()
    remote_cmd = f"python3 - {' '.join(shlex.quote(f) for f in remote_flags)}".strip()
    ssh_cmd = ["ssh", "-o", "BatchMode=yes", "-o", "ConnectTimeout=8"]
    if args.bind:
        ssh_cmd += ["-b", args.bind]
    if args.key:
        ssh_cmd += ["-i", args.key]
    ssh_cmd += [args.remote, remote_cmd]
    proc = subprocess.run(ssh_cmd, input=script_bytes, check=False)
    return proc.returncode


def main(argv: Optional[List[str]] = None) -> int:
    parser = argparse.ArgumentParser(description="PineSpark-S2 松果板端安全运维工具")
    parser.add_argument("--inspect", action="store_true", help="只读巡检当前板端状态")
    parser.add_argument("--backup", action="store_true", help="备份 usb-gadget.sh 与 /boot/configs")
    parser.add_argument("--fix-hid", action="store_true", help="修复 hid.GS0 report_length 6->8 并安全启用键鼠HID")
    parser.add_argument("--rollback-hid", action="store_true", help="从 .bak 备份回滚 USB HID 配置")
    parser.add_argument("--pause-legacy", action="store_true", help="暂停冲突旧后台并清理陈旧 busy 锁")
    parser.add_argument("--restore-legacy", action="store_true", help="恢复此前暂停的旧后台")
    parser.add_argument("--dry-run", action="store_true", help="仅预演，不写入任何修改")
    parser.add_argument("--remote", default="", help="通过 SSH 远程执行（如 root@192.168.31.108）")
    parser.add_argument("--bind", default="", help="SSH -b 绑定本机网卡 IP（绕过 TUN 代理）")
    parser.add_argument("--key", default="", help="SSH 私钥路径")
    args = parser.parse_args(argv)

    if args.remote:
        return _run_remote(args)

    if not any((args.inspect, args.backup, args.fix_hid, args.rollback_hid, args.pause_legacy, args.restore_legacy)):
        args.inspect = True

    report: Dict[str, Any] = {}
    if args.inspect:
        report["inspect"] = inspect_board()
    if args.backup:
        report["backup"] = ensure_backups(dry_run=args.dry_run)
    if args.fix_hid:
        report["fix_hid"] = apply_fix_hid(dry_run=args.dry_run)
    if args.rollback_hid:
        report["rollback_hid"] = rollback_hid(dry_run=args.dry_run)
    if args.pause_legacy:
        report["pause_legacy"] = pause_legacy(dry_run=args.dry_run)
    if args.restore_legacy:
        report["restore_legacy"] = restore_legacy(dry_run=args.dry_run)

    print(json.dumps(report, ensure_ascii=False, indent=2))
    return 0


if __name__ == "__main__":
    sys.exit(main())
