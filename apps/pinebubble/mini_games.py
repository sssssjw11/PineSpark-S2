"""PineBubble 五款完整可玩小游戏引擎（纯 Python，零外部依赖，支持触控/侧键/IMU 体感）。

1. FlappyGame    — 像素飞鸟（点屏/侧键拍翅过管道）
2. SnakeGame     — 霓虹贪吃蛇（滑屏或机身倾斜控方向）
3. BreakoutGame  — 体感打砖块（拖屏或机身左右倾斜接球）
4. DodgeGame     — 陨石极速闪避（机身倾斜或左右点按操控飞船）
5. Game2048      — 4×4 迷你 2048（四向滑动合并）
"""

from __future__ import annotations

import random
from dataclasses import dataclass, field
from typing import List, Optional, Tuple


# ---------------------------------------------------------------------------
# 1. 像素飞鸟 Flappy Bird
# ---------------------------------------------------------------------------


@dataclass
class PipePair:
    x: float
    gap_y: float
    gap_h: float = 96.0
    scored: bool = False


class FlappyGame:
    def __init__(self, width: int = 580, height: int = 330, *, seed: Optional[int] = None) -> None:
        self.w = int(width)
        self.h = int(height)
        self._rng = random.Random(seed)
        self.best_score: int = 0
        self.reset()

    def reset(self) -> None:
        self.bird_x = self.w * 0.26
        self.bird_y = self.h * 0.45
        self.bird_vy = 0.0
        self.pipes: List[PipePair] = [
            PipePair(x=self.w + 40.0, gap_y=self.h * 0.48),
            PipePair(x=self.w + 260.0, gap_y=self.h * 0.36),
            PipePair(x=self.w + 480.0, gap_y=self.h * 0.56),
        ]
        self.score = 0
        self.game_over = False

    def flap(self) -> None:
        if self.game_over:
            self.reset()
        self.bird_vy = -245.0

    def step(self, dt: float) -> None:
        if self.game_over:
            return
        dt = max(0.0, min(0.08, float(dt)))
        self.bird_vy = min(380.0, self.bird_vy + 680.0 * dt)
        self.bird_y += self.bird_vy * dt

        speed = 135.0 + min(75.0, self.score * 3.0)
        pipe_w = 46.0
        for p in self.pipes:
            p.x -= speed * dt
            if not p.scored and p.x + pipe_w < self.bird_x:
                p.scored = True
                self.score += 1
                self.best_score = max(self.best_score, self.score)
            # 碰撞检测
            if (self.bird_x + 11 > p.x) and (self.bird_x - 11 < p.x + pipe_w):
                if (self.bird_y - 11 < p.gap_y - p.gap_h * 0.5) or (self.bird_y + 11 > p.gap_y + p.gap_h * 0.5):
                    self.game_over = True

        # 回收越界管道
        if self.pipes and self.pipes[0].x + pipe_w < -10:
            self.pipes.pop(0)
            last_x = self.pipes[-1].x if self.pipes else self.w
            ny = self._rng.uniform(86.0, self.h - 86.0)
            self.pipes.append(PipePair(x=last_x + 220.0, gap_y=ny))

        if self.bird_y < 12 or self.bird_y > self.h - 12:
            self.game_over = True


# ---------------------------------------------------------------------------
# 2. 体感贪吃蛇 Snake
# ---------------------------------------------------------------------------


class SnakeGame:
    def __init__(self, cols: int = 24, rows: int = 14, *, seed: Optional[int] = None) -> None:
        self.cols = int(cols)
        self.rows = int(rows)
        self._rng = random.Random(seed)
        self.best_score: int = 0
        self.reset()

    def reset(self) -> None:
        cx, cy = self.cols // 2, self.rows // 2
        self.body: List[Tuple[int, int]] = [(cx, cy), (cx - 1, cy), (cx - 2, cy)]
        self.direction: Tuple[int, int] = (1, 0)
        self._pending_dir: Tuple[int, int] = (1, 0)
        self.score: int = 0
        self.game_over: bool = False
        self._accum: float = 0.0
        self.food: Tuple[int, int] = self._spawn_food()

    def _spawn_food(self) -> Tuple[int, int]:
        occupied = set(self.body)
        free = [(x, y) for x in range(self.cols) for y in range(self.rows) if (x, y) not in occupied]
        if not free:
            return (0, 0)
        return self._rng.choice(free)

    def set_direction(self, dx: int, dy: int) -> None:
        if dx == 0 and dy == 0:
            return
        # 禁止 180 度直接掉头
        if (dx, dy) == (-self.direction[0], -self.direction[1]):
            return
        self._pending_dir = (dx, dy)

    def apply_tilt(self, tilt_x: float, tilt_y: float, threshold: float = 0.32) -> None:
        if abs(tilt_x) < threshold and abs(tilt_y) < threshold:
            return
        if abs(tilt_x) >= abs(tilt_y):
            self.set_direction(1 if tilt_x > 0 else -1, 0)
        else:
            self.set_direction(0, 1 if tilt_y > 0 else -1)

    def step(self, dt: float) -> None:
        if self.game_over:
            return
        self._accum += max(0.0, min(0.2, float(dt)))
        interval = max(0.085, 0.17 - self.score * 0.004)
        while self._accum >= interval:
            self._accum -= interval
            self.direction = self._pending_dir
            hx, hy = self.body[0]
            nx = (hx + self.direction[0]) % self.cols
            ny = (hy + self.direction[1]) % self.rows
            if (nx, ny) in self.body[:-1]:
                self.game_over = True
                return
            self.body.insert(0, (nx, ny))
            if (nx, ny) == self.food:
                self.score += 1
                self.best_score = max(self.best_score, self.score)
                self.food = self._spawn_food()
            else:
                self.body.pop()


# ---------------------------------------------------------------------------
# 3. 体感打砖块 Breakout
# ---------------------------------------------------------------------------


@dataclass
class Brick:
    x: float
    y: float
    w: float
    h: float
    row: int
    alive: bool = True


class BreakoutGame:
    def __init__(self, width: int = 580, height: int = 330) -> None:
        self.w = int(width)
        self.h = int(height)
        self.best_score: int = 0
        self.reset()

    def reset(self) -> None:
        self.paddle_w = 104.0
        self.paddle_x = (self.w - self.paddle_w) * 0.5
        self.paddle_y = self.h - 26.0
        self.ball_x = self.w * 0.5
        self.ball_y = self.h * 0.62
        self.ball_vx = 185.0
        self.ball_vy = -195.0
        self.score = 0
        self.game_over = False
        self.won = False
        self.bricks: List[Brick] = []
        cols = 8
        gap = 6.0
        bw = (self.w - 28.0 - gap * (cols - 1)) / cols
        bh = 20.0
        for r in range(4):
            for c in range(cols):
                self.bricks.append(Brick(x=14.0 + c * (bw + gap), y=24.0 + r * (bh + gap), w=bw, h=bh, row=r))

    def move_paddle_to(self, center_x: float) -> None:
        self.paddle_x = max(6.0, min(self.w - self.paddle_w - 6.0, float(center_x) - self.paddle_w * 0.5))

    def step(self, dt: float, *, tilt_x: float = 0.0) -> None:
        if self.game_over or self.won:
            return
        dt = max(0.0, min(0.06, float(dt)))
        if abs(tilt_x) > 0.08:
            self.paddle_x = max(6.0, min(self.w - self.paddle_w - 6.0, self.paddle_x + tilt_x * 420.0 * dt))

        self.ball_x += self.ball_vx * dt
        self.ball_y += self.ball_vy * dt

        if self.ball_x <= 8.0:
            self.ball_x = 8.0
            self.ball_vx = abs(self.ball_vx)
        elif self.ball_x >= self.w - 8.0:
            self.ball_x = self.w - 8.0
            self.ball_vx = -abs(self.ball_vx)
        if self.ball_y <= 8.0:
            self.ball_y = 8.0
            self.ball_vy = abs(self.ball_vy)

        # 挡板反弹
        if (
            self.ball_vy > 0
            and self.paddle_y - 8.0 <= self.ball_y <= self.paddle_y + 12.0
            and self.paddle_x - 6.0 <= self.ball_x <= self.paddle_x + self.paddle_w + 6.0
        ):
            rel = ((self.ball_x - (self.paddle_x + self.paddle_w * 0.5)) / (self.paddle_w * 0.5))
            self.ball_vx = max(-290.0, min(290.0, rel * 240.0))
            self.ball_vy = -abs(self.ball_vy)

        # 砖块碰撞
        alive_cnt = 0
        for b in self.bricks:
            if not b.alive:
                continue
            if b.x - 6 <= self.ball_x <= b.x + b.w + 6 and b.y - 6 <= self.ball_y <= b.y + b.h + 6:
                b.alive = False
                self.ball_vy = -self.ball_vy
                self.score += 10
                self.best_score = max(self.best_score, self.score)
                continue
            alive_cnt += 1

        if alive_cnt == 0:
            self.won = True
        if self.ball_y > self.h + 12.0:
            self.game_over = True


# ---------------------------------------------------------------------------
# 4. 陨石穿梭 Dodge
# ---------------------------------------------------------------------------


@dataclass
class Meteor:
    x: float
    y: float
    r: float
    vy: float


class DodgeGame:
    def __init__(self, width: int = 580, height: int = 330, *, seed: Optional[int] = None) -> None:
        self.w = int(width)
        self.h = int(height)
        self._rng = random.Random(seed)
        self.best_score: int = 0
        self.reset()

    def reset(self) -> None:
        self.ship_x = self.w * 0.5
        self.ship_y = self.h - 34.0
        self.meteors: List[Meteor] = []
        self.elapsed = 0.0
        self.score = 0
        self.game_over = False
        self._spawn_accum = 0.0

    def nudge(self, dx: float) -> None:
        self.ship_x = max(20.0, min(self.w - 20.0, self.ship_x + float(dx)))

    def step(self, dt: float, *, tilt_x: float = 0.0) -> None:
        if self.game_over:
            return
        dt = max(0.0, min(0.08, float(dt)))
        self.elapsed += dt
        self.score = int(self.elapsed * 10.0)
        self.best_score = max(self.best_score, self.score)

        if abs(tilt_x) > 0.06:
            self.nudge(tilt_x * 460.0 * dt)

        self._spawn_accum += dt
        spawn_interval = max(0.22, 0.56 - self.elapsed * 0.012)
        while self._spawn_accum >= spawn_interval:
            self._spawn_accum -= spawn_interval
            self.meteors.append(
                Meteor(
                    x=self._rng.uniform(22.0, self.w - 22.0),
                    y=-16.0,
                    r=self._rng.uniform(10.0, 20.0),
                    vy=self._rng.uniform(135.0, 225.0) + self.elapsed * 4.5,
                )
            )

        alive: List[Meteor] = []
        for m in self.meteors:
            m.y += m.vy * dt
            if m.y - m.r > self.h + 10.0:
                continue
            dist2 = (m.x - self.ship_x) ** 2 + (m.y - self.ship_y) ** 2
            if dist2 < (m.r + 12.0) ** 2:
                self.game_over = True
            alive.append(m)
        self.meteors = alive


# ---------------------------------------------------------------------------
# 5. 迷你 2048
# ---------------------------------------------------------------------------


class Game2048:
    def __init__(self, *, seed: Optional[int] = None) -> None:
        self._rng = random.Random(seed)
        self.best_score: int = 0
        self.reset()

    def reset(self) -> None:
        self.grid: List[List[int]] = [[0] * 4 for _ in range(4)]
        self.score: int = 0
        self.game_over: bool = False
        self._spawn()
        self._spawn()

    def _spawn(self) -> bool:
        empties = [(r, c) for r in range(4) for c in range(4) if self.grid[r][c] == 0]
        if not empties:
            return False
        r, c = self._rng.choice(empties)
        self.grid[r][c] = 4 if self._rng.random() < 0.12 else 2
        return True

    @staticmethod
    def _compress_line(line: List[int]) -> Tuple[List[int], int]:
        nz = [v for v in line if v != 0]
        out: List[int] = []
        gained = 0
        i = 0
        while i < len(nz):
            if i + 1 < len(nz) and nz[i] == nz[i + 1]:
                merged = nz[i] * 2
                out.append(merged)
                gained += merged
                i += 2
            else:
                out.append(nz[i])
                i += 1
        out.extend([0] * (4 - len(out)))
        return out, gained

    def move(self, direction: str) -> bool:
        """执行 `left` / `right` / `up` / `down` 滑动，若棋盘有变化返回 True。"""
        if self.game_over:
            return False
        moved = False
        gained_total = 0

        if direction in ("left", "right"):
            for r in range(4):
                row = list(self.grid[r])
                if direction == "right":
                    row.reverse()
                new_row, gained = self._compress_line(row)
                if direction == "right":
                    new_row.reverse()
                if new_row != self.grid[r]:
                    moved = True
                    self.grid[r] = new_row
                gained_total += gained
        elif direction in ("up", "down"):
            for c in range(4):
                col = [self.grid[r][c] for r in range(4)]
                if direction == "down":
                    col.reverse()
                new_col, gained = self._compress_line(col)
                if direction == "down":
                    new_col.reverse()
                for r in range(4):
                    if self.grid[r][c] != new_col[r]:
                        moved = True
                        self.grid[r][c] = new_col[r]
                gained_total += gained

        if moved:
            self.score += gained_total
            self.best_score = max(self.best_score, self.score)
            self._spawn()
            self.game_over = not self._can_move()
        return moved

    def _can_move(self) -> bool:
        for r in range(4):
            for c in range(4):
                v = self.grid[r][c]
                if v == 0:
                    return True
                if r + 1 < 4 and self.grid[r + 1][c] == v:
                    return True
                if c + 1 < 4 and self.grid[r][c + 1] == v:
                    return True
        return False
