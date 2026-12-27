"""松果 CAM 硬件安全封装与纯 Python 传感器算法。

严格遵守已核准固件红线：
1. IMU 必须 `from maix.ext_dev import imu`（不可 `from maix import imu`），
   且 `read_all(calib_gryo=True, radian=True)`（官方拼写 `calib_gryo`！）。
2. 加载 `melotts-zh.mud` 前必保存并关闭 `npu/ai_isp`，退出 `finally` 恢复。
3. 独占设备期间写 PID 至 `/maixapp/modelbest/run/busy`，`finally` 删除且不误删活锁。
4. 板端 `maix.key.Keys` 无 `KEY_FN` 枚举，侧面 `Func` 键直接比对原始键码 `431`。
5. `YOLO26Depth.get_distance(depth, x, y, image_width, image_height, fit)` 第 4/5 参数
   是源图宽高而非检测框宽高；校准公式 `d_real = exp(a * log(d) + b)`。
"""

from __future__ import annotations

import math
import os
import statistics
import time
from dataclasses import dataclass
from pathlib import Path
from typing import Any, Callable, Iterable, List, Optional, Sequence, Tuple

from .config import BUSY_LOCK_PATH

# 侧面 Func 键原始 Linux input 键码（板端 maix.key.Keys 未包含 KEY_FN）
KEY_FN_CODE = 431
KEY_ESC_CODE = 1
KEY_OK_CODE = 352
KEY_STATE_RELEASED = 0
KEY_STATE_PRESSED = 1
KEY_STATE_LONG_PRESSED = 2
STANDARD_GRAVITY_MS2 = 9.80665

try:
    import maix as _maix  # noqa: F401
    HAS_MAIX = True
except Exception:
    HAS_MAIX = False


def is_pid_alive(pid: int) -> bool:
    """检查给定 PID 在当前操作系统中是否仍存活。"""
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


class BusyLock:
    """防 OTA 并发锁：占用设备时写入本进程 PID，退出时仅清理自己的锁。"""

    def __init__(
        self,
        path: str | Path = BUSY_LOCK_PATH,
        *,
        pid: Optional[int] = None,
        pid_alive_fn: Callable[[int], bool] = is_pid_alive,
        allow_steal_stale: bool = True,
    ) -> None:
        self.path = Path(path)
        self.pid = os.getpid() if pid is None else int(pid)
        self._pid_alive_fn = pid_alive_fn
        self._allow_steal_stale = allow_steal_stale
        self._acquired = False

    def read_owner_pid(self) -> Optional[int]:
        try:
            raw = self.path.read_text(encoding="utf-8").strip()
            return int(raw) if raw else None
        except (OSError, ValueError):
            return None

    def acquire(self) -> bool:
        """原子获取设备忙锁；若被其他存活进程持有则抛出 RuntimeError。"""
        if self._acquired:
            return True
        self.path.parent.mkdir(parents=True, exist_ok=True)
        payload = f"{self.pid}\n".encode("utf-8")

        # 优先使用 O_CREAT | O_EXCL 原子创建，避免检查与替换之间的 TOCTOU 竞争
        try:
            fd = os.open(str(self.path), os.O_CREAT | os.O_EXCL | os.O_WRONLY, 0o644)
            try:
                os.write(fd, payload)
            finally:
                os.close(fd)
            self._acquired = True
            return True
        except FileExistsError:
            pass

        owner = self.read_owner_pid()
        if owner is not None and owner != self.pid and self._pid_alive_fn(owner):
            raise RuntimeError(f"设备忙锁正被存活进程 PID={owner} 持有: {self.path}")
        if owner is not None and owner != self.pid and not self._allow_steal_stale:
            raise RuntimeError(f"存在遗留忙锁 PID={owner}: {self.path}")

        tmp_path = self.path.with_suffix(f".tmp.{self.pid}")
        tmp_path.write_bytes(payload)
        os.replace(tmp_path, self.path)
        # 回读校验，防止两个进程同时抢占陈旧锁时互相覆盖
        if self.read_owner_pid() != self.pid:
            raise RuntimeError(f"设备忙锁抢占竞争失败: {self.path}")
        self._acquired = True
        return True

    def release(self) -> None:
        """释放锁；仅当文件仍属于本进程 PID 时删除，避免误删他进程锁。"""
        if not self._acquired:
            return
        try:
            owner = self.read_owner_pid()
            if owner is None or owner == self.pid:
                if self.path.exists():
                    self.path.unlink()
        finally:
            self._acquired = False

    def __enter__(self) -> "BusyLock":
        self.acquire()
        return self

    def __exit__(self, exc_type: Any, exc: Any, tb: Any) -> None:
        self.release()


class AiIspGuard:
    """AI-ISP 状态保护器：加载 MeloTTS 等无 VNPU 权重模型前关闭，退出必恢复。"""

    def __init__(
        self,
        *,
        getter: Optional[Callable[[str, str], str]] = None,
        setter: Optional[Callable[[str, str, str], Any]] = None,
        target_value: str = "0",
    ) -> None:
        self._getter = getter
        self._setter = setter
        self._target_value = str(target_value)
        self._saved_value: Optional[str] = None
        self._active = False

    def _resolve_backend(self) -> Tuple[Optional[Callable[[str, str], str]], Optional[Callable[[str, str, str], Any]]]:
        if self._getter is not None and self._setter is not None:
            return self._getter, self._setter
        if not HAS_MAIX:
            return None, None
        from maix import app  # type: ignore

        return app.get_sys_config_kv, app.set_sys_config_kv

    def enter(self) -> Optional[str]:
        if self._active:
            return self._saved_value
        getter, setter = self._resolve_backend()
        if getter is None or setter is None:
            self._active = True
            self._saved_value = None
            return None
        try:
            orig = getter("npu", "ai_isp")
            norm = "" if orig is None else str(orig).strip()
            self._saved_value = norm if norm else None
        except Exception:
            # 读取失败时未知原值，不盲目在退出时改写回 "1"
            self._saved_value = None
        if self._saved_value != self._target_value:
            setter("npu", "ai_isp", self._target_value)
        self._active = True
        return self._saved_value

    def exit(self) -> None:
        if not self._active:
            return
        try:
            if self._saved_value is not None:
                _, setter = self._resolve_backend()
                if setter is not None and self._saved_value != self._target_value:
                    setter("npu", "ai_isp", self._saved_value)
        finally:
            self._active = False
            self._saved_value = None

    def __enter__(self) -> "AiIspGuard":
        self.enter()
        return self

    def __exit__(self, exc_type: Any, exc: Any, tb: Any) -> None:
        self.exit()


@dataclass(frozen=True)
class ImuSample:
    """归一化 IMU 采样快照（acc 单位 g，gyro 单位 rad/s）。"""

    acc: Tuple[float, float, float]
    gyro: Tuple[float, float, float]
    mag: Tuple[float, float, float] = (0.0, 0.0, 0.0)
    temp_c: float = 0.0
    roll_deg: float = 0.0
    pitch_deg: float = 0.0
    yaw_deg: float = 0.0
    dt: float = 0.02
    timestamp: float = 0.0

    @property
    def acc_norm(self) -> float:
        ax, ay, az = self.acc
        return math.sqrt(ax * ax + ay * ay + az * az)

    @property
    def gyro_norm(self) -> float:
        gx, gy, gz = self.gyro
        return math.sqrt(gx * gx + gy * gy + gz * gz)


def _vec3_tuple(vec: Any) -> Tuple[float, float, float]:
    if isinstance(vec, (tuple, list)) and len(vec) >= 3:
        return (float(vec[0]), float(vec[1]), float(vec[2]))
    return (float(vec.x), float(vec.y), float(vec.z))


def _is_finite_vec(vec: Tuple[float, float, float]) -> bool:
    return all(math.isfinite(v) for v in vec)


class ImuTracker:
    """IMU + MahonyAHRS 姿态追踪器（严格使用 `maix.ext_dev.imu` 与 `calib_gryo=True`）。"""

    def __init__(
        self,
        *,
        kp: float = 2.0,
        ki: float = 0.01,
        driver: str = "default",
        sensor: Any = None,
        filter_obj: Any = None,
        clock: Callable[[], float] = time.monotonic,
        acc_scale: Optional[float] = None,
    ) -> None:
        self._kp = kp
        self._ki = ki
        self._driver = driver
        self._sensor = sensor
        self._filter = filter_obj
        self._clock = clock
        # 真机 LSM6DSOW 实测 read_all() 的 acc 单位为 m/s²（静置 ~9.65），归一化为 g 供抖动/快门震动检测器使用；
        # 外部注入测试 sensor 默认保持 1.0（除非显式指定 acc_scale）。
        self._acc_scale = acc_scale
        self._native_sensor = False
        self._last_ts: Optional[float] = None
        self._initialized = False

    def open(self) -> None:
        if self._sensor is None:
            # 必须从 maix.ext_dev 导入 imu，不可从 maix 顶层导入
            from maix.ext_dev import imu  # type: ignore

            self._sensor = imu.IMU(self._driver)
            self._sensor.load_calib_gyro()
            self._native_sensor = True
        if self._filter is None:
            from maix import ahrs  # type: ignore

            self._filter = ahrs.MahonyAHRS(kp=self._kp, ki=self._ki)
        if self._native_sensor:
            self._warmup_native_filter()
        self._last_ts = self._clock()
        self._initialized = True

    def _warmup_native_filter(self, steps: int = 30) -> None:
        """消除 MaixPy MahonyAHRS 竖放冷启动 ~4s 穿过 -90° 万向锁的翻跳。"""
        if not (hasattr(self._filter, "kp") and hasattr(self._filter, "ki") and hasattr(self._filter, "get_angle")):
            return
        orig_kp = getattr(self._filter, "kp")
        orig_ki = getattr(self._filter, "ki")
        try:
            data = self._sensor.read_all(calib_gryo=True, radian=True)
            acc_v = _vec3_tuple(data.acc)
            if not _is_finite_vec(acc_v) or sum(v * v for v in acc_v) < 1e-4:
                return
            try:
                from maix._maix.tensor import Vector3f  # type: ignore

                zero = Vector3f(0.0, 0.0, 0.0)
            except Exception:
                from types import SimpleNamespace

                zero = SimpleNamespace(x=0.0, y=0.0, z=0.0)
            self._filter.kp = 25.0
            self._filter.ki = 0.0
            for _ in range(max(1, int(steps))):
                self._filter.get_angle(data.acc, zero, zero, 0.02, radian=False)
        except Exception:
            pass
        finally:
            try:
                self._filter.kp = orig_kp
                self._filter.ki = orig_ki
            except Exception:
                pass

    def read(self, *, dt: Optional[float] = None) -> ImuSample:
        if not self._initialized:
            self.open()
        now = self._clock()
        if dt is None:
            raw_dt = 0.02 if self._last_ts is None else (now - self._last_ts)
        else:
            raw_dt = float(dt)
        self._last_ts = now
        # 钳位 dt，防止首次抖动或线程卡顿导致 Mahony 积分发散
        safe_dt = max(1e-4, min(0.5, raw_dt if math.isfinite(raw_dt) else 0.02))

        # 注意：MaixPy 4.12.6 官方拼写参数确为 calib_gryo（非 calib_gyro）
        data = self._sensor.read_all(calib_gryo=True, radian=True)
        raw_acc = _vec3_tuple(data.acc)
        scale = self._acc_scale if self._acc_scale is not None else (1.0 / STANDARD_GRAVITY_MS2 if self._native_sensor else 1.0)
        acc = (raw_acc[0] * scale, raw_acc[1] * scale, raw_acc[2] * scale)
        gyro = _vec3_tuple(data.gyro)
        raw_mag = getattr(data, "mag", None)
        mag = _vec3_tuple(raw_mag) if raw_mag is not None else (0.0, 0.0, 0.0)
        raw_temp = float(getattr(data, "temp", 0.0) or 0.0)
        temp_c = raw_temp if math.isfinite(raw_temp) else 0.0

        if not _is_finite_vec(acc) or not _is_finite_vec(gyro):
            return ImuSample(acc=(0.0, 0.0, 1.0), gyro=(0.0, 0.0, 0.0), mag=(0.0, 0.0, 0.0), temp_c=temp_c, dt=safe_dt, timestamp=now)

        # 防御 data.mag 为 None 时传入 C++ pybind11 get_angle 报错
        mag_arg = raw_mag
        if mag_arg is None:
            try:
                from maix._maix.tensor import Vector3f  # type: ignore

                mag_arg = Vector3f(0.0, 0.0, 0.0)
            except Exception:
                from types import SimpleNamespace

                mag_arg = SimpleNamespace(x=0.0, y=0.0, z=0.0)

        # 真机实测（MaixPy 4.12.6）：尽管 MahonyAHRS.get_angle docstring 称 radian 控制输入，
        # 实测内部输入 gyro 始终按 rad/s 处理，radian 参数实际控制输出单位：
        # radian=False -> 输出度（45deg 倾斜返回 45.0），radian=True -> 输出弧度（0.785）。
        angle = self._filter.get_angle(data.acc, data.gyro, mag_arg, safe_dt, radian=False)
        roll, pitch, yaw = _vec3_tuple(angle)
        return ImuSample(
            acc=acc,
            gyro=gyro,
            mag=mag,
            temp_c=temp_c,
            roll_deg=roll,
            pitch_deg=pitch,
            yaw_deg=yaw,
            dt=safe_dt,
            timestamp=now,
        )


class ShakeDetector:
    """甩机物理急停检测器（用于 PineDeck 撤销操作）。

    同时支持加速度偏差（| |acc| - 1g |）与角速度模长峰值判定，
    并内置连续脉冲确认与冷却去抖，避免轻碰桌面误撤销。
    """

    def __init__(
        self,
        *,
        acc_delta_threshold_g: float = 1.15,
        gyro_threshold_rad: float = 6.0,
        min_peaks: int = 2,
        peak_window_sec: float = 0.55,
        cooldown_sec: float = 1.2,
    ) -> None:
        self.acc_delta_threshold_g = acc_delta_threshold_g
        self.gyro_threshold_rad = gyro_threshold_rad
        self.min_peaks = max(1, int(min_peaks))
        self.peak_window_sec = peak_window_sec
        self.cooldown_sec = cooldown_sec
        self._peak_times: List[float] = []
        self._last_trigger_ts: float = -1e9

    def reset(self) -> None:
        self._peak_times.clear()
        self._last_trigger_ts = -1e9

    def update(self, acc: Tuple[float, float, float], gyro: Tuple[float, float, float], timestamp: float) -> bool:
        if not math.isfinite(timestamp) or not _is_finite_vec(acc) or not _is_finite_vec(gyro):
            return False
        if (timestamp - self._last_trigger_ts) < self.cooldown_sec:
            return False

        acc_mag = math.sqrt(acc[0] ** 2 + acc[1] ** 2 + acc[2] ** 2)
        gyro_mag = math.sqrt(gyro[0] ** 2 + gyro[1] ** 2 + gyro[2] ** 2)
        acc_delta = abs(acc_mag - 1.0)

        # 清理超出时间窗的旧峰值
        self._peak_times = [t for t in self._peak_times if (timestamp - t) <= self.peak_window_sec]

        is_peak = acc_delta >= self.acc_delta_threshold_g or gyro_mag >= self.gyro_threshold_rad
        if is_peak:
            # 同一脉冲内间隔过短（<60ms）不重复计数
            if not self._peak_times or (timestamp - self._peak_times[-1]) >= 0.06:
                self._peak_times.append(timestamp)
            if len(self._peak_times) >= self.min_peaks:
                self._peak_times.clear()
                self._last_trigger_ts = timestamp
                return True
        return False


class ShutterShockDetector:
    """机械快门瞬时震动峰值检测器（用于 PineLens 热靴触发）。

    通过指数滑动基线跟踪当前姿态的稳态加速度模长，只响应短促高频冲击，
    与缓慢平移/手持晃动区分开。
    """

    def __init__(
        self,
        *,
        spike_threshold_g: float = 0.28,
        gyro_veto_rad: float = 3.5,
        baseline_alpha: float = 0.12,
        cooldown_sec: float = 0.35,
    ) -> None:
        self.spike_threshold_g = spike_threshold_g
        self.gyro_veto_rad = gyro_veto_rad
        self.baseline_alpha = max(0.01, min(0.5, baseline_alpha))
        self.cooldown_sec = cooldown_sec
        self._baseline: Optional[float] = None
        self._last_trigger_ts: float = -1e9

    def reset(self) -> None:
        self._baseline = None
        self._last_trigger_ts = -1e9

    def update(self, acc: Tuple[float, float, float], gyro: Tuple[float, float, float], timestamp: float) -> bool:
        if not math.isfinite(timestamp) or not _is_finite_vec(acc) or not _is_finite_vec(gyro):
            return False
        acc_mag = math.sqrt(acc[0] ** 2 + acc[1] ** 2 + acc[2] ** 2)
        gyro_mag = math.sqrt(gyro[0] ** 2 + gyro[1] ** 2 + gyro[2] ** 2)

        if self._baseline is None:
            self._baseline = acc_mag
            return False

        deviation = abs(acc_mag - self._baseline)
        # 剧烈转动（手持甩动）时抑制快门误触，但仍缓慢更新基线
        if gyro_mag >= self.gyro_veto_rad:
            self._baseline = (1.0 - self.baseline_alpha * 0.5) * self._baseline + (self.baseline_alpha * 0.5) * acc_mag
            return False

        # 未触发脉冲前用稳态样本更新基线，避免大脉冲拉偏基线
        if deviation < self.spike_threshold_g:
            self._baseline = (1.0 - self.baseline_alpha) * self._baseline + self.baseline_alpha * acc_mag
            return False

        if (timestamp - self._last_trigger_ts) < self.cooldown_sec:
            return False

        self._last_trigger_ts = timestamp
        return True


class SideKeyWatcher:
    """侧面物理 Func 键监听封装（直接匹配原始整数键码 KEY_FN_CODE=431）。"""

    def __init__(self, *, key_obj: Any = None, target_codes: Iterable[int] = (KEY_FN_CODE,)) -> None:
        self._key = key_obj
        self.target_codes = frozenset(int(c) for c in target_codes)

    def open(self) -> None:
        if self._key is None and HAS_MAIX:
            from maix import key  # type: ignore

            self._key = key.Key()

    def poll(self) -> Optional[Tuple[int, int]]:
        """非阻塞读取一次按键，返回 (code, state) 或 None。"""
        if self._key is None:
            return None
        code, state = self._key.read()
        code_i, state_i = int(code), int(state)
        if code_i == 0 and state_i == 0:
            return None
        return (code_i, state_i)

    def is_fn_press(self, event: Optional[Tuple[int, int]]) -> bool:
        if event is None:
            return False
        code, state = event
        return code in self.target_codes and state == KEY_STATE_PRESSED

    def close(self) -> None:
        if self._key is not None and hasattr(self._key, "close"):
            self._key.close()
        self._key = None


class FillLight:
    """B25 补光灯 PWM 控制（10kHz，duty 强制钳位 0..100）。"""

    def __init__(self, *, light_obj: Any = None) -> None:
        self._light = light_obj
        self._duty = 0.0

    def open(self) -> None:
        if self._light is None and HAS_MAIX:
            from maix import light  # type: ignore

            self._light = light.Light()

    @property
    def duty(self) -> float:
        return self._duty

    def set_duty(self, duty: float) -> float:
        clamped = max(0.0, min(100.0, float(duty) if math.isfinite(duty) else 0.0))
        self._duty = clamped
        if self._light is not None:
            self._light.set_duty(clamped)
            if clamped <= 0.0 and hasattr(self._light, "off"):
                self._light.off()
        return clamped

    def off(self) -> None:
        self._duty = 0.0
        if self._light is not None:
            self._light.set_duty(0.0)
            if hasattr(self._light, "off"):
                self._light.off()

    def pulse(self, duty: float = 80.0, duration_sec: float = 0.12) -> None:
        self.set_duty(duty)
        try:
            time.sleep(max(0.0, min(2.0, duration_sec)))
        finally:
            self.off()

    def __enter__(self) -> "FillLight":
        self.open()
        return self

    def __exit__(self, exc_type: Any, exc: Any, tb: Any) -> None:
        self.off()


def calibrate_depth_value(raw_depth: float, cal_a: float = 1.0, cal_b: float = 0.0) -> float:
    """按官方公式 `d_real = exp(a * log(d) + b)` 校准单个正深度值。"""
    if not math.isfinite(raw_depth) or raw_depth <= 0.0:
        return float("nan")
    try:
        return math.exp(cal_a * math.log(raw_depth) + cal_b)
    except (ValueError, OverflowError):
        return float("nan")


def sample_depth_median(
    depth_model: Any,
    depth_tensor: Any,
    cx: int,
    cy: int,
    image_width: int,
    image_height: int,
    *,
    radius_px: int = 8,
    grid: int = 3,
    fit: Any = None,
) -> float:
    """从同一 YOLO26Depth 张量对区域采样并取中位数，过滤 NaN / 非正值。

    注意：严格调用官方签名 `get_distance(depth, x, y, image_width, image_height, fit)`。
    """
    if image_width <= 0 or image_height <= 0:
        return float("nan")
    steps = max(1, int(grid))
    if steps == 1 or radius_px <= 0:
        offsets: Sequence[int] = (0,)
    else:
        offsets = [round(-radius_px + (2 * radius_px * i) / (steps - 1)) for i in range(steps)]

    values: List[float] = []
    for dy in offsets:
        y = max(0, min(image_height - 1, int(cy + dy)))
        for dx in offsets:
            x = max(0, min(image_width - 1, int(cx + dx)))
            if fit is None:
                d = float(depth_model.get_distance(depth_tensor, x, y, image_width, image_height))
            else:
                d = float(depth_model.get_distance(depth_tensor, x, y, image_width, image_height, fit))
            if math.isfinite(d) and d > 0.0:
                values.append(d)

    if not values:
        return float("nan")
    return float(statistics.median(values))
