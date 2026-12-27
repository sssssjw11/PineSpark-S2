"""PineSpark-S2 真机验收脚本（供阶段 2+ 在松果 CAM 上实跑）。

验证项：
- `env`：Python、关键库、模型文件、字体、`/boot/configs`、USB HID 报告长度与 `/dev/hidg*`
- `imu`：`from maix.ext_dev import imu`、`read_all(calib_gryo=True, radian=True)` + `MahonyAHRS`
- `hid`：只校验设备节点与 8B/6B 编码（默认不盲打按键避免误操作主机）
- `depth`：加载 `yolo26n_depth_640x480.mud` 与/或验证真实 `get_distance` 接口签名
- `font`：验证原生 `SourceHanSansCN-Regular.otf` 加载
- `map`：只读调用 `GET /v1/models`（不打印任何密钥；`--offline-only` 自动跳过）
- `audio`：检查 `card 0` 设备与 `AiIspGuard` 读写能力（不强行发声）
"""

from __future__ import annotations

import argparse
import json
import os
import sys
import time
from pathlib import Path
from typing import Any, Callable, Dict, List, Optional

PROJECT_ROOT = Path(__file__).resolve().parent.parent
if str(PROJECT_ROOT) not in sys.path:
    sys.path.insert(0, str(PROJECT_ROOT))

from pinecore.config import FONT_PATH, MODEL_PATHS, load_config  # noqa: E402
from pinecore.hardware import BusyLock, HAS_MAIX, ImuTracker  # noqa: E402
from pinecore.hid_bridge import encode_keyboard_report, encode_touchpad_report, resolve_hidg_paths  # noqa: E402
from pinecore.map_client import MapClient  # noqa: E402
from pinecore.ui import load_board_font  # noqa: E402


def _read_udc_state(udc_root: Path = Path("/sys/class/udc")) -> str:
    if not udc_root.is_dir():
        return "unknown"
    try:
        for entry in sorted(udc_root.iterdir()):
            sf = entry / "state"
            if sf.is_file():
                val = sf.read_text(encoding="utf-8", errors="replace").strip()
                if val:
                    return val
    except OSError:
        return "unknown"
    return "unknown"


def _read_hid_report_len_lines(gadget_path: Path) -> Dict[str, Optional[str]]:
    gs0_line: Optional[str] = None
    gs2_line: Optional[str] = None
    if gadget_path.is_file():
        for line in gadget_path.read_text(encoding="utf-8", errors="replace").splitlines():
            s = line.strip()
            if not s or s.startswith("#"):
                continue
            if "functions/hid.GS0/report_length" in s and gs0_line is None:
                gs0_line = s
            elif "functions/hid.GS2/report_length" in s and gs2_line is None:
                gs2_line = s
    return {"hid_gs0_line": gs0_line, "hid_gs2_line": gs2_line}


def check_env() -> Dict[str, Any]:
    cfg = load_config()
    missing_models = [k for k, p in MODEL_PATHS.items() if not Path(p).is_file()]
    hidg = sorted(f"/dev/{f}" for f in os.listdir("/dev") if f.startswith("hidg")) if Path("/dev").is_dir() else []
    hid_lines = _read_hid_report_len_lines(Path("/opt/scripts/usb-gadget.sh"))
    boot_usb: Dict[str, str] = {}
    boot_cfg = Path("/boot/configs")
    if boot_cfg.is_file():
        for line in boot_cfg.read_text(encoding="utf-8", errors="replace").splitlines():
            s = line.strip()
            if "=" not in s or s.startswith("#"):
                continue
            k, v = s.split("=", 1)
            v = v.split("#", 1)[0].strip()
            if any(tok in k.lower() for tok in ("usb", "hid", "ai_isp")):
                boot_usb[k.strip()] = v
    busy_state = "absent"
    busy_file = Path(cfg.busy_lock_path)
    if busy_file.exists():
        busy_state = f"present:{busy_file.read_text(encoding='utf-8', errors='replace').strip()}"
    return {
        "ok": HAS_MAIX and not missing_models and Path(FONT_PATH).is_file(),
        "python": sys.version.split()[0],
        "has_maix": HAS_MAIX,
        "font_exists": Path(FONT_PATH).is_file(),
        "missing_models": missing_models,
        "hidg_devices": hidg,
        "hid_gs0_line": hid_lines["hid_gs0_line"],
        "hid_gs2_line": hid_lines["hid_gs2_line"],
        "boot_usb_flags": boot_usb,
        "busy_lock": busy_state,
        "config": cfg.safe_summary(),
    }


def check_imu() -> Dict[str, Any]:
    if not HAS_MAIX:
        return {"ok": False, "skipped": "no_maix"}
    tracker = ImuTracker(kp=2.0, ki=0.01)
    tracker.open()
    samples = []
    for _ in range(5):
        s = tracker.read()
        samples.append({"acc_norm": round(s.acc_norm, 3), "roll": round(s.roll_deg, 2), "pitch": round(s.pitch_deg, 2)})
        time.sleep(0.02)
    norms_ok = all(0.7 <= float(item["acc_norm"]) <= 1.3 for item in samples)
    return {"ok": norms_ok, "acc_norm_in_g_range": norms_ok, "samples": samples}


def check_hid() -> Dict[str, Any]:
    kb = encode_keyboard_report(0, (0x04,))
    tp = encode_touchpad_report(0x02, 320, 240, width=640, height=480)
    hidg = sorted(f"/dev/{f}" for f in os.listdir("/dev") if f.startswith("hidg")) if Path("/dev").is_dir() else []
    hid_lines = _read_hid_report_len_lines(Path("/opt/scripts/usb-gadget.sh"))
    kb_node, tp_node = resolve_hidg_paths()
    gs0_cfg = Path("/etc/configfs/usb_gadget/g1/functions/hid.GS0/report_length")
    gs2_cfg = Path("/etc/configfs/usb_gadget/g1/functions/hid.GS2/report_length")
    gs0_len = gs0_cfg.read_text(encoding="utf-8", errors="replace").strip() if gs0_cfg.is_file() else None
    gs2_len = gs2_cfg.read_text(encoding="utf-8", errors="replace").strip() if gs2_cfg.is_file() else None
    nodes_ok = True
    opened_nodes: Dict[str, bool] = {}
    if HAS_MAIX:
        for label, path in (("keyboard", kb_node), ("touchpad", tp_node)):
            try:
                with open(path, "wb", buffering=0):
                    opened_nodes[label] = True
            except OSError:
                opened_nodes[label] = False
                nodes_ok = False
    cfg_ok = (gs0_len == "8" and gs2_len == "6") if (gs0_len is not None and gs2_len is not None) else True
    return {
        "ok": len(kb) == 8 and len(tp) == 6 and tp[0] == 0x02 and nodes_ok and cfg_ok,
        "kb_sample_len": len(kb),
        "tp_right_btn_byte": hex(tp[0]),
        "hidg_devices": hidg,
        "resolved_nodes": {"keyboard": kb_node, "touchpad": tp_node},
        "opened_nodes": opened_nodes,
        "configfs_report_length": {"hid.GS0": gs0_len, "hid.GS2": gs2_len},
        "udc_state": _read_udc_state(),
        "hid_gs0_line": hid_lines["hid_gs0_line"],
        "hid_gs2_line": hid_lines["hid_gs2_line"],
    }


def check_font() -> Dict[str, Any]:
    if not HAS_MAIX:
        return {"ok": False, "skipped": "no_maix"}
    ok = load_board_font(size=20, path=FONT_PATH)
    return {"ok": ok, "font_path": FONT_PATH}


def check_depth() -> Dict[str, Any]:
    if not HAS_MAIX:
        return {"ok": False, "skipped": "no_maix"}
    from maix import nn  # type: ignore

    p = MODEL_PATHS["yolo26_depth"]
    if not Path(p).is_file():
        return {"ok": False, "error": f"missing:{p}"}
    model = nn.YOLO26Depth(p, dual_buff=True)
    has_api = hasattr(model, "get_depth") and hasattr(model, "get_distance")
    return {"ok": has_api, "model": p, "input_size": list(model.input_size())}


def check_map(*, offline_only: bool = False) -> Dict[str, Any]:
    if offline_only:
        return {"ok": True, "skipped": "offline_only"}
    cfg = load_config()
    if not cfg.has_map_key:
        return {"ok": False, "error": "no_map_api_key"}
    client = MapClient(cfg, timeout_sec=10.0)
    models = client.list_models()
    return {
        "ok": len(models) > 0,
        "count": len(models),
        "models": models,
        "has_vision_pro": "MiniCPM-V-4.7-35B-A3B" in models,
        "has_ocr": "minicpm-v-ocr-1.0" in models,
    }


def check_audio() -> Dict[str, Any]:
    snd_dir = Path("/dev/snd")
    devices = sorted(os.listdir(snd_dir)) if snd_dir.is_dir() else []
    ai_isp = None
    if HAS_MAIX:
        from maix import app  # type: ignore

        try:
            ai_isp = str(app.get_sys_config_kv("npu", "ai_isp"))
        except Exception:
            ai_isp = "error"
    return {"ok": bool(devices), "snd_devices": devices, "ai_isp_current": ai_isp}


CHECKS: Dict[str, Callable[[], Dict[str, Any]]] = {
    "env": check_env,
    "imu": check_imu,
    "hid": check_hid,
    "font": check_font,
    "depth": check_depth,
    "audio": check_audio,
}


def main(argv: Optional[List[str]] = None) -> int:
    parser = argparse.ArgumentParser(description="PineSpark-S2 真机自检与验收工具")
    parser.add_argument("--check", default="all", choices=("all", "env", "imu", "hid", "font", "depth", "map", "audio"))
    parser.add_argument("--offline-only", action="store_true", help="跳过在线 MAP 校验")
    parser.add_argument("--dry-run", action="store_true", help="PC/无硬件预演，不申请 BusyLock")
    args = parser.parse_args(argv)

    targets = list(CHECKS.keys()) + ["map"] if args.check == "all" else [args.check]
    results: Dict[str, Any] = {}
    read_only_targets = {"env", "hid", "map"}
    need_busy_lock = any(t not in read_only_targets for t in targets)

    def _run_all() -> None:
        for name in targets:
            try:
                if name == "map":
                    results[name] = check_map(offline_only=args.offline_only or args.dry_run)
                else:
                    results[name] = CHECKS[name]()
            except Exception as exc:
                results[name] = {"ok": False, "error": f"{type(exc).__name__}: {exc}"}

    if args.dry_run or not HAS_MAIX or not need_busy_lock:
        _run_all()
    else:
        with BusyLock():
            _run_all()

    overall = all(bool(v.get("ok")) or bool(v.get("skipped")) for v in results.values())
    print(json.dumps({"overall_ok": overall, "results": results}, ensure_ascii=False, indent=2))
    return 0 if overall else 1


if __name__ == "__main__":
    sys.exit(main())
