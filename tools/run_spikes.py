"""PineSpark-S2 四大新物种 Spike 一键运行器（本地基准 + 板端硬件探针 + 远程真机探测）。

用法示例：
  # 仅本地运行 4 套 Spike 并输出 PNG 与 spike_report.json
  python tools/run_spikes.py --local

  # 本地运行 + 顺带探测松果真机（在线则自动上传到 /tmp 跑板端探针并清理，离线则优雅降级）
  python tools/run_spikes.py --local --remote root@192.168.31.108 --bind 192.168.31.135 --key "$env:USERPROFILE\\.ssh\\id_ed25519_pineacam"

  # 在松果板端直接执行只读硬件探针
  python3 tools/run_spikes.py --board
"""

from __future__ import annotations

import argparse
import io
import json
import os
import platform
import shlex
import subprocess
import sys
import tarfile
import time
from datetime import datetime, timezone
from pathlib import Path
from typing import Any, Dict, List, Optional, Tuple

PROJECT_ROOT = Path(__file__).resolve().parent.parent
if str(PROJECT_ROOT) not in sys.path:
    sys.path.insert(0, str(PROJECT_ROOT))

from spikes import spike_drop, spike_pulse, spike_stage, spike_tangi  # noqa: E402

DEFAULT_ARTIFACTS_DIR = PROJECT_ROOT / "artifacts" / "spikes"
REMOTE_PROBE_DIR = "/tmp/pinespark_spikes_probe"
BOARD_JSON_BEGIN = "<<<PINESPARK_BOARD_JSON_BEGIN>>>"
BOARD_JSON_END = "<<<PINESPARK_BOARD_JSON_END>>>"


def run_local_spikes(artifacts_dir: Path = DEFAULT_ARTIFACTS_DIR) -> Dict[str, Any]:
    """运行全部 4 套本地 Spike 基准并生成高清工程图表。"""
    artifacts_dir.mkdir(parents=True, exist_ok=True)
    pulse_res = spike_pulse.run_benchmark(output_png=artifacts_dir / "pulse_spectrum.png")
    tangi_res = spike_tangi.run_benchmark(output_png=artifacts_dir / "tangi_tracking.png")
    stage_res = spike_stage.run_benchmark(output_png=artifacts_dir / "stage_ar_preview.png")
    drop_res = spike_drop.run_benchmark(output_png=artifacts_dir / "drop_frame_sample.png")

    spikes = {
        "pinepulse": pulse_res,
        "pinetangi": tangi_res,
        "pinestage": stage_res,
        "pinedrop": drop_res,
    }
    all_passed = all(bool(item.get("passed")) for item in spikes.values())
    return {
        "all_passed": all_passed,
        "spikes": spikes,
    }


def run_board_probe() -> Dict[str, Any]:
    """在松果 CAM 板端运行只读硬件探针与算力实测（不改任何系统配置与旧工程）。"""
    import cv2
    import numpy as np

    result: Dict[str, Any] = {
        "board_online": True,
        "platform": platform.platform(),
        "machine": platform.machine(),
        "python": sys.version.split()[0],
        "probed_at_utc": datetime.now(timezone.utc).isoformat(),
    }

    # 1) PinePulse 探针：camera 手动曝光/白平衡锁 API + 板端 160x120 EVM CPU 速度
    cam_probe: Dict[str, Any] = {"has_maix_camera": False, "manual_lock_apis": []}
    try:
        from maix import camera  # type: ignore

        cam_probe["has_maix_camera"] = True
        cam_cls = getattr(camera, "Camera", None)
        if cam_cls is not None:
            methods = [m for m in ("exp_mode", "exposure", "gain", "awb_mode", "luma", "constrast") if hasattr(cam_cls, m)]
            cam_probe["manual_lock_apis"] = methods
        cam_probe["has_ae_mode_enum"] = hasattr(camera, "AeMode")
        cam_probe["has_awb_mode_enum"] = hasattr(camera, "AwbMode")
    except Exception as exc:
        cam_probe["error"] = f"{type(exc).__name__}: {exc}"

    evm = spike_pulse.LaplacianEvmProcessor(fps=30.0, mode="pulse", levels=4, alpha=32.0)
    dummy_frame = np.full((120, 160, 3), 128, dtype=np.uint8)
    t0 = time.perf_counter()
    for _ in range(30):
        evm.process_frame(dummy_frame)
    evm_ms = ((time.perf_counter() - t0) / 30.0) * 1000.0
    cam_probe["board_evm_160x120_ms"] = round(evm_ms, 2)
    cam_probe["board_evm_160x120_fps"] = round(1000.0 / max(1e-3, evm_ms), 1)
    result["pinepulse_board"] = cam_probe

    # 2) PineTangi 探针：检测 /root/models 中 yolo11n_obb / hand_landmarks + maix.nn OBB 类 + 旋钮追踪速度
    models_dir = Path("/root/models")
    obb_models = sorted(p.name for p in models_dir.glob("*obb*")) if models_dir.is_dir() else []
    hand_exists = (models_dir / "hand_landmarks.mud").is_file()
    nn_obb_classes: List[str] = []
    try:
        from maix import nn as _nn  # type: ignore

        nn_obb_classes = sorted(n for n in dir(_nn) if "obb" in n.lower())
    except Exception:
        nn_obb_classes = []
    knob_frame = spike_tangi._render_synthetic_knob_frame(35.0, size=200)
    tracker = spike_tangi.TangibleKnobTracker()
    t1 = time.perf_counter()
    for _ in range(30):
        tracker.update_frame(knob_frame)
    knob_ms = ((time.perf_counter() - t1) / 30.0) * 1000.0
    result["pinetangi_board"] = {
        "obb_models_found": obb_models,
        "nn_obb_classes": nn_obb_classes,
        "hand_landmarks_exists": hand_exists,
        "board_knob_200x200_ms": round(knob_ms, 2),
        "board_knob_200x200_fps": round(1000.0 / max(1e-3, knob_ms), 1),
    }

    # 3) PineStage 探针：maix.uvc + usb-gadget.sh UVC 段落 + 640x480 AR+MJPEG 实测耗时
    uvc_info = spike_stage.UvcBridgeProbe().probe()
    stage_bench = spike_stage.run_benchmark(output_png=None, iterations=12)
    result["pinestage_board"] = {
        "uvc_probe": uvc_info,
        "board_compositor_640x480": stage_bench["compositor_640x480"],
    }

    # 4) PineDrop 探针：彩色喷泉码单帧向量化解调耗时 + 帧级 CRC 校验 + /dev/hidg0 8B 键盘状态
    codec = spike_drop.ColorFountainCodec()
    droplets = codec.encode_stream(b"PineDrop Board Probe Payload" * 40, redundancy=1.2)
    sample_drops = droplets[:15]
    crc_ok_cnt = 0
    t2 = time.perf_counter()
    for d in sample_drops:
        raw_b = codec.demodulate_frame_image(d.image_bgr)
        if codec.unpack_frame_bytes(raw_b) is not None:
            crc_ok_cnt += 1
    demod_ms = ((time.perf_counter() - t2) / max(1, len(sample_drops))) * 1000.0
    gs0_path = Path("/etc/configfs/usb_gadget/g1/functions/hid.GS0/report_length")
    gs0_len = gs0_path.read_text(encoding="utf-8", errors="replace").strip() if gs0_path.is_file() else None
    result["pinedrop_board"] = {
        "board_demod_ms_per_frame": round(demod_ms, 2),
        "board_demod_fps": round(1000.0 / max(1e-3, demod_ms), 1),
        "board_demod_crc_ok": crc_ok_cnt,
        "board_demod_frames_tested": len(sample_drops),
        "dev_hidg0_exists": Path("/dev/hidg0").exists(),
        "hid_gs0_report_length": gs0_len,
    }
    return result


def _build_remote_probe_tar(root_dir: Path = PROJECT_ROOT) -> bytes:
    """将最小必要文件（spikes/、pinecore/hid_bridge.py、tools/run_spikes.py）打入内存 tar.gz。"""
    buf = io.BytesIO()
    include_paths: List[Tuple[Path, str]] = []
    for sub in ("spikes",):
        base = root_dir / sub
        for path in sorted(base.rglob("*.py")):
            if "__pycache__" in path.parts:
                continue
            include_paths.append((path, path.relative_to(root_dir).as_posix()))

    # 仅携带 pinecore/hid_bridge.py 避免无关依赖
    pc_hid = root_dir / "pinecore" / "hid_bridge.py"
    if pc_hid.is_file():
        include_paths.append((pc_hid, "pinecore/hid_bridge.py"))
    run_script = root_dir / "tools" / "run_spikes.py"
    include_paths.append((run_script, "tools/run_spikes.py"))

    with tarfile.open(fileobj=buf, mode="w:gz") as tf:
        # 放一个极简的 pinecore/__init__.py 避免导入全部硬件依赖
        mini_init = b'"""Minimal pinecore shim for temporary spike probe."""\n'
        info_init = tarfile.TarInfo(name="pinecore/__init__.py")
        info_init.size = len(mini_init)
        info_init.mode = 0o644
        tf.addfile(info_init, io.BytesIO(mini_init))

        for local_p, arc in include_paths:
            if arc == "pinecore/__init__.py":
                continue
            raw = local_p.read_bytes()
            info = tarfile.TarInfo(name=arc)
            info.size = len(raw)
            info.mode = 0o644
            tf.addfile(info, io.BytesIO(raw))
    return buf.getvalue()


def _format_rerun_command(remote: str, bind: str, key: str) -> str:
    parts = ["python", "PineSpark-S2/tools/run_spikes.py", "--local", "--remote", remote]
    if bind:
        parts += ["--bind", bind]
    if key:
        parts += ["--key", key]
    return " ".join(f'"{p}"' if (" " in p or "\\" in p) else p for p in parts)


def probe_remote_board(
    remote: str,
    *,
    bind: str = "",
    key: str = "",
    timeout_sec: int = 5,
    root_dir: Path = PROJECT_ROOT,
) -> Dict[str, Any]:
    """探测松果真机是否在线；在线则临时上传到 /tmp 跑板端探针并自动清理，离线则优雅降级。"""
    rerun_cmd = _format_rerun_command(remote, bind, key)
    ssh_base = ["ssh", "-o", "BatchMode=yes", "-o", f"ConnectTimeout={int(timeout_sec)}", "-o", "StrictHostKeyChecking=accept-new"]
    if bind:
        ssh_base += ["-b", bind]
    if key:
        ssh_base += ["-i", key]

    # 1) 快速连通探测
    try:
        ping_proc = subprocess.run(
            ssh_base + [remote, "echo PINESPARK_ONLINE"],
            capture_output=True,
            text=True,
            timeout=timeout_sec + 4,
            check=False,
        )
    except (OSError, subprocess.TimeoutExpired) as exc:
        return {
            "board_online": False,
            "remote": remote,
            "bind": bind,
            "reason": f"{type(exc).__name__}: {exc}",
            "rerun_command": rerun_cmd,
        }

    if ping_proc.returncode != 0 or "PINESPARK_ONLINE" not in (ping_proc.stdout or ""):
        err_msg = (ping_proc.stderr or ping_proc.stdout or f"ssh exit {ping_proc.returncode}").strip()
        return {
            "board_online": False,
            "remote": remote,
            "bind": bind,
            "reason": err_msg[:240],
            "rerun_command": rerun_cmd,
        }

    # 2) 在线：解压到 /tmp 独立临时目录执行 --board 并在 trap 中自动清理，零改动既有工程
    tar_bytes = _build_remote_probe_tar(root_dir=root_dir)
    probe_dir_q = shlex.quote(REMOTE_PROBE_DIR)
    remote_script = (
        f"set -e; rm -rf {probe_dir_q}; mkdir -p {probe_dir_q}; "
        f"trap 'rm -rf {probe_dir_q}' EXIT; "
        f"tar -xzf - -C {probe_dir_q}; "
        f"python3 {probe_dir_q}/tools/run_spikes.py --board"
    )
    try:
        run_proc = subprocess.run(
            ssh_base + [remote, remote_script],
            input=tar_bytes,
            capture_output=True,
            timeout=45,
            check=False,
        )
    except (OSError, subprocess.TimeoutExpired) as exc:
        return {
            "board_online": True,
            "probe_ok": False,
            "remote": remote,
            "reason": f"probe timeout/error: {type(exc).__name__}: {exc}",
            "rerun_command": rerun_cmd,
        }

    stdout_txt = (run_proc.stdout or b"").decode("utf-8", errors="replace").strip()
    stderr_txt = (run_proc.stderr or b"").decode("utf-8", errors="replace").strip()
    if run_proc.returncode != 0:
        return {
            "board_online": True,
            "probe_ok": False,
            "remote": remote,
            "exit_code": run_proc.returncode,
            "stderr": stderr_txt[:400],
            "rerun_command": rerun_cmd,
        }

    try:
        json_text = stdout_txt
        if BOARD_JSON_BEGIN in stdout_txt and BOARD_JSON_END in stdout_txt:
            json_text = stdout_txt.split(BOARD_JSON_BEGIN, 1)[1].split(BOARD_JSON_END, 1)[0].strip()
        else:
            # 兜底：截取首个 `{` 到最后一个 `}`，过滤 MaixPy 退出日志
            l_idx = stdout_txt.find("{")
            r_idx = stdout_txt.rfind("}")
            if l_idx >= 0 and r_idx > l_idx:
                json_text = stdout_txt[l_idx : r_idx + 1]
        parsed = json.loads(json_text)
        parsed["probe_ok"] = True
        parsed["remote"] = remote
        parsed["rerun_command"] = rerun_cmd
        return parsed
    except json.JSONDecodeError as exc:
        return {
            "board_online": True,
            "probe_ok": False,
            "remote": remote,
            "reason": f"JSON 解析失败: {exc}",
            "raw_stdout": stdout_txt[:300],
            "rerun_command": rerun_cmd,
        }


def main(argv: Optional[List[str]] = None) -> int:
    parser = argparse.ArgumentParser(description="PineSpark-S2 大胆新物种 Spike 一键验证工具")
    parser.add_argument("--local", action="store_true", help="本地运行 4 套 Spike 并输出 PNG 与 spike_report.json")
    parser.add_argument("--board", action="store_true", help="在松果板端直接运行硬件只读探针并打印 JSON")
    parser.add_argument("--remote", default="", help="SSH 远程真机目标（如 root@192.168.31.108）")
    parser.add_argument("--bind", default="", help="SSH -b 本地绑定 IP（绕过 TUN 代理）")
    parser.add_argument("--key", default="", help="SSH 私钥路径")
    parser.add_argument("--artifacts-dir", default=str(DEFAULT_ARTIFACTS_DIR), help="产物输出目录")
    parser.add_argument("--require-board", action="store_true", help="若真机离线则将进程返回码置为非零")
    args = parser.parse_args(argv)

    if args.board:
        board_res = run_board_probe()
        print(BOARD_JSON_BEGIN)
        print(json.dumps(board_res, ensure_ascii=False, indent=2))
        print(BOARD_JSON_END)
        return 0

    run_local = args.local or (not args.remote)
    artifacts_dir = Path(args.artifacts_dir)
    artifacts_dir.mkdir(parents=True, exist_ok=True)
    report_path = artifacts_dir / "spike_report.json"

    report: Dict[str, Any] = {
        "schema_version": 1,
        "generated_at_utc": datetime.now(timezone.utc).isoformat(),
        "host_env": {
            "platform": platform.platform(),
            "python": sys.version.split()[0],
        },
    }

    local_ok: Optional[bool] = None
    if run_local:
        local_res = run_local_spikes(artifacts_dir=artifacts_dir)
        report["local"] = local_res
        local_ok = bool(local_res["all_passed"])

    board_ok = True
    if args.remote:
        remote_res = probe_remote_board(args.remote, bind=args.bind, key=args.key)
        report["board_probe"] = remote_res
        if args.require_board and not (remote_res.get("board_online") and remote_res.get("probe_ok")):
            board_ok = False
    else:
        report["board_probe"] = {
            "board_online": None,
            "skipped": True,
            "rerun_command": _format_rerun_command(
                "root@192.168.31.108",
                "192.168.31.135",
                "%USERPROFILE%\\.ssh\\id_ed25519_pineacam",
            ),
        }

    report["overall_local_passed"] = local_ok
    report_path.write_text(json.dumps(report, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")
    print(json.dumps(report, ensure_ascii=False, indent=2))
    effective_local_ok = True if local_ok is None else local_ok
    return 0 if (effective_local_ok and board_ok) else 1


if __name__ == "__main__":
    sys.exit(main())
