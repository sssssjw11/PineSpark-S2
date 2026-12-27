"""PineSketch 模式 B：白纸即活体物理关卡（墨迹碰撞地图 + 固定步长重力 + IMU 倾斜重力）。

核心亮点：
- 纸上黑色墨迹实时二值化降采样为静态碰撞栅格（平台 / 斜坡 / 桥梁）；
- 稳定固定步长 2D 物理引擎（`fixed_dt=1/60`，单帧步数上限防死亡螺旋）；
- 小人自动朝终点星标奔跑、遇台阶或悬崖自动起跳；
- 现场添墨画踏板立刻刷新碰撞栅格并安全挤出，避免小人卡死在新笔迹内；
- 支持 读取 `ImuTracker` 倾斜机身实时改变重力方向！
"""

from __future__ import annotations

import math
from dataclasses import dataclass
from typing import List, Optional, Tuple

import numpy as np


def extract_collision_grid(
    ink_mask_or_gray: np.ndarray,
    *,
    grid_w: int = 96,
    grid_h: int = 72,
    ink_fill_threshold: float = 0.22,
    gray_dark_threshold: Optional[int] = None,
    input_is_ink_mask: bool = False,
) -> np.ndarray:
    """将矫正纸面墨迹二值化并向量化降采样为布尔碰撞栅格（True=实体墨迹平台）。"""
    arr = np.asarray(ink_mask_or_gray)
    if arr.ndim == 3:
        gray = (0.114 * arr[:, :, 0] + 0.587 * arr[:, :, 1] + 0.299 * arr[:, :, 2]).astype(np.uint8)
    else:
        gray = arr.astype(np.uint8)

    if input_is_ink_mask:
        ink = (gray > 127).astype(np.float32)
    else:
        if gray_dark_threshold is not None:
            thr = float(gray_dark_threshold)
        else:
            thr = max(45.0, min(185.0, float(np.median(gray)) * 0.68))
        ink = (gray < thr).astype(np.float32)

    h, w = ink.shape[:2]
    gw = max(8, int(grid_w))
    gh = max(8, int(grid_h))

    # 快路径：若宽高可被整数整除（如 640×480 降到 80×60），直接 reshape 毫秒级聚合
    y_edges = np.linspace(0, h, gh + 1, dtype=np.int32)
    x_edges = np.linspace(0, w, gw + 1, dtype=np.int32)
    y_starts = y_edges[:-1]
    y_ends = np.maximum(y_starts + 1, y_edges[1:])
    x_starts = x_edges[:-1]
    x_ends = np.maximum(x_starts + 1, x_edges[1:])

    # 向量化 `np.add.reduceat` 行列求和替代 72×96=6912 次 Python np.mean
    row_sums = np.add.reduceat(ink, y_starts, axis=0)
    cell_sums = np.add.reduceat(row_sums, x_starts, axis=1)
    # 修正末尾极小尺寸下 end==start+1 的极端边界
    if h >= gh and w >= gw:
        row_cnt = (y_ends - y_starts).astype(np.float32)[:, None]
        col_cnt = (x_ends - x_starts).astype(np.float32)[None, :]
        return (cell_sums / np.maximum(1.0, row_cnt * col_cnt)) >= float(ink_fill_threshold)

    grid = np.zeros((gh, gw), dtype=bool)
    for r in range(gh):
        y0, y1 = int(y_starts[r]), int(y_ends[r])
        for c in range(gw):
            x0, x1 = int(x_starts[c]), int(x_ends[c])
            block = ink[y0:y1, x0:x1]
            if block.size > 0 and float(np.mean(block)) >= ink_fill_threshold:
                grid[r, c] = True
    return grid


def compute_surface_segments(grid: np.ndarray) -> List[Tuple[int, int, int]]:
    """预计算碰撞栅格上表面水平合并线段 `(row, col_start, col_end_exclusive)`。

    仅在碰撞地图更新时计算一次，彻底消除渲染主循环里的 `72×96` 双重遍历。
    """
    arr = np.asarray(grid, dtype=bool)
    if arr.ndim != 2 or arr.shape[0] < 2 or arr.shape[1] < 1:
        return []
    gh, gw = arr.shape
    surf = arr[1:] & (~arr[:-1])
    segs: List[Tuple[int, int, int]] = []
    for r_off in range(gh - 1):
        row = surf[r_off]
        if not np.any(row):
            continue
        # 差分检测连续 True 游程起点/终点
        padded = np.empty(gw + 2, dtype=np.int8)
        padded[0] = 0
        padded[1 : gw + 1] = row.astype(np.int8)
        padded[gw + 1] = 0
        diffs = np.diff(padded)
        starts = np.flatnonzero(diffs == 1)
        ends = np.flatnonzero(diffs == -1)
        r = r_off + 1
        for cs, ce in zip(starts.tolist(), ends.tolist()):
            segs.append((r, cs, ce))
    return segs


@dataclass
class PhysicsConfig:
    """固定步长 2D 物理参数（坐标单位：栅格单元）。"""

    fixed_dt: float = 1.0 / 60.0
    max_steps_per_update: int = 6
    gravity_mag: float = 52.0
    run_speed: float = 14.0
    jump_speed: float = 25.0
    player_radius_x: float = 0.9
    player_radius_y: float = 1.6
    max_speed: float = 48.0
    auto_ai: bool = True


@dataclass
class PlayerState:
    x: float
    y: float
    vx: float = 0.0
    vy: float = 0.0
    grounded: bool = False
    facing: int = 1
    goals_reached: int = 0
    respawns: int = 0


class PhysicsWorld:
    """基于静态墨迹栅格与可倾斜重力的 2D 活体关卡物理世界。"""

    def __init__(
        self,
        grid: np.ndarray,
        *,
        config: Optional[PhysicsConfig] = None,
        spawn_xy: Optional[Tuple[float, float]] = None,
        goal_xy: Optional[Tuple[float, float]] = None,
    ) -> None:
        self.grid = np.asarray(grid, dtype=bool).copy()
        self.grid_h, self.grid_w = self.grid.shape[:2]
        self.config = config or PhysicsConfig()
        self.gx = 0.0
        self.gy = self.config.gravity_mag
        self._accum = 0.0

        self.spawn_xy = spawn_xy or (self.grid_w * 0.14, self.grid_h * 0.56)
        self.goal_xy = goal_xy or (self.grid_w * 0.84, self.grid_h * 0.52)
        self.player = PlayerState(x=self.spawn_xy[0], y=self.spawn_xy[1])
        self._resolve_overlap()

    def set_gravity_from_imu(self, roll_deg: float, pitch_deg: float = 0.0, *, max_tilt_deg: float = 65.0) -> Tuple[float, float]:
        """根据机身 `ImuTracker` 倾斜角旋转重力矢量（默认 roll=0 垂直向下）。"""
        safe_roll = float(roll_deg) if math.isfinite(roll_deg) else 0.0
        clamped = max(-max_tilt_deg, min(max_tilt_deg, safe_roll))
        rad = math.radians(clamped)
        g = self.config.gravity_mag
        self.gx = math.sin(rad) * g
        self.gy = math.cos(rad) * g
        # 轻度前倾略减竖向重力、增强浮空感（可选微调）
        _ = pitch_deg
        return (self.gx, self.gy)

    def update_grid(self, new_grid: np.ndarray) -> None:
        """添画新墨迹后热更新碰撞地图，若小人被新笔画压住则温和挤出。"""
        arr = np.asarray(new_grid, dtype=bool)
        if arr.shape != self.grid.shape:
            self.grid_h, self.grid_w = arr.shape[:2]
        self.grid = arr.copy()
        self._resolve_overlap()

    def _is_solid(self, ix: int, iy: int) -> bool:
        if ix < 0 or ix >= self.grid_w or iy < 0:
            return False
        if iy >= self.grid_h:
            return False
        return bool(self.grid[iy, ix])

    def _collides_at(self, x: float, y: float) -> bool:
        rx = self.config.player_radius_x
        ry = self.config.player_radius_y
        x0 = int(math.floor(x - rx))
        x1 = int(math.floor(x + rx))
        y0 = int(math.floor(y - ry))
        y1 = int(math.floor(y + ry))
        for iy in range(y0, y1 + 1):
            for ix in range(x0, x1 + 1):
                if self._is_solid(ix, iy):
                    return True
        return False

    def _resolve_overlap(self) -> None:
        """防止新添画墨迹直接把小人吞死在墙内：优先向上挤出逃生。"""
        if not self._collides_at(self.player.x, self.player.y):
            return
        for step in range(1, 14):
            if not self._collides_at(self.player.x, self.player.y - step * 0.6):
                self.player.y -= step * 0.6
                self.player.vy = min(self.player.vy, 0.0)
                return
        for dx in (-1.2, 1.2, -2.4, 2.4):
            if not self._collides_at(self.player.x + dx, self.player.y):
                self.player.x += dx
                return

    def _should_ai_jump(self) -> bool:
        if not (self.config.auto_ai and self.player.grounded):
            return False
        p = self.player
        ahead_x = p.x + p.facing * (self.config.player_radius_x + 1.8)
        # 1. 前方遇到矮墙/台阶
        wall_ahead = self._collides_at(ahead_x, p.y)
        # 2. 前方脚下悬空（遇到缺口/断桥）
        floor_ahead = self._is_solid(int(math.floor(ahead_x)), int(math.floor(p.y + self.config.player_radius_y + 1.2)))
        return wall_ahead or (not floor_ahead)

    def _step_fixed(self, dt: float) -> None:
        cfg = self.config
        p = self.player

        if cfg.auto_ai:
            dx_goal = self.goal_xy[0] - p.x
            if abs(dx_goal) > 1.5:
                p.facing = 1 if dx_goal > 0 else -1
            target_vx = p.facing * cfg.run_speed
            # 受倾斜重力与自身跑动共同驱动
            p.vx += (target_vx - p.vx) * min(1.0, 6.0 * dt) + self.gx * dt
            if self._should_ai_jump():
                p.vy = -cfg.jump_speed
                p.grounded = False
        else:
            p.vx += self.gx * dt

        p.vy += self.gy * dt
        p.vx = max(-cfg.max_speed, min(cfg.max_speed, p.vx))
        p.vy = max(-cfg.max_speed, min(cfg.max_speed, p.vy))

        # 水平位移与碰撞响应
        next_x = p.x + p.vx * dt
        if next_x < cfg.player_radius_x:
            next_x = cfg.player_radius_x
            p.vx = abs(p.vx) * 0.3
            p.facing = 1
        elif next_x > self.grid_w - 1 - cfg.player_radius_x:
            next_x = self.grid_w - 1 - cfg.player_radius_x
            p.vx = -abs(p.vx) * 0.3
            p.facing = -1

        if not self._collides_at(next_x, p.y):
            p.x = next_x
        elif not self._collides_at(next_x, p.y - 1.0):
            # 允许平滑爬上 1 格以内的小斜坡/手绘凸起
            p.x = next_x
            p.y -= 1.0
        else:
            p.vx = 0.0

        # 垂直位移与着地判定
        next_y = p.y + p.vy * dt
        p.grounded = False
        if not self._collides_at(p.x, next_y):
            p.y = next_y
        else:
            if p.vy >= 0.0:
                # 二分贴合平台表面，避免悬空或穿透抖动
                lo, hi = p.y, next_y
                for _ in range(5):
                    mid = 0.5 * (lo + hi)
                    if self._collides_at(p.x, mid):
                        hi = mid
                    else:
                        lo = mid
                p.y = lo
                p.grounded = True
            else:
                lo, hi = next_y, p.y
                for _ in range(5):
                    mid = 0.5 * (lo + hi)
                    if self._collides_at(p.x, mid):
                        lo = mid
                    else:
                        hi = mid
                p.y = hi
            p.vy = 0.0

        # 抵达终点星标
        if math.hypot(p.x - self.goal_xy[0], p.y - self.goal_xy[1]) <= 3.6:
            p.goals_reached += 1
            self.respawn(count_respawn=False)
            return

        # 掉落出纸张底边自动从起点重生
        if p.y > self.grid_h + 6.0:
            self.respawn(count_respawn=True)

    def respawn(self, *, count_respawn: bool = True) -> None:
        self.player.x, self.player.y = self.spawn_xy
        self.player.vx = 0.0
        self.player.vy = 0.0
        self.player.grounded = False
        self.player.facing = 1
        if count_respawn:
            self.player.respawns += 1
        self._resolve_overlap()

    def step(self, dt: float) -> int:
        """推进物理世界，返回本帧实际执行的固定步数（含死亡螺旋上限保护）。"""
        safe_dt = max(0.0, min(0.25, float(dt) if math.isfinite(dt) else 0.0))
        self._accum += safe_dt
        fdt = self.config.fixed_dt
        steps = 0
        while self._accum >= fdt and steps < self.config.max_steps_per_update:
            self._step_fixed(fdt)
            self._accum -= fdt
            steps += 1
        if steps >= self.config.max_steps_per_update:
            self._accum = 0.0
        return steps
