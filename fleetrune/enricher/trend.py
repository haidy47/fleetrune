from __future__ import annotations

import math
from collections import deque
from dataclasses import dataclass


@dataclass
class Fit:
    level: float
    slope: float
    se: float
    r2: float
    n: int

    @property
    def t_stat(self) -> float:
        return abs(self.slope) / self.se if self.se > 0 else (math.inf if self.slope else 0.0)


@dataclass
class Forecast:
    ttt_s: float
    lo_s: float
    hi_s: float | None
    slope_per_min: float
    r2: float


class Trend:
    def __init__(self, window_s: float = 120.0, alpha: float = 0.25, max_n: int = 240) -> None:
        self.window_s = window_s
        self.alpha = alpha
        self.samples: deque[tuple[float, float]] = deque(maxlen=max_n)
        self.level: float | None = None

    def update(self, t_s: float, value: float) -> Fit | None:
        self.level = value if self.level is None else self.alpha * value + (1 - self.alpha) * self.level
        self.samples.append((t_s, value))
        while self.samples and t_s - self.samples[0][0] > self.window_s:
            self.samples.popleft()
        n = len(self.samples)
        if n < 3:
            return None
        mt = sum(t for t, _ in self.samples) / n
        mv = sum(v for _, v in self.samples) / n
        sxx = sum((t - mt) ** 2 for t, _ in self.samples)
        if sxx <= 0:
            return None
        sxy = sum((t - mt) * (v - mv) for t, v in self.samples)
        slope = sxy / sxx
        intercept = mv - slope * mt
        ssr = sum((v - (intercept + slope * t)) ** 2 for t, v in self.samples)
        sst = sum((v - mv) ** 2 for _, v in self.samples)
        se = math.sqrt(ssr / (n - 2) / sxx) if n > 2 else math.inf
        r2 = 1 - ssr / sst if sst > 0 else 0.0
        return Fit(self.level, slope, se, r2, n)

    def reset(self) -> None:
        self.samples.clear()
        self.level = None


def time_to_threshold(fit: Fit, threshold: float, rising: bool) -> Forecast | None:
    gap = (threshold - fit.level) if rising else (fit.level - threshold)
    rate = fit.slope if rising else -fit.slope
    if gap <= 0:
        return Forecast(0.0, 0.0, 0.0, fit.slope * 60, fit.r2)
    if rate <= 0:
        return None
    fast = rate + 2 * fit.se
    slow = rate - 2 * fit.se
    return Forecast(
        ttt_s=gap / rate,
        lo_s=gap / fast,
        hi_s=gap / slow if slow > 0 else None,
        slope_per_min=fit.slope * 60,
        r2=fit.r2,
    )
