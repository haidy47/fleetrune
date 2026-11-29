from __future__ import annotations

import json
import math
import os
from dataclasses import dataclass, field
from datetime import datetime, timedelta, timezone
from functools import lru_cache
from pathlib import Path

DATA = Path(__file__).resolve().parent / "sim" / "data"
IST = timezone(timedelta(hours=5, minutes=30))
EARTH_R = 6_371_000.0


def haversine_m(lat1: float, lon1: float, lat2: float, lon2: float) -> float:
    p1, p2 = math.radians(lat1), math.radians(lat2)
    dp, dl = p2 - p1, math.radians(lon2 - lon1)
    h = math.sin(dp / 2) ** 2 + math.cos(p1) * math.cos(p2) * math.sin(dl / 2) ** 2
    return 2 * EARTH_R * math.asin(min(1.0, math.sqrt(h)))


def bearing_deg(lat1: float, lon1: float, lat2: float, lon2: float) -> float:
    p1, p2 = math.radians(lat1), math.radians(lat2)
    dl = math.radians(lon2 - lon1)
    x = math.sin(dl) * math.cos(p2)
    y = math.cos(p1) * math.sin(p2) - math.sin(p1) * math.cos(p2) * math.cos(dl)
    return (math.degrees(math.atan2(x, y)) + 360) % 360


def school_hours_override() -> list[list[int]] | None:
    raw = os.environ.get("SCHOOL_HOURS", "").strip()
    try:
        start, end = (int(x) for x in raw.split("-"))
    except ValueError:
        return None
    if not 0 <= start < end <= 24:
        return None
    return [[start, 0, 23, 59]] if end == 24 else [[start, 0, end, 0]]


def hours_label(hours: list[list[int]]) -> str:
    return ", ".join(f"{h0:02d}:{m0:02d}-{h1:02d}:{m1:02d}" for h0, m0, h1, m1 in hours)


def point_in_polygon(lat: float, lon: float, poly: list[list[float]]) -> bool:
    inside = False
    n = len(poly)
    j = n - 1
    for i in range(n):
        yi, xi = poly[i]
        yj, xj = poly[j]
        if (yi > lat) != (yj > lat) and lon < (xj - xi) * (lat - yi) / ((yj - yi) or 1e-12) + xi:
            inside = not inside
        j = i
    return inside


@dataclass(frozen=True)
class Zone:
    id: str
    name: str
    type: str
    shape: str
    center: tuple[float, float] | None = None
    radius_m: float = 0.0
    polygon: tuple[tuple[float, float], ...] = ()
    rule: dict = field(default_factory=dict, hash=False, compare=False)
    capabilities: tuple[str, ...] = ()

    def contains(self, lat: float, lon: float) -> bool:
        if self.shape == "circle" and self.center:
            return haversine_m(lat, lon, *self.center) <= self.radius_m
        if self.shape == "polygon":
            return point_in_polygon(lat, lon, [list(p) for p in self.polygon])
        return False

    def rule_active(self, ts_ms: int) -> bool:
        hours = (school_hours_override() if self.type == "school" else None) or self.rule.get("hours")
        if not hours:
            return True
        t = datetime.fromtimestamp(ts_ms / 1000, IST)
        minute = t.hour * 60 + t.minute
        return any(h0 * 60 + m0 <= minute <= h1 * 60 + m1 for h0, m0, h1, m1 in hours)

    def anchor(self) -> tuple[float, float]:
        if self.center:
            return self.center
        lats = [p[0] for p in self.polygon]
        lons = [p[1] for p in self.polygon]
        return (sum(lats) / len(lats), sum(lons) / len(lons))


@lru_cache(maxsize=1)
def zones() -> tuple[Zone, ...]:
    raw = json.loads((DATA / "geo.json").read_text())["zones"]
    out = []
    for z in raw:
        out.append(
            Zone(
                id=z["id"], name=z["name"], type=z["type"], shape=z["shape"],
                center=tuple(z["center"]) if z.get("center") else None,
                radius_m=float(z.get("radius_m", 0)),
                polygon=tuple(tuple(p) for p in z.get("polygon", [])),
                rule=z.get("rule", {}), capabilities=tuple(z.get("capabilities", [])),
            )
        )
    return tuple(out)


@lru_cache(maxsize=1)
def routes() -> dict[str, dict]:
    raw = json.loads((DATA / "routes.json").read_text())
    return {r["id"]: r for r in raw["routes"]}


def zones_at(lat: float, lon: float) -> list[Zone]:
    return [z for z in zones() if z.contains(lat, lon)]


def nearest_service_bay(lat: float, lon: float, powertrain: str = "ICE") -> dict | None:
    best = None
    for z in zones():
        if z.type != "service_bay" or (z.capabilities and powertrain not in z.capabilities):
            continue
        d = haversine_m(lat, lon, *z.anchor())
        if best is None or d < best[0]:
            best = (d, z)
    if best is None:
        return None
    d, z = best
    return {"id": z.id, "name": z.name, "km": round(d / 1000, 1), "lat": z.anchor()[0], "lon": z.anchor()[1]}
