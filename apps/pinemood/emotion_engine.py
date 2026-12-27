"""PineMood 端侧微表情 EMA 平滑、滞回防抖与氛围状态机（纯 Python）。

隐私铁律：
- 本模块及整个 `apps/pinemood/` 严禁导入 `MapClient` 或发出任何云端人脸上传请求；
- 所有情绪推理仅在松果 CAM NPU 本地完成，仅输出聚合氛围 preset 键至米家安全护栏。
"""

from __future__ import annotations

import math
from dataclasses import dataclass
from typing import Dict, List, Mapping, Optional, Tuple

EMOTION_LABELS: Tuple[str, ...] = (
    "angry",
    "disgust",
    "fear",
    "happy",
    "sad",
    "surprise",
    "neutral",
)

EMOTION_ZH: Dict[str, str] = {
    "angry": "烦躁",
    "disgust": "厌倦",
    "fear": "紧张",
    "happy": "开心",
    "sad": "低落",
    "surprise": "惊喜",
    "neutral": "平静",
}

EMOTION_COLORS: Dict[str, Tuple[int, int, int]] = {
    "angry": (239, 68, 68),
    "disgust": (245, 158, 11),
    "fear": (168, 85, 247),
    "happy": (244, 114, 182),
    "sad": (56, 189, 248),
    "surprise": (250, 204, 21),
    "neutral": (52, 211, 153),
}

# 情绪 → 安全米家氛围预设映射
EMOTION_TO_MOOD: Dict[str, str] = {
    "angry": "relax",
    "disgust": "relax",
    "fear": "relax",
    "sad": "relax",
    "happy": "party",
    "surprise": "party",
    "neutral": "focus",
}

MOOD_PRESETS: Dict[str, Dict[str, object]] = {
    "relax": {
        "label": "舒缓减压",
        "desc": "暖灯45%·轻合窗帘",
        "color": (56, 189, 248),
        "b25_duty": 28.0,
    },
    "party": {
        "label": "活力派对",
        "desc": "亮灯90%·拉开窗帘",
        "color": (244, 114, 182),
        "b25_duty": 85.0,
    },
    "focus": {
        "label": "专注护眼",
        "desc": "护眼灯75%·稳态",
        "color": (52, 211, 153),
        "b25_duty": 45.0,
    },
    "sleep": {
        "label": "静谧助眠",
        "desc": "关安全灯·合窗帘",
        "color": (129, 140, 248),
        "b25_duty": 0.0,
    },
}


@dataclass(frozen=True)
class MoodSnapshot:
    dominant: str
    dominant_zh: str
    confidence: float
    scores: Dict[str, float]
    recommended_mood: str
    recommended_label: str
    hold_progress: float       # 0.0 .. 1.0 滞回稳定进度
    cooldown_left: float       # 秒
    should_auto_apply: bool
    face_detected: bool


def normalize_emotion_scores(raw: Mapping[str, float]) -> Dict[str, float]:
    out: Dict[str, float] = {}
    total = 0.0
    for lbl in EMOTION_LABELS:
        v = float(raw.get(lbl, 0.0) or 0.0)
        if not math.isfinite(v) or v < 0.0:
            v = 0.0
        out[lbl] = v
        total += v
    if total <= 1e-6:
        out = {lbl: (1.0 if lbl == "neutral" else 0.0) for lbl in EMOTION_LABELS}
        return out
    return {lbl: out[lbl] / total for lbl in EMOTION_LABELS}


def parse_classifier_result(
    res: Optional[List[Tuple[int, float]]],
    labels: Optional[List[str]] = None,
) -> Dict[str, float]:
    """将 MaixPy `nn.Classifier.classify()` 输出的 `[(idx, score), ...]` 转为概率字典。"""
    names = list(labels) if labels else list(EMOTION_LABELS)
    raw: Dict[str, float] = {lbl: 0.0 for lbl in EMOTION_LABELS}
    if not res:
        return normalize_emotion_scores(raw)
    for item in res:
        try:
            idx, score = int(item[0]), float(item[1])
        except (TypeError, ValueError, IndexError):
            continue
        if 0 <= idx < len(names):
            lbl = str(names[idx]).strip().lower()
            if lbl in raw and math.isfinite(score):
                raw[lbl] = max(raw[lbl], score)
    return normalize_emotion_scores(raw)


class MoodStateMachine:
    """EMA 平滑 + 滞回防抖（hold_sec）+ 冷却防闪灯迪厅（cooldown_sec）状态机。"""

    def __init__(
        self,
        *,
        ema_alpha: float = 0.35,
        hold_sec: float = 2.5,
        cooldown_sec: float = 12.0,
        min_confidence: float = 0.34,
    ) -> None:
        self.ema_alpha = max(0.05, min(1.0, float(ema_alpha)))
        self.hold_sec = max(0.2, float(hold_sec))
        self.cooldown_sec = max(0.0, float(cooldown_sec))
        self.min_confidence = max(0.15, min(0.95, float(min_confidence)))
        self._ema: Dict[str, float] = {lbl: (1.0 if lbl == "neutral" else 0.0) for lbl in EMOTION_LABELS}
        self._candidate_mood: str = "focus"
        self._candidate_since: Optional[float] = None
        self._last_apply_ts: float = -1e9
        self.active_mood: str = "focus"

    def mark_applied(self, mood_key: str, now: float) -> None:
        if mood_key in MOOD_PRESETS:
            self.active_mood = mood_key
        self._last_apply_ts = float(now)
        self._candidate_since = None

    def update(
        self,
        raw_scores: Mapping[str, float],
        now: float,
        *,
        face_detected: bool = True,
    ) -> MoodSnapshot:
        cur = float(now)
        norm = normalize_emotion_scores(raw_scores)
        a = self.ema_alpha
        if face_detected:
            for lbl in EMOTION_LABELS:
                self._ema[lbl] = a * norm[lbl] + (1.0 - a) * self._ema[lbl]
            # 归一化保证和为 1
            s = sum(self._ema.values()) or 1.0
            for lbl in EMOTION_LABELS:
                self._ema[lbl] /= s

        dominant = max(EMOTION_LABELS, key=lambda k: self._ema[k])
        conf = self._ema[dominant]
        rec_mood = EMOTION_TO_MOOD.get(dominant, "focus")
        cd_left = max(0.0, self.cooldown_sec - (cur - self._last_apply_ts))

        should_auto = False
        hold_prog = 0.0
        if face_detected and conf >= self.min_confidence:
            if rec_mood != self._candidate_mood:
                self._candidate_mood = rec_mood
                self._candidate_since = cur
            elif self._candidate_since is None:
                self._candidate_since = cur
            elapsed = max(0.0, cur - (self._candidate_since or cur))
            hold_prog = max(0.0, min(1.0, elapsed / self.hold_sec))
            if elapsed >= self.hold_sec and cd_left <= 0.0 and rec_mood != self.active_mood:
                should_auto = True
        else:
            self._candidate_since = None

        return MoodSnapshot(
            dominant=dominant,
            dominant_zh=EMOTION_ZH.get(dominant, dominant),
            confidence=conf,
            scores=dict(self._ema),
            recommended_mood=rec_mood,
            recommended_label=str(MOOD_PRESETS[rec_mood]["label"]),
            hold_progress=hold_prog,
            cooldown_left=cd_left,
            should_auto_apply=should_auto,
            face_detected=face_detected,
        )


class DemoEmotionGenerator:
    """零道具现场演示用的平滑微表情分布生成器（无真人入镜时自动启用）。"""

    def __init__(self, preset: str = "party") -> None:
        self.preset = preset if preset in MOOD_PRESETS else "party"

    def sample(self, t: float) -> Dict[str, float]:
        wave = 0.5 + 0.5 * math.sin(t * 1.4)
        jitter = 0.04 * math.sin(t * 3.1)
        if self.preset == "party":
            return normalize_emotion_scores(
                {
                    "happy": 0.62 + 0.14 * wave,
                    "surprise": 0.16 + 0.05 * (1.0 - wave),
                    "neutral": 0.12 + max(0.0, jitter),
                    "angry": 0.02,
                    "sad": 0.02,
                    "fear": 0.02,
                    "disgust": 0.02,
                }
            )
        if self.preset == "relax":
            return normalize_emotion_scores(
                {
                    "sad": 0.42 + 0.10 * wave,
                    "angry": 0.18 + 0.06 * (1.0 - wave),
                    "neutral": 0.24,
                    "fear": 0.07,
                    "disgust": 0.05,
                    "happy": 0.02,
                    "surprise": 0.02,
                }
            )
        if self.preset == "sleep":
            return normalize_emotion_scores(
                {
                    "neutral": 0.34,
                    "sad": 0.46 + 0.08 * wave,
                    "disgust": 0.06,
                    "fear": 0.05,
                    "happy": 0.04,
                    "angry": 0.03,
                    "surprise": 0.02,
                }
            )
        return normalize_emotion_scores(
            {
                "neutral": 0.68 + 0.08 * wave,
                "happy": 0.14,
                "surprise": 0.06,
                "sad": 0.04,
                "angry": 0.03,
                "fear": 0.03,
                "disgust": 0.02,
            }
        )
