"""PinePulse Spike：非接触光学脉搏（EVM + 三路 rPPG）与亚像素机械微振测频。

核心算法组件（纯标准库 + numpy + cv2，零 PIL / 零 scipy）：
1. `LaplacianEvmProcessor`：4 级拉普拉斯金字塔 + 零闪双一阶 IIR 带通放大（支持 `pulse` 0.75–3.0 Hz 与 `motion` 2.0–10.0 Hz）；
2. `RppgEstimator`：POS + CHROM + 归一化绿通道三路并发带通 + Hann 窗 + 2048 点 FFT + 频谱 SNR 置信度择优；
3. `VibrationFreqEstimator`：基于亚像素梯度光流的 ROI 时序位移提取与 2048 点 FFT 共振主频估计；
4. `run_benchmark()`：标定合成基准（72.0 BPM 0.8% 绿通道调制 + 强光照漂移 + 噪声；4.20 Hz 0.35 px 亚像素微振），
   生成高清暗色工程图表 `artifacts/spikes/pulse_spectrum.png`。
"""

from __future__ import annotations

import math
import time
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any, Dict, List, Optional, Sequence, Tuple

import cv2
import numpy as np

from . import (
    PALETTE_RGB,
    draw_badge,
    draw_chart_axes,
    draw_legend,
    draw_rounded_panel,
    plot_polyline,
    rgb_to_bgr,
    save_png_unicode,
)

PULSE_BAND_HZ: Tuple[float, float] = (0.75, 3.0)
MOTION_BAND_HZ: Tuple[float, float] = (2.0, 10.0)


def _iir_alpha(cutoff_hz: float, fps: float) -> float:
    """将连续时间截止频率转换为稳定的一阶 IIR 指数平滑系数。"""
    if fps <= 0.0:
        raise ValueError(f"fps 必须为正数，实际 {fps}")
    if cutoff_hz <= 0.0:
        raise ValueError(f"截止频率必须为正数，实际 {cutoff_hz}")
    nyq = 0.5 * fps
    fc = min(float(cutoff_hz), nyq * 0.96)
    return float(1.0 - math.exp(-2.0 * math.pi * fc / fps))


def _detrend_linear(signal: np.ndarray) -> np.ndarray:
    """去除一维信号的直流偏置与线性漂移。"""
    n = signal.size
    if n < 2:
        return signal - np.mean(signal) if n == 1 else signal.copy()
    x = np.arange(n, dtype=np.float64)
    xm = 0.5 * (n - 1)
    ym = float(np.mean(signal))
    dx = x - xm
    denom = float(np.dot(dx, dx))
    slope = float(np.dot(dx, signal - ym)) / denom if denom > 1e-12 else 0.0
    return signal - (ym + slope * dx)


def _fft_bandpass(signal: np.ndarray, fps: float, low_hz: float, high_hz: float, taper_hz: float = 0.12) -> np.ndarray:
    """纯 numpy 零相位余弦过渡带通滤波，无群延迟且避免方窗振铃。"""
    n = signal.size
    if n < 4:
        return np.zeros_like(signal, dtype=np.float64)
    sig = _detrend_linear(np.asarray(signal, dtype=np.float64))
    spec = np.fft.rfft(sig)
    freqs = np.fft.rfftfreq(n, d=1.0 / fps)

    mask = np.zeros_like(freqs, dtype=np.float64)
    taper = max(0.02, min(float(taper_hz), 0.25 * (high_hz - low_hz)))
    lo_in = low_hz + taper
    hi_in = high_hz - taper

    # 通带内部为 1
    mask[(freqs >= lo_in) & (freqs <= hi_in)] = 1.0
    # 下过渡带余弦平滑
    lo_zone = (freqs >= low_hz) & (freqs < lo_in)
    if np.any(lo_zone):
        mask[lo_zone] = 0.5 * (1.0 - np.cos(math.pi * (freqs[lo_zone] - low_hz) / max(1e-9, lo_in - low_hz)))
    # 上过渡带余弦平滑
    hi_zone = (freqs > hi_in) & (freqs <= high_hz)
    if np.any(hi_zone):
        mask[hi_zone] = 0.5 * (1.0 + np.cos(math.pi * (freqs[hi_zone] - hi_in) / max(1e-9, high_hz - hi_in)))

    return np.fft.irfft(spec * mask, n=n)


def _parabolic_peak_freq(freqs: np.ndarray, power: np.ndarray, idx: int) -> float:
    """在 FFT 功率谱峰值处做三点抛物线插值，获得亚 bin 频率精度。"""
    if idx <= 0 or idx >= power.size - 1:
        return float(freqs[idx])
    y0 = float(power[idx - 1])
    y1 = float(power[idx])
    y2 = float(power[idx + 1])
    denom = y0 - 2.0 * y1 + y2
    if abs(denom) < 1e-18:
        return float(freqs[idx])
    delta = max(-0.5, min(0.5, 0.5 * (y0 - y2) / denom))
    df = float(freqs[1] - freqs[0])
    return float(freqs[idx] + delta * df)


def _analyze_spectrum(
    filtered_sig: np.ndarray,
    fps: float,
    band_hz: Tuple[float, float],
    *,
    n_fft: int = 2048,
    peak_half_width_hz: float = 0.15,
) -> Tuple[float, float, float, np.ndarray, np.ndarray]:
    """对滤波后信号加 Hann 窗执行 2048 点 FFT，返回 `(peak_hz, snr_db, confidence, freqs, power)`。"""
    n = filtered_sig.size
    n_fft_eff = max(int(n_fft), int(1 << (n - 1).bit_length()))
    win = np.hanning(n)
    win_energy = float(np.sum(win**2)) + 1e-12
    sig_w = (filtered_sig - np.mean(filtered_sig)) * win
    spec = np.fft.rfft(sig_w, n=n_fft_eff)
    power = (np.abs(spec) ** 2) / win_energy
    freqs = np.fft.rfftfreq(n_fft_eff, d=1.0 / fps)

    lo, hi = band_hz
    band_mask = (freqs >= lo) & (freqs <= hi)
    if not np.any(band_mask):
        return 0.0, -30.0, 0.0, freqs, power

    band_indices = np.flatnonzero(band_mask)
    if float(np.max(power[band_indices])) <= 1e-18:
        return 0.0, -30.0, 0.0, freqs, power

    rel_idx = int(np.argmax(power[band_indices]))
    peak_idx = int(band_indices[rel_idx])
    peak_hz = _parabolic_peak_freq(freqs, power, peak_idx)

    # 主峰邻域（±peak_half_width_hz）功率 vs 通带内其余噪声功率
    sig_mask = band_mask & (np.abs(freqs - peak_hz) <= peak_half_width_hz)
    noise_mask = band_mask & (~sig_mask)
    p_sig = float(np.sum(power[sig_mask]))
    p_noise = float(np.sum(power[noise_mask]))
    total = p_sig + p_noise
    if total <= 1e-18:
        return 0.0, -30.0, 0.0, freqs, power

    snr_ratio = p_sig / (p_noise + 1e-15)
    snr_db = float(10.0 * math.log10(max(1e-6, snr_ratio)))
    # 基于频谱 SNR(dB) 的 Sigmoid 置信度映射：
    # 纯白噪声最大随机峰通常 SNR <= 0 dB (conf <= 0.25)，真实脉搏 SNR >= 3 dB (conf >= 0.55)
    confidence = float(1.0 / (1.0 + math.exp(-0.45 * (snr_db - 2.5))))
    return peak_hz, snr_db, confidence, freqs, power


class LaplacianEvmProcessor:
    """4 级拉普拉斯金字塔欧拉视频放大（EVM）处理器，内置零闪双一阶 IIR 带通。"""

    def __init__(
        self,
        *,
        fps: float = 30.0,
        mode: str = "pulse",
        levels: int = 4,
        alpha: Optional[float] = None,
        band_hz: Optional[Tuple[float, float]] = None,
        fine_attenuation: float = 0.25,
        coarse_gain: Optional[float] = None,
    ) -> None:
        if mode not in ("pulse", "motion"):
            raise ValueError(f"mode 仅支持 'pulse' 或 'motion'，收到 {mode!r}")
        if levels < 2 or levels > 6:
            raise ValueError(f"levels 必须在 2..6 之间，实际 {levels}")
        self.fps = float(fps)
        self.mode = mode
        self.levels = int(levels)
        self.band_hz = PULSE_BAND_HZ if band_hz is None and mode == "pulse" else (
            MOTION_BAND_HZ if band_hz is None else (float(band_hz[0]), float(band_hz[1]))
        )
        if not (0.0 < self.band_hz[0] < self.band_hz[1]):
            raise ValueError(f"非法频带范围: {self.band_hz}")
        nyq = 0.5 * self.fps
        if self.band_hz[1] >= nyq:
            raise ValueError(
                f"带通上限 {self.band_hz[1]} Hz 必须严格低于奈奎斯特频率 {nyq:.2f} Hz (fps={self.fps})"
            )

        self.alpha = float(32.0 if mode == "pulse" else 20.0) if alpha is None else float(alpha)
        self.fine_attenuation = float(fine_attenuation)
        # pulse 模式下最粗残差层承载主色度脉搏变化，motion 模式下抑制大块直流色偏
        self.coarse_gain = float(1.0 if mode == "pulse" else 0.15) if coarse_gain is None else float(coarse_gain)

        self._a_low = _iir_alpha(self.band_hz[0], self.fps)
        self._a_high = _iir_alpha(self.band_hz[1], self.fps)
        self._lp_low: Optional[List[np.ndarray]] = None
        self._lp_high: Optional[List[np.ndarray]] = None
        self._frame_shape: Optional[Tuple[int, int, int]] = None
        self.frames_processed: int = 0

    def reset(self) -> None:
        self._lp_low = None
        self._lp_high = None
        self._frame_shape = None
        self.frames_processed = 0

    def _build_laplacian_pyramid(self, img_f32: np.ndarray) -> List[np.ndarray]:
        gauss: List[np.ndarray] = [img_f32]
        cur = img_f32
        for _ in range(self.levels - 1):
            if cur.shape[0] < 4 or cur.shape[1] < 4:
                break
            cur = cv2.pyrDown(cur)
            gauss.append(cur)

        lap: List[np.ndarray] = []
        for idx in range(len(gauss) - 1):
            h, w = gauss[idx].shape[:2]
            up = cv2.pyrUp(gauss[idx + 1], dstsize=(w, h))
            lap.append(gauss[idx] - up)
        lap.append(gauss[-1])
        return lap

    @staticmethod
    def _reconstruct_from_laplacian(lap: Sequence[np.ndarray]) -> np.ndarray:
        cur = lap[-1]
        for idx in range(len(lap) - 2, -1, -1):
            h, w = lap[idx].shape[:2]
            cur = cv2.pyrUp(cur, dstsize=(w, h)) + lap[idx]
        return cur

    def process_frame(self, frame_bgr: np.ndarray) -> np.ndarray:
        """处理单帧 BGR `uint8` 图像并返回放大后的 BGR `uint8` 帧（首帧零闪）。"""
        if frame_bgr is None or frame_bgr.ndim != 3 or frame_bgr.shape[2] != 3:
            raise ValueError("EVM 输入必须为 HxWx3 彩色图像")
        if frame_bgr.shape[0] < 16 or frame_bgr.shape[1] < 16:
            raise ValueError(f"图像尺寸过小，至少 16x16，实际 {frame_bgr.shape[:2]}")

        img_f32 = frame_bgr.astype(np.float32)
        lap = self._build_laplacian_pyramid(img_f32)

        # 首帧或尺寸变更时以当前拉普拉斯状态零闪初始化
        if self._lp_low is None or self._frame_shape != frame_bgr.shape or len(self._lp_low) != len(lap):
            self._lp_low = [layer.copy() for layer in lap]
            self._lp_high = [layer.copy() for layer in lap]
            self._frame_shape = frame_bgr.shape
            self.frames_processed += 1
            return frame_bgr.copy()

        assert self._lp_high is not None
        out_lap: List[np.ndarray] = []
        n_layers = len(lap)
        a_lo = self._a_low
        a_hi = self._a_high

        for i, layer in enumerate(lap):
            # 双一阶 IIR 带通：bp = lp_high - lp_low
            lp_lo = self._lp_low[i]
            lp_hi = self._lp_high[i]
            lp_lo += a_lo * (layer - lp_lo)
            lp_hi += a_hi * (layer - lp_hi)
            bp = lp_hi - lp_lo

            if i == 0:
                gain = self.alpha * self.fine_attenuation
            elif i == n_layers - 1:
                gain = self.alpha * self.coarse_gain
            else:
                gain = self.alpha

            out_lap.append(layer + bp * gain)

        reconstructed = self._reconstruct_from_laplacian(out_lap)
        self.frames_processed += 1
        return np.clip(np.rint(reconstructed), 0, 255).astype(np.uint8)


@dataclass(frozen=True)
class ChannelEstimate:
    method: str
    bpm: float
    freq_hz: float
    snr_db: float
    confidence: float
    filtered_signal: np.ndarray
    freqs_hz: np.ndarray
    power_spectrum: np.ndarray


@dataclass(frozen=True)
class RppgEstimate:
    best_method: str
    bpm: float
    freq_hz: float
    snr_db: float
    confidence: float
    channels: Dict[str, ChannelEstimate] = field(default_factory=dict)


class RppgEstimator:
    """POS / CHROM / Normalized-Green 三路并发 rPPG 脉搏估计器。"""

    def __init__(
        self,
        *,
        fps: float = 30.0,
        band_hz: Tuple[float, float] = PULSE_BAND_HZ,
        n_fft: int = 2048,
        max_samples: int = 600,
    ) -> None:
        if fps <= 0:
            raise ValueError(f"fps 必须为正数，实际 {fps}")
        self.fps = float(fps)
        self.band_hz = (float(band_hz[0]), float(band_hz[1]))
        self.n_fft = int(n_fft)
        self.max_samples = max(60, int(max_samples))
        self._rgb_samples: List[Tuple[float, float, float]] = []

    def reset(self) -> None:
        self._rgb_samples.clear()

    def push_rgb_mean(self, r: float, g: float, b: float) -> None:
        self._rgb_samples.append((float(r), float(g), float(b)))
        if len(self._rgb_samples) > self.max_samples:
            self._rgb_samples = self._rgb_samples[-self.max_samples :]

    def push_frame_roi(self, frame_bgr: np.ndarray, roi: Optional[Tuple[int, int, int, int]] = None) -> Tuple[float, float, float]:
        """从 BGR 帧提取 ROI 的 RGB 均值并入窗。"""
        if frame_bgr is None or frame_bgr.ndim != 3 or frame_bgr.shape[2] != 3:
            raise ValueError("输入帧必须为 HxWx3 BGR 图像")
        h, w = frame_bgr.shape[:2]
        if roi is None:
            patch = frame_bgr[h // 4 : (3 * h) // 4, w // 4 : (3 * w) // 4]
        else:
            x, y, rw, rh = roi
            x1, y1 = max(0, int(x)), max(0, int(y))
            x2, y2 = min(w, int(x + rw)), min(h, int(y + rh))
            if x2 <= x1 or y2 <= y1:
                raise ValueError(f"无效 ROI: {roi}")
            patch = frame_bgr[y1:y2, x1:x2]
        mean_bgr = np.mean(patch, axis=(0, 1))
        rgb = (float(mean_bgr[2]), float(mean_bgr[1]), float(mean_bgr[0]))
        self.push_rgb_mean(*rgb)
        return rgb

    def _compute_pos(self, rgb: np.ndarray) -> np.ndarray:
        """Wang et al. (IEEE TBME 2017) Plane-Orthogonal-to-Skin 分段重叠相加（含边缘计数归一化）。"""
        n = rgb.shape[0]
        win_len = max(12, min(n, int(round(1.6 * self.fps))))
        h_out = np.zeros(n, dtype=np.float64)
        counts = np.zeros(n, dtype=np.float64)
        for t in range(0, n - win_len + 1):
            seg = rgb[t : t + win_len]
            means = np.mean(seg, axis=0)
            means = np.where(np.abs(means) < 1e-6, 1.0, means)
            cn = seg / means - 1.0
            s1 = cn[:, 1] - cn[:, 2]
            s2 = cn[:, 1] + cn[:, 2] - 2.0 * cn[:, 0]
            std_s2 = float(np.std(s2))
            alpha = float(np.std(s1)) / (std_s2 + 1e-8)
            h_seg = s1 + alpha * s2
            h_out[t : t + win_len] += h_seg - float(np.mean(h_seg))
            counts[t : t + win_len] += 1.0
        return h_out / np.maximum(1.0, counts)

    def _compute_chrom(self, rgb: np.ndarray) -> np.ndarray:
        """de Haan & Jeanne (IEEE TBME 2013) Chrominance-based rPPG。"""
        means = np.mean(rgb, axis=0)
        means = np.where(np.abs(means) < 1e-6, 1.0, means)
        cn = rgb / means - 1.0
        x_sig = 3.0 * cn[:, 0] - 2.0 * cn[:, 1]
        y_sig = 1.5 * cn[:, 0] + cn[:, 1] - 1.5 * cn[:, 2]
        xf = _fft_bandpass(x_sig, self.fps, *self.band_hz)
        yf = _fft_bandpass(y_sig, self.fps, *self.band_hz)
        alpha = float(np.std(xf)) / (float(np.std(yf)) + 1e-8)
        return xf - alpha * yf

    def _compute_green(self, rgb: np.ndarray) -> np.ndarray:
        """归一化绿通道 rPPG（保留共模亮度特征供与 POS/CHROM 对比）。"""
        g = rgb[:, 1]
        gm = float(np.mean(g))
        gn = g / (gm if abs(gm) > 1e-6 else 1.0) - 1.0
        return gn

    def estimate(self, rgb_series: Optional[Sequence[Sequence[float]]] = None) -> RppgEstimate:
        """执行三路并发估计并按频谱 SNR 择优。"""
        arr = np.asarray(self._rgb_samples if rgb_series is None else rgb_series, dtype=np.float64)
        if arr.ndim != 2 or arr.shape[1] != 3 or arr.shape[0] < max(30, int(self.fps * 2.0)):
            raise ValueError(f"rPPG 至少需要 2 秒以上 Nx3 RGB 序列，当前形状 {arr.shape}")
        if not np.all(np.isfinite(arr)):
            raise ValueError("rPPG 输入 RGB 序列包含 NaN 或 Inf")

        raw_map = {
            "POS": self._compute_pos(arr),
            "CHROM": self._compute_chrom(arr),
            "GREEN": self._compute_green(arr),
        }

        channels: Dict[str, ChannelEstimate] = {}
        for name, raw in raw_map.items():
            filt = _fft_bandpass(raw, self.fps, *self.band_hz)
            peak_hz, snr_db, conf, freqs, power = _analyze_spectrum(
                filt,
                self.fps,
                self.band_hz,
                n_fft=self.n_fft,
            )
            channels[name] = ChannelEstimate(
                method=name,
                bpm=peak_hz * 60.0,
                freq_hz=peak_hz,
                snr_db=snr_db,
                confidence=conf,
                filtered_signal=filt,
                freqs_hz=freqs,
                power_spectrum=power,
            )

        # 按 SNR（dB）择优，平局时偏 POS -> CHROM -> GREEN
        priority = {"POS": 2, "CHROM": 1, "GREEN": 0}
        best = max(channels.values(), key=lambda c: (c.snr_db, c.confidence, priority[c.method]))
        return RppgEstimate(
            best_method=best.method,
            bpm=best.bpm,
            freq_hz=best.freq_hz,
            snr_db=best.snr_db,
            confidence=best.confidence,
            channels=channels,
        )


@dataclass(frozen=True)
class VibrationEstimate:
    freq_hz: float
    snr_db: float
    confidence: float
    peak_amplitude_px: float
    axis: str
    displacement_px: np.ndarray
    freqs_hz: np.ndarray
    power_spectrum: np.ndarray


class VibrationFreqEstimator:
    """基于亚像素 2D 梯度光流的机械微振频率估计器。"""

    def __init__(
        self,
        *,
        fps: float = 30.0,
        band_hz: Tuple[float, float] = (1.0, 12.0),
        n_fft: int = 2048,
    ) -> None:
        if fps <= 0:
            raise ValueError(f"fps 必须为正数，实际 {fps}")
        self.fps = float(fps)
        self.band_hz = (float(band_hz[0]), float(band_hz[1]))
        self.n_fft = int(n_fft)

    def estimate_from_frames(
        self,
        frames: Sequence[np.ndarray],
        roi: Optional[Tuple[int, int, int, int]] = None,
    ) -> VibrationEstimate:
        """从连续图像帧提取亚像素 ROI 位移轨迹并估计主振动频率。"""
        if len(frames) < max(30, int(self.fps * 2.0)):
            raise ValueError(f"微振测频至少需要 2 秒以上帧序列，当前仅 {len(frames)} 帧")

        def _to_gray_roi(frame: np.ndarray) -> np.ndarray:
            gray = cv2.cvtColor(frame, cv2.COLOR_BGR2GRAY) if frame.ndim == 3 else frame
            h, w = gray.shape[:2]
            if roi is not None:
                x, y, rw, rh = roi
                patch = gray[max(0, y) : min(h, y + rh), max(0, x) : min(w, x + rw)]
            else:
                margin_y = max(4, h // 8)
                margin_x = max(4, w // 8)
                patch = gray[margin_y : h - margin_y, margin_x : w - margin_x]
            return cv2.GaussianBlur(patch.astype(np.float64), (3, 3), 0.7)

        ref = _to_gray_roi(frames[0])
        # 参考帧中心差分梯度 + 亮度偏移增广模型：
        # cur - ref ≈ -Ix * dx - Iy * dy + dL，显式解耦全局光照闪烁 dL 与真实亚像素平移 (dx, dy)
        ix = cv2.Sobel(ref, cv2.CV_64F, 1, 0, ksize=3) / 8.0
        iy = cv2.Sobel(ref, cv2.CV_64F, 0, 1, ksize=3) / 8.0
        n_pix = float(ref.size)

        # 构造 3x3 增广正规方程矩阵 M * [dx, dy, dL]^T = rhs
        s_xx = float(np.sum(ix * ix))
        s_xy = float(np.sum(ix * iy))
        s_yy = float(np.sum(iy * iy))
        s_x = float(np.sum(ix))
        s_y = float(np.sum(iy))
        mat = np.array(
            [
                [s_xx, s_xy, -s_x],
                [s_xy, s_yy, -s_y],
                [-s_x, -s_y, n_pix],
            ],
            dtype=np.float64,
        )
        # 微弱岭正则防单方向退化奇异
        mat_reg = mat + np.diag([1e-6, 1e-6, 1e-9])
        mat_inv = np.linalg.inv(mat_reg)

        dx_series = np.zeros(len(frames), dtype=np.float64)
        dy_series = np.zeros(len(frames), dtype=np.float64)

        for idx, frame in enumerate(frames):
            cur = _to_gray_roi(frame)
            it = cur - ref
            rhs = np.array(
                [
                    -float(np.sum(ix * it)),
                    -float(np.sum(iy * it)),
                    float(np.sum(it)),
                ],
                dtype=np.float64,
            )
            sol = mat_inv @ rhs
            dx_series[idx] = float(sol[0])
            dy_series[idx] = float(sol[1])

        fx = _fft_bandpass(dx_series, self.fps, *self.band_hz)
        fy = _fft_bandpass(dy_series, self.fps, *self.band_hz)
        if float(np.var(fx)) >= float(np.var(fy)):
            chosen, axis = fx, "x"
        else:
            chosen, axis = fy, "y"

        peak_hz, snr_db, conf, freqs, power = _analyze_spectrum(
            chosen,
            self.fps,
            self.band_hz,
            n_fft=self.n_fft,
            peak_half_width_hz=0.20,
        )
        # 粗估正弦峰振幅 ≈ sqrt(2) * RMS
        peak_amp = float(math.sqrt(2.0) * np.std(chosen))
        return VibrationEstimate(
            freq_hz=peak_hz,
            snr_db=snr_db,
            confidence=conf,
            peak_amplitude_px=peak_amp,
            axis=axis,
            displacement_px=chosen,
            freqs_hz=freqs,
            power_spectrum=power,
        )


def _synthesize_pulse_sequence(
    *,
    fps: float = 30.0,
    duration_sec: float = 10.0,
    true_bpm: float = 72.0,
    green_mod_ratio: float = 0.008,
    drift_ratio: float = 0.045,
    noise_sigma: float = 1.2,
    size: Tuple[int, int] = (160, 120),
    seed: int = 202601,
) -> Tuple[List[np.ndarray], np.ndarray]:
    """合成带 0.8% 绿通道血流脉搏 + 低频光照漂移 + 传感器噪声的额头模拟视频帧。"""
    rng = np.random.default_rng(seed)
    n_frames = int(round(fps * duration_sec))
    w, h = size
    t = np.arange(n_frames, dtype=np.float64) / fps
    f_hr = true_bpm / 60.0

    # 构造带轻微明暗梯度的自然肤色背景模板（BGR）
    yy, xx = np.mgrid[0:h, 0:w].astype(np.float64)
    vignette = 1.0 - 0.14 * (((xx - w * 0.5) / (w * 0.6)) ** 2 + ((yy - h * 0.5) / (h * 0.6)) ** 2)
    # 额头皮肤中心区域掩码
    cx, cy = w * 0.5, h * 0.5
    ell = ((xx - cx) / (w * 0.34)) ** 2 + ((yy - cy) / (h * 0.36)) ** 2
    skin_mask = np.clip((1.0 - ell) * 4.0, 0.0, 1.0)

    base_bgr = np.zeros((h, w, 3), dtype=np.float64)
    # 非皮肤背景（深灰暗色环境）与皮肤区（RGB≈(196,148,128) -> BGR≈(128,148,196)）
    bg_bgr = np.array([34.0, 38.0, 44.0])
    skin_bgr = np.array([128.0, 148.0, 196.0])
    for c in range(3):
        base_bgr[:, :, c] = (bg_bgr[c] * (1.0 - skin_mask) + skin_bgr[c] * skin_mask) * vignette

    # 生理脉冲波形（基波 + 微弱重搏波二倍频，符合真实 PPG 形态）
    ppg_wave = np.sin(2.0 * math.pi * f_hr * t) + 0.18 * np.sin(4.0 * math.pi * f_hr * t - 0.6)
    ppg_wave = ppg_wave / (np.max(np.abs(ppg_wave)) + 1e-9)

    # 低频光照/呼吸共模漂移（0.18 Hz + 0.31 Hz），三通道等比例变化
    illum_drift = 1.0 + drift_ratio * (0.72 * np.sin(2.0 * math.pi * 0.18 * t + 0.4) + 0.28 * np.cos(2.0 * math.pi * 0.31 * t))

    frames: List[np.ndarray] = []
    # 生理吸光调制系数：绿通道 0.8%，蓝通道 0.35%，红通道 0.22%
    mod_bgr = np.array([green_mod_ratio * 0.44, green_mod_ratio, green_mod_ratio * 0.28])
    for i in range(n_frames):
        frame = base_bgr * illum_drift[i]
        # 仅在皮肤区域叠加微弱脉搏调制
        for c in range(3):
            frame[:, :, c] += base_bgr[:, :, c] * skin_mask * (mod_bgr[c] * ppg_wave[i])
        frame += rng.normal(0.0, noise_sigma, size=frame.shape)
        frames.append(np.clip(np.rint(frame), 0, 255).astype(np.uint8))

    return frames, t


def _synthesize_vibration_sequence(
    *,
    fps: float = 30.0,
    duration_sec: float = 8.0,
    true_hz: float = 4.20,
    amplitude_px: float = 0.35,
    noise_sigma: float = 1.0,
    size: Tuple[int, int] = (128, 128),
    seed: int = 202602,
) -> Tuple[List[np.ndarray], np.ndarray]:
    """合成带 4.20 Hz 亚像素水平微振的机械散热片/齿轮纹理帧序列。"""
    rng = np.random.default_rng(seed)
    n_frames = int(round(fps * duration_sec))
    w, h = size
    t = np.arange(n_frames, dtype=np.float64) / fps

    # 生成清晰平滑的高对比度垂直条纹 + 螺钉边缘（避免混叠锯齿）
    yy, xx = np.mgrid[0:h, 0:w].astype(np.float64)
    base = 110.0 + 75.0 * np.sin(2.0 * math.pi * xx / 26.0) + 25.0 * np.cos(2.0 * math.pi * yy / 34.0)
    # 中心圆形金属轴承高光
    r = np.hypot(xx - w * 0.5, yy - h * 0.5)
    ring = np.exp(-((r - 28.0) ** 2) / 18.0) * 60.0
    base_img = np.clip(base + ring, 15.0, 240.0).astype(np.float32)

    frames: List[np.ndarray] = []
    for i in range(n_frames):
        dx = float(amplitude_px * math.sin(2.0 * math.pi * true_hz * t[i]))
        dy = float(0.08 * amplitude_px * math.cos(2.0 * math.pi * true_hz * t[i]))
        mat = np.array([[1.0, 0.0, dx], [0.0, 1.0, dy]], dtype=np.float32)
        shifted = cv2.warpAffine(base_img, mat, (w, h), flags=cv2.INTER_CUBIC, borderMode=cv2.BORDER_REFLECT101)
        noisy = shifted + rng.normal(0.0, noise_sigma, size=shifted.shape)
        frames.append(np.clip(np.rint(noisy), 0, 255).astype(np.uint8))

    return frames, t


def _render_pulse_dashboard(
    out_path: Path,
    *,
    t_pulse: np.ndarray,
    raw_green_ac: np.ndarray,
    evm_green_ac: np.ndarray,
    rppg: RppgEstimate,
    true_bpm: float,
    t_vib: np.ndarray,
    vib: VibrationEstimate,
    true_vib_hz: float,
    evm_gain: float,
    evm_fps: float,
    evm_diff_heat: np.ndarray,
) -> Path:
    """绘制 1280×760 深石墨工程仪表板并保存为 `pulse_spectrum.png`。"""
    w, h = 1280, 760
    canvas = np.full((h, w, 3), rgb_to_bgr(PALETTE_RGB["bg"]), dtype=np.uint8)

    # 顶栏标题
    draw_rounded_panel(canvas, 16, 14, w - 32, 62, radius=10, fill_rgb=PALETTE_RGB["panel"], border_rgb=PALETTE_RGB["border"])
    cv2.rectangle(canvas, (28, 28), (34, 62), rgb_to_bgr(PALETTE_RGB["coral"]), -1)
    cv2.putText(
        canvas,
        "PinePulse Spike  |  Laplacian EVM + POS/CHROM/Green rPPG + Sub-pixel Vibration",
        (46, 44),
        cv2.FONT_HERSHEY_SIMPLEX,
        0.64,
        rgb_to_bgr(PALETTE_RGB["text"]),
        2,
        cv2.LINE_AA,
    )
    cv2.putText(
        canvas,
        "4-Level Zero-Flash IIR EVM  |  2048-pt Hann FFT  |  30 FPS Synthetic Calibration Benchmark",
        (46, 65),
        cv2.FONT_HERSHEY_SIMPLEX,
        0.42,
        rgb_to_bgr(PALETTE_RGB["muted"]),
        1,
        cv2.LINE_AA,
    )

    # KPI 徽章栏
    bpm_err = abs(rppg.bpm - true_bpm)
    vib_err = abs(vib.freq_hz - true_vib_hz)
    bx = 20
    by = 86
    bx = draw_badge(
        canvas, bx, by,
        f"rPPG ({rppg.best_method}): {rppg.bpm:.2f} BPM (err {bpm_err:.2f})",
        accent_rgb=PALETTE_RGB["green"] if bpm_err <= 2.0 else PALETTE_RGB["coral"],
    ) + 10
    bx = draw_badge(
        canvas, bx, by,
        f"Conf: {rppg.confidence:.2f}  SNR: {rppg.snr_db:.1f} dB",
        accent_rgb=PALETTE_RGB["cyan"] if rppg.confidence >= 0.4 else PALETTE_RGB["coral"],
    ) + 10
    bx = draw_badge(
        canvas, bx, by,
        f"EVM Gain: {evm_gain:.1f}x ({evm_fps:.0f} FPS)",
        accent_rgb=PALETTE_RGB["amber"],
    ) + 10
    draw_badge(
        canvas, bx, by,
        f"Micro-Vib: {vib.freq_hz:.3f} Hz (err {vib_err:.3f} Hz)",
        accent_rgb=PALETTE_RGB["mint"] if vib_err <= 0.15 else PALETTE_RGB["coral"],
    )

    # 4 宫格主图区域
    top_y = 128
    row_h = 304
    col_w = 616
    left_x = 16
    right_x = 648
    bot_y = top_y + row_h + 12

    # 1) 左上：Raw vs EVM 放大绿通道时域波形对比（稳态后 1.5s..10s，上方预留充足图例空间）
    mask_ss = t_pulse >= 1.5
    ts = t_pulse[mask_ss]
    raw_ss = raw_green_ac[mask_ss]
    evm_ss = evm_green_ac[mask_ss]
    y_amp = max(4.0, float(np.max(np.abs(evm_ss))) * 1.42)
    pr1 = draw_chart_axes(
        canvas,
        (left_x, top_y, col_w, row_h),
        title="1. Raw 0.8% Green Modulation vs Laplacian EVM (alpha=32)",
        x_label="Time (s)",
        y_label="Delta-G (DN)",
        x_ticks=[f"{v:.1f}" for v in np.linspace(ts[0], ts[-1], 6)],
        y_ticks=[f"{v:+.1f}" for v in np.linspace(-y_amp, y_amp, 5)],
        accent_rgb=PALETTE_RGB["amber"],
    )
    plot_polyline(canvas, pr1, ts, raw_ss, x_lim=(ts[0], ts[-1]), y_lim=(-y_amp, y_amp), color_rgb=PALETTE_RGB["muted"], thickness=1)
    plot_polyline(canvas, pr1, ts, evm_ss, x_lim=(ts[0], ts[-1]), y_lim=(-y_amp, y_amp), color_rgb=PALETTE_RGB["amber"], thickness=2)
    draw_legend(canvas, pr1[0] + 10, pr1[1] + 16, [("Raw Green AC (0.8%)", PALETTE_RGB["muted"]), ("EVM Amplified AC", PALETTE_RGB["amber"])])

    # 2) 右上：POS / CHROM / Green 三路滤波波形（展示中间 5s 窗口，波形清晰可辨）
    win_mask = (t_pulse >= 2.0) & (t_pulse <= 7.5)
    tw = t_pulse[win_mask]
    pr2 = draw_chart_axes(
        canvas,
        (right_x, top_y, col_w, row_h),
        title="2. POS / CHROM / Green Filtered Pulse Waveforms",
        x_label="Time (s)  [Zoom 2.0s - 7.5s]",
        y_label="Z-Score",
        x_ticks=[f"{v:.1f}" for v in np.linspace(tw[0], tw[-1], 6)],
        y_ticks=["-3.0", "-1.5", "0.0", "+1.5", "+3.0"],
        accent_rgb=PALETTE_RGB["cyan"],
    )
    ch_colors = {"POS": PALETTE_RGB["cyan"], "CHROM": PALETTE_RGB["mint"], "GREEN": PALETTE_RGB["pink"]}
    for name in ("GREEN", "CHROM", "POS"):
        sig = rppg.channels[name].filtered_signal[win_mask]
        z = (sig - float(np.mean(sig))) / (float(np.std(sig)) + 1e-9)
        plot_polyline(canvas, pr2, tw, z, x_lim=(tw[0], tw[-1]), y_lim=(-3.2, 3.2), color_rgb=ch_colors[name], thickness=2 if name == rppg.best_method else 1)
    draw_legend(
        canvas,
        pr2[0] + 10,
        pr2[1] + 18,
        [
            (f"POS ({rppg.channels['POS'].bpm:.1f})", PALETTE_RGB["cyan"]),
            (f"CHROM ({rppg.channels['CHROM'].bpm:.1f})", PALETTE_RGB["mint"]),
            (f"GREEN ({rppg.channels['GREEN'].bpm:.1f})", PALETTE_RGB["pink"]),
        ],
    )

    # 3) 左下：2048 点 FFT 功率谱（0.4 - 3.6 Hz；y_lim 与 y_ticks 严格对齐至 1.2）
    best_ch = rppg.channels[rppg.best_method]
    f_mask = (best_ch.freqs_hz >= 0.4) & (best_ch.freqs_hz <= 3.6)
    f_arr = best_ch.freqs_hz[f_mask]
    p_norm = best_ch.power_spectrum[f_mask]
    p_norm = p_norm / (float(np.max(p_norm)) + 1e-12)
    pr3 = draw_chart_axes(
        canvas,
        (left_x, bot_y, col_w, row_h),
        title=f"3. rPPG 2048-pt FFT Spectrum ({rppg.best_method} Selected)",
        x_label="Frequency (Hz)  [Passband 0.75 - 3.0 Hz / 45 - 180 BPM]",
        y_label="Norm. Power",
        x_ticks=["0.4", "1.0", "1.7", "2.3", "3.0", "3.6"],
        y_ticks=["0.0", "0.3", "0.6", "0.9", "1.2"],
        accent_rgb=PALETTE_RGB["green"],
    )
    # 标出通带阴影边界与 72.0 BPM 真值线
    px3, py3, pw3, ph3 = pr3
    for bx_hz, col_rgb in ((0.75, PALETTE_RGB["grid"]), (3.0, PALETTE_RGB["grid"])):
        gx = int(round(px3 + (bx_hz - 0.4) / 3.2 * pw3))
        cv2.line(canvas, (gx, py3), (gx, py3 + ph3), rgb_to_bgr(col_rgb), 1, cv2.LINE_AA)
    true_gx = int(round(px3 + (true_bpm / 60.0 - 0.4) / 3.2 * pw3))
    cv2.line(canvas, (true_gx, py3), (true_gx, py3 + ph3), rgb_to_bgr(PALETTE_RGB["amber"]), 1, cv2.LINE_AA)
    plot_polyline(canvas, pr3, f_arr, p_norm, x_lim=(0.4, 3.6), y_lim=(0.0, 1.2), color_rgb=PALETTE_RGB["green"], thickness=2, fill_alpha=0.22)
    # 峰值标注
    est_gx = int(round(px3 + (rppg.freq_hz - 0.4) / 3.2 * pw3))
    est_gy = int(round(py3 + (1.0 - 1.0 / 1.2) * ph3))
    cv2.circle(canvas, (est_gx, est_gy), 5, rgb_to_bgr(PALETTE_RGB["coral"]), -1, cv2.LINE_AA)
    cv2.putText(
        canvas,
        f"Peak {rppg.freq_hz:.3f} Hz ({rppg.bpm:.2f} BPM) | True {true_bpm:.1f} BPM",
        (min(px3 + pw3 - 295, est_gx + 10), max(py3 + 18, est_gy - 4)),
        cv2.FONT_HERSHEY_SIMPLEX,
        0.41,
        rgb_to_bgr(PALETTE_RGB["text"]),
        1,
        cv2.LINE_AA,
    )

    # 4) 右下：4.20 Hz 亚像素微振 FFT 频谱 + EVM 热力缩略图（严格避让，0 遮挡）
    vf_mask = (vib.freqs_hz >= 0.5) & (vib.freqs_hz <= 10.0)
    vf_arr = vib.freqs_hz[vf_mask]
    vp_norm = vib.power_spectrum[vf_mask]
    vp_norm = vp_norm / (float(np.max(vp_norm)) + 1e-12)
    pr4 = draw_chart_axes(
        canvas,
        (right_x, bot_y, col_w, row_h),
        title="4. Sub-pixel Mechanical Vibration FFT (0.35 px @ 4.20 Hz)",
        x_label="Frequency (Hz)  [Optical Flow Sub-pixel Axis: X]",
        y_label="Norm. Power",
        x_ticks=["0.5", "2.4", "4.3", "6.2", "8.1", "10.0"],
        y_ticks=["0.0", "0.3", "0.6", "0.9", "1.2"],
        accent_rgb=PALETTE_RGB["mint"],
    )
    px4, py4, pw4, ph4 = pr4
    v_true_gx = int(round(px4 + (true_vib_hz - 0.5) / 9.5 * pw4))
    cv2.line(canvas, (v_true_gx, py4), (v_true_gx, py4 + ph4), rgb_to_bgr(PALETTE_RGB["amber"]), 1, cv2.LINE_AA)
    plot_polyline(canvas, pr4, vf_arr, vp_norm, x_lim=(0.5, 10.0), y_lim=(0.0, 1.2), color_rgb=PALETTE_RGB["mint"], thickness=2, fill_alpha=0.22)
    v_est_gx = int(round(px4 + (vib.freq_hz - 0.5) / 9.5 * pw4))
    v_est_gy = int(round(py4 + (1.0 - 1.0 / 1.2) * ph4))
    cv2.circle(canvas, (v_est_gx, v_est_gy), 5, rgb_to_bgr(PALETTE_RGB["coral"]), -1, cv2.LINE_AA)

    # 右下角内部嵌入 EVM 放大热力缩略图（先确定坐标，再智能放置峰值文字防止遮挡）
    inset_w, inset_h = 136, 102
    ix = px4 + pw4 - inset_w - 8
    iy = py4 + 8
    thumb = cv2.resize(evm_diff_heat, (inset_w, inset_h), interpolation=cv2.INTER_AREA)
    canvas[iy : iy + inset_h, ix : ix + inset_w] = thumb
    cv2.rectangle(canvas, (ix, iy), (ix + inset_w, iy + inset_h), rgb_to_bgr(PALETTE_RGB["border"]), 1)
    cv2.putText(
        canvas,
        "EVM Pulse Diff Map",
        (ix + 4, iy + inset_h - 6),
        cv2.FONT_HERSHEY_SIMPLEX,
        0.36,
        rgb_to_bgr(PALETTE_RGB["text"]),
        1,
        cv2.LINE_AA,
    )

    vib_lbl = f"Est {vib.freq_hz:.3f} Hz | Amp {vib.peak_amplitude_px:.2f} px"
    (vlw, _), _ = cv2.getTextSize(vib_lbl, cv2.FONT_HERSHEY_SIMPLEX, 0.40, 1)
    if v_est_gx + 10 + vlw <= ix - 8:
        lbl_x = v_est_gx + 10
        lbl_y = max(py4 + 18, v_est_gy - 4)
    elif v_est_gx - 10 - vlw >= px4 + 6:
        lbl_x = v_est_gx - 10 - vlw
        lbl_y = max(py4 + 18, v_est_gy - 4)
    else:
        lbl_x = px4 + 8
        lbl_y = py4 + 18
    cv2.putText(
        canvas,
        vib_lbl,
        (lbl_x, lbl_y),
        cv2.FONT_HERSHEY_SIMPLEX,
        0.40,
        rgb_to_bgr(PALETTE_RGB["text"]),
        1,
        cv2.LINE_AA,
    )

    return save_png_unicode(canvas, out_path)


def run_benchmark(
    output_png: Optional[str | Path] = None,
    *,
    fps: float = 30.0,
    true_bpm: float = 72.0,
    true_vib_hz: float = 4.20,
) -> Dict[str, Any]:
    """运行 PinePulse 全链路合成基准验证，返回结构化量化指标并可选保存 PNG。"""
    # 1) 合成 72.0 BPM (0.8% 绿通道调制 + 强光照漂移 + 噪声)
    pulse_frames, t_pulse = _synthesize_pulse_sequence(
        fps=fps,
        duration_sec=10.0,
        true_bpm=true_bpm,
        green_mod_ratio=0.008,
        drift_ratio=0.045,
        noise_sigma=1.2,
    )
    h, w = pulse_frames[0].shape[:2]
    skin_roi = (int(w * 0.30), int(h * 0.28), int(w * 0.40), int(h * 0.44))

    evm = LaplacianEvmProcessor(fps=fps, mode="pulse", levels=4, alpha=32.0)
    rppg_est = RppgEstimator(fps=fps, band_hz=PULSE_BAND_HZ, n_fft=2048)

    raw_g_series = np.zeros(len(pulse_frames), dtype=np.float64)
    evm_g_series = np.zeros(len(pulse_frames), dtype=np.float64)
    zero_flash_ok = False
    max_diff_frame: Optional[np.ndarray] = None
    max_diff_score = -1.0

    t0 = time.perf_counter()
    for idx, frame in enumerate(pulse_frames):
        rppg_est.push_frame_roi(frame, roi=skin_roi)
        amp_frame = evm.process_frame(frame)
        if idx == 0:
            zero_flash_ok = bool(np.array_equal(frame, amp_frame))

        x, y, rw, rh = skin_roi
        raw_g_series[idx] = float(np.mean(frame[y : y + rh, x : x + rw, 1]))
        evm_g_series[idx] = float(np.mean(amp_frame[y : y + rh, x : x + rw, 1]))

        if idx >= int(fps * 2.0):
            diff_abs = np.abs(amp_frame.astype(np.float32) - frame.astype(np.float32))
            score = float(np.mean(diff_abs[:, :, 1]))
            if score > max_diff_score:
                max_diff_score = score
                # 构造伪彩差分热力图用于可视化
                norm_d = np.clip(diff_abs[:, :, 1] * 8.0, 0, 255).astype(np.uint8)
                max_diff_frame = cv2.applyColorMap(norm_d, cv2.COLORMAP_INFERNO)
    evm_elapsed_sec = max(1e-6, time.perf_counter() - t0)
    evm_fps = len(pulse_frames) / evm_elapsed_sec
    evm_ms_per_frame = (evm_elapsed_sec / len(pulse_frames)) * 1000.0

    # 带通提取放大前后绿通道 AC 振幅，计算真实 EVM 通带放大增益
    raw_g_bp = _fft_bandpass(raw_g_series, fps, *PULSE_BAND_HZ)
    evm_g_bp = _fft_bandpass(evm_g_series, fps, *PULSE_BAND_HZ)
    ss_slice = slice(int(fps * 2.0), None)
    evm_gain = float(np.std(evm_g_bp[ss_slice]) / (np.std(raw_g_bp[ss_slice]) + 1e-9))

    rppg_res = rppg_est.estimate()
    bpm_error = abs(rppg_res.bpm - true_bpm)

    # 2) 合成 4.20 Hz 0.35 px 亚像素微振
    vib_frames, t_vib = _synthesize_vibration_sequence(
        fps=fps,
        duration_sec=8.0,
        true_hz=true_vib_hz,
        amplitude_px=0.35,
        noise_sigma=1.0,
    )
    vib_est = VibrationFreqEstimator(fps=fps, band_hz=(1.0, 12.0), n_fft=2048)
    t1 = time.perf_counter()
    vib_res = vib_est.estimate_from_frames(vib_frames)
    vib_ms = (time.perf_counter() - t1) * 1000.0
    vib_error_hz = abs(vib_res.freq_hz - true_vib_hz)

    artifact_path_str: Optional[str] = None
    if output_png is not None:
        if max_diff_frame is None:
            max_diff_frame = np.zeros_like(pulse_frames[0])
        saved = _render_pulse_dashboard(
            Path(output_png),
            t_pulse=t_pulse,
            raw_green_ac=raw_g_bp,
            evm_green_ac=evm_g_bp,
            rppg=rppg_res,
            true_bpm=true_bpm,
            t_vib=t_vib,
            vib=vib_res,
            true_vib_hz=true_vib_hz,
            evm_gain=evm_gain,
            evm_fps=evm_fps,
            evm_diff_heat=max_diff_frame,
        )
        artifact_path_str = str(saved)

    # Go/No-Go 严格门禁
    gate_bpm = bpm_error <= 2.0
    gate_conf = rppg_res.confidence >= 0.4
    gate_vib = vib_error_hz <= 0.15
    gate_evm = zero_flash_ok and evm_gain >= 5.0
    passed = bool(gate_bpm and gate_conf and gate_vib and gate_evm)

    return {
        "spike": "pinepulse",
        "passed": passed,
        "go_decision": "GO (Conditional on Board Manual AE/AWB Lock)" if passed else "NO-GO",
        "rppg": {
            "true_bpm": round(true_bpm, 2),
            "estimated_bpm": round(rppg_res.bpm, 3),
            "bpm_error": round(bpm_error, 3),
            "best_method": rppg_res.best_method,
            "confidence": round(rppg_res.confidence, 3),
            "snr_db": round(rppg_res.snr_db, 2),
            "channels": {
                k: {
                    "bpm": round(v.bpm, 3),
                    "snr_db": round(v.snr_db, 2),
                    "confidence": round(v.confidence, 3),
                }
                for k, v in rppg_res.channels.items()
            },
        },
        "evm": {
            "levels": 4,
            "zero_flash_first_frame": zero_flash_ok,
            "bandpass_gain_x": round(evm_gain, 2),
            "ms_per_frame_160x120": round(evm_ms_per_frame, 3),
            "fps_160x120": round(evm_fps, 1),
        },
        "vibration": {
            "true_hz": round(true_vib_hz, 3),
            "estimated_hz": round(vib_res.freq_hz, 4),
            "error_hz": round(vib_error_hz, 4),
            "confidence": round(vib_res.confidence, 3),
            "snr_db": round(vib_res.snr_db, 2),
            "estimated_amplitude_px": round(vib_res.peak_amplitude_px, 3),
            "axis": vib_res.axis,
            "total_estimate_ms": round(vib_ms, 2),
        },
        "gates": {
            "bpm_error_le_2_0": gate_bpm,
            "confidence_ge_0_4": gate_conf,
            "vib_error_le_0_15hz": gate_vib,
            "evm_zero_flash_and_gain_ge_5x": gate_evm,
        },
        "artifact_png": artifact_path_str,
    }


if __name__ == "__main__":
    import json

    out = Path(__file__).resolve().parent.parent / "artifacts" / "spikes" / "pulse_spectrum.png"
    print(json.dumps(run_benchmark(output_png=out), ensure_ascii=False, indent=2))
