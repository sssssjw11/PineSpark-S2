"""PineSketch 隐藏大招：478 点视线偏航 + 上下唇活跃度 ASD 零唤醒词门控。

设计借鉴香橙派 `physical-ai` 的主动说话人检测（Active Speaker Detection）思想：
- 利用板上原生 `nn.FaceLandmarks("/root/models/face_landmarks.mud")` 478 点人脸网格；
- 计算鼻尖(1) 相对双眼中线(33/133/362/263) 的偏航角 `yaw_deg` 及抬头俯仰代理 `pitch_deg`，
  判断是否正抬头看向松果镜头；
- 计算上下内唇关键点(13/14) 归一化开合比方差/峰峰值（唇动活跃度 ASD）；
- 仅当 `looking_at_cam and lip_active` 持续满足 `activate_sec`（默认 0.45s）才激活语音指令态，
  **低头画画或转头与旁人说话零误触发**！
"""

from __future__ import annotations

import math
import statistics
from collections import deque
from dataclasses import dataclass
from typing import Any, Deque, List, Optional, Sequence, Tuple

# MediaPipe 478 点标准人脸关键点索引
IDX_NOSE_TIP = 1
IDX_FOREHEAD = 10
IDX_CHIN = 152
IDX_LEFT_EYE_OUTER = 33
IDX_LEFT_EYE_INNER = 133
IDX_RIGHT_EYE_INNER = 362
IDX_RIGHT_EYE_OUTER = 263
IDX_LIP_UPPER_INNER = 13
IDX_LIP_LOWER_INNER = 14
IDX_MOUTH_LEFT = 61
IDX_MOUTH_RIGHT = 291


@dataclass(frozen=True)
class GazeAsdConfig:
    """视线 + 唇动 ASD 零唤醒词防误触阈值。"""

    yaw_threshold_deg: float = 18.0       # |yaw| <= 18° 视为正视镜头
    pitch_min_deg: float = -18.0          # 低于 -18° 视为低头画画
    pitch_max_deg: float = 20.0           # 高于 +20° 视为仰头看别处
    lip_window_frames: int = 12
    lip_var_threshold: float = 0.0028     # 归一化唇开合度方差阈值
    lip_span_threshold: float = 0.09      # 滑窗内峰峰值开合变化阈值（至少张闭动作）
    activate_sec: float = 0.42            # 连续满足多少秒激活
    release_sec: float = 0.65             # 句间停顿释放滞回


@dataclass(frozen=True)
class GazeAsdState:
    """单帧视线与唇动 ASD 解算快照。"""

    has_face: bool
    yaw_deg: float
    pitch_deg: float
    looking_at_cam: bool
    lip_opening: float
    lip_variance: float
    lip_span: float
    lip_active: bool
    voice_active: bool
    reason: str

    def to_dict(self) -> dict[str, Any]:
        return {
            "has_face": self.has_face,
            "yaw_deg": round(self.yaw_deg, 1),
            "pitch_deg": round(self.pitch_deg, 1),
            "looking_at_cam": self.looking_at_cam,
            "lip_opening": round(self.lip_opening, 3),
            "lip_variance": round(self.lip_variance, 5),
            "lip_span": round(self.lip_span, 3),
            "lip_active": self.lip_active,
            "voice_active": self.voice_active,
            "reason": self.reason,
        }


def _valid_xy(x: Any, y: Any) -> Optional[Tuple[float, float]]:
    if isinstance(x, bool) or isinstance(y, bool):
        return None
    try:
        fx, fy = float(x), float(y)
    except (TypeError, ValueError):
        return None
    if not (math.isfinite(fx) and math.isfinite(fy)):
        return None
    if fx < 0.0 or fy < 0.0:
        return None
    return (fx, fy)


def parse_face_landmarks_flat(points: Sequence[Any]) -> List[Optional[Tuple[float, float]]]:
    """安全解析 MaixPy `nn.FaceLandmarks` 扁平数组（478 点 2D: 956 项，或 3D: 1434 项）及元组列表。"""
    if not points:
        return []
    first = points[0]
    if isinstance(first, (int, float)) and not isinstance(first, bool):
        n = len(points)
        # 严格优先识别官方 478×2 = 956 项扁平 2D 数组
        if n == 478 * 2 or n == 468 * 2 or (n < 1200 and n % 2 == 0):
            stride = 2
        elif n >= 468 * 3 and n % 3 == 0:
            stride = 3
        else:
            stride = 2
        count = min(478, n // stride)
        return [_valid_xy(points[i * stride], points[i * stride + 1]) for i in range(count)]

    out: List[Optional[Tuple[float, float]]] = []
    for pt in list(points)[:478]:
        if isinstance(pt, (tuple, list)) and len(pt) >= 2:
            out.append(_valid_xy(pt[0], pt[1]))
        elif isinstance(pt, dict) and "x" in pt and "y" in pt:
            out.append(_valid_xy(pt["x"], pt["y"]))
        elif hasattr(pt, "x") and hasattr(pt, "y"):
            out.append(_valid_xy(pt.x, pt.y))
        else:
            out.append(None)
    return out


def _get_pt(lms: Sequence[Optional[Tuple[float, float]]], idx: int) -> Optional[Tuple[float, float]]:
    if 0 <= idx < len(lms):
        return lms[idx]
    return None


def estimate_head_gaze(lms: Sequence[Optional[Tuple[float, float]]]) -> Optional[Tuple[float, float]]:
    """根据鼻尖与双眼中线估算 `(yaw_deg, pitch_deg)` 相对镜头偏角。"""
    nose = _get_pt(lms, IDX_NOSE_TIP)
    le_o = _get_pt(lms, IDX_LEFT_EYE_OUTER)
    le_i = _get_pt(lms, IDX_LEFT_EYE_INNER)
    re_i = _get_pt(lms, IDX_RIGHT_EYE_INNER)
    re_o = _get_pt(lms, IDX_RIGHT_EYE_OUTER)
    if nose is None or le_o is None or re_o is None:
        return None

    if le_i is not None and re_i is not None:
        eye_cx = 0.25 * (le_o[0] + le_i[0] + re_i[0] + re_o[0])
        eye_cy = 0.25 * (le_o[1] + le_i[1] + re_i[1] + re_o[1])
    else:
        eye_cx = 0.5 * (le_o[0] + re_o[0])
        eye_cy = 0.5 * (le_o[1] + re_o[1])

    # 将鼻尖相对双眼中线的偏移投影到双眼中线正交轴，消除用户歪头（Roll）引起的假偏航
    ex = re_o[0] - le_o[0]
    ey = re_o[1] - le_o[1]
    eye_span = math.hypot(ex, ey)
    if eye_span < 1e-4:
        return None
    ux, uy = ex / eye_span, ey / eye_span
    vx, vy = -uy, ux  # 眼线法向（指向面部下方）
    dnx = nose[0] - eye_cx
    dny = nose[1] - eye_cy
    yaw_proj = dnx * ux + dny * uy
    drop_proj = dnx * vx + dny * vy
    yaw_ratio = yaw_proj / (0.5 * eye_span)
    yaw_deg = max(-75.0, min(75.0, yaw_ratio * 42.0))

    # 结合额头(10)与下巴(152)估算低头画画俯仰代理（正面平视鼻尖在眼线下方约 0.34 脸高）
    forehead = _get_pt(lms, IDX_FOREHEAD)
    chin = _get_pt(lms, IDX_CHIN)
    if forehead is not None and chin is not None:
        face_h = math.hypot(chin[0] - forehead[0], chin[1] - forehead[1])
        if face_h > 1e-4:
            neutral_ratio = 0.34
            nose_drop = drop_proj / face_h
            # 低头画画 -> nose_drop 明显增大（> 0.34）-> pitch 为负
            pitch_deg = max(-60.0, min(60.0, (neutral_ratio - nose_drop) * 140.0))
        else:
            pitch_deg = 0.0
    else:
        pitch_deg = 0.0

    return (yaw_deg, pitch_deg)


def compute_lip_opening(lms: Sequence[Optional[Tuple[float, float]]]) -> Optional[float]:
    """计算上下内唇(13/14)归一化开合比（免疫人脸远近缩放）。"""
    upper = _get_pt(lms, IDX_LIP_UPPER_INNER)
    lower = _get_pt(lms, IDX_LIP_LOWER_INNER)
    if upper is None or lower is None:
        return None
    lip_dist = math.hypot(lower[0] - upper[0], lower[1] - upper[1])

    ml = _get_pt(lms, IDX_MOUTH_LEFT)
    mr = _get_pt(lms, IDX_MOUTH_RIGHT)
    if ml is not None and mr is not None:
        mouth_w = math.hypot(mr[0] - ml[0], mr[1] - ml[1])
        if mouth_w > 1e-4:
            return lip_dist / mouth_w

    le = _get_pt(lms, IDX_LEFT_EYE_OUTER)
    re = _get_pt(lms, IDX_RIGHT_EYE_OUTER)
    if le is not None and re is not None:
        eye_span = math.hypot(re[0] - le[0], re[1] - le[1])
        if eye_span > 1e-4:
            return lip_dist / (0.65 * eye_span)
    return None


class GazeAsdGate:
    """视线 + 唇动活跃度零唤醒词门控状态机（防低头画画/侧头聊天误触发）。"""

    def __init__(self, config: Optional[GazeAsdConfig] = None) -> None:
        self.config = config or GazeAsdConfig()
        self._lip_hist: Deque[float] = deque(maxlen=max(4, int(self.config.lip_window_frames)))
        self._both_since: Optional[float] = None
        self._last_ok_ts: float = -1e9
        self.voice_active = False

    def reset(self) -> None:
        self._lip_hist.clear()
        self._both_since = None
        self._last_ok_ts = -1e9
        self.voice_active = False

    def update_raw(self, raw_points: Sequence[Any], timestamp: float) -> GazeAsdState:
        lms = parse_face_landmarks_flat(raw_points)
        return self.update_landmarks(lms, timestamp)

    def update_landmarks(self, lms: Sequence[Optional[Tuple[float, float]]], timestamp: float) -> GazeAsdState:
        cfg = self.config
        if not math.isfinite(timestamp):
            return GazeAsdState(
                has_face=False,
                yaw_deg=0.0,
                pitch_deg=0.0,
                looking_at_cam=False,
                lip_opening=0.0,
                lip_variance=0.0,
                lip_span=0.0,
                lip_active=False,
                voice_active=self.voice_active,
                reason="无效时间戳",
            )
        gaze = estimate_head_gaze(lms)
        lip = compute_lip_opening(lms)
        if gaze is None or lip is None:
            self._lip_hist.clear()
            self._both_since = None
            if self.voice_active and (timestamp - self._last_ok_ts) >= cfg.release_sec:
                self.voice_active = False
            return GazeAsdState(
                has_face=False,
                yaw_deg=0.0,
                pitch_deg=0.0,
                looking_at_cam=False,
                lip_opening=0.0,
                lip_variance=0.0,
                lip_span=0.0,
                lip_active=False,
                voice_active=self.voice_active,
                reason="未检测到完整人脸网格",
            )

        yaw_deg, pitch_deg = gaze
        looking = abs(yaw_deg) <= cfg.yaw_threshold_deg and cfg.pitch_min_deg <= pitch_deg <= cfg.pitch_max_deg
        if not looking:
            # 关键防误触：低头画画或转头与旁人说话时立即清空唇动滑窗，防止抬头闭嘴瞬间被旧方差误触发
            self._lip_hist.clear()
            lip_var = 0.0
            lip_span = 0.0
            lip_active = False
        else:
            self._lip_hist.append(lip)
            if len(self._lip_hist) >= 4:
                lip_var = float(statistics.pvariance(self._lip_hist))
                lip_span = max(self._lip_hist) - min(self._lip_hist)
            else:
                lip_var = 0.0
                lip_span = 0.0
            lip_active = lip_var >= cfg.lip_var_threshold or lip_span >= cfg.lip_span_threshold

        if looking and lip_active:
            self._last_ok_ts = float(timestamp)
            if self._both_since is None:
                self._both_since = float(timestamp)
            elif (float(timestamp) - self._both_since) >= cfg.activate_sec:
                self.voice_active = True
            reason = "注视+唇动已激活" if self.voice_active else "确认注视开口中…"
        else:
            self._both_since = None
            if self.voice_active and (float(timestamp) - self._last_ok_ts) >= cfg.release_sec:
                self.voice_active = False
            if not looking:
                reason = "低头画画(静音保护)" if pitch_deg < cfg.pitch_min_deg else "视线偏离镜头(静音)"
            elif not lip_active:
                reason = "正视但未开口"
            else:
                reason = "语音保持中"

        return GazeAsdState(
            has_face=True,
            yaw_deg=yaw_deg,
            pitch_deg=pitch_deg,
            looking_at_cam=looking,
            lip_opening=lip,
            lip_variance=lip_var,
            lip_span=lip_span,
            lip_active=lip_active,
            voice_active=self.voice_active,
            reason=reason,
        )
