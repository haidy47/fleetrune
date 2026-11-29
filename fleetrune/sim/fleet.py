from __future__ import annotations

import bisect
import math
import random
from dataclasses import dataclass, field

from .. import geo

KMH = 1 / 3.6

HGV_ROUTES = ("peenya__whitefield", "hoskote__peenya", "nelamangala__electronic_city", "bommasandra__jayanagar")
EV_ROUTES = ("electronic_city__hebbal", "yeshwanthpur__koramangala", "kengeri__kr_puram", "airport__majestic")
CBD_ROUTES = ("kengeri__kr_puram", "yeshwanthpur__koramangala", "electronic_city__hebbal")

ROUTE_END_DECEL = 1.5
COOLANT_DTC_C = 110.0
OIL_DTC_BAR = 1.0
PACK_DTC_C = 58.0


class Route:
    def __init__(self, raw: dict) -> None:
        self.id = raw["id"]
        self.points: list[tuple[float, float]] = [tuple(p) for p in raw["points"]]
        self.cum = [0.0]
        for a, b in zip(self.points, self.points[1:], strict=False):
            self.cum.append(self.cum[-1] + geo.haversine_m(*a, *b))
        self.length = self.cum[-1]
        self.zone_marks: list[tuple[float, str]] = []
        for z in geo.zones():
            if z.type not in ("school", "no_entry"):
                continue
            for d, p in zip(self.cum, self.points, strict=False):
                if z.contains(*p):
                    self.zone_marks.append((d, z.id))
                    break

    def locate(self, s: float) -> tuple[float, float, float]:
        s = min(max(s, 0.0), self.length)
        i = max(1, bisect.bisect_left(self.cum, s))
        i = min(i, len(self.points) - 1)
        a, b = self.points[i - 1], self.points[i]
        seg = self.cum[i] - self.cum[i - 1] or 1.0
        f = (s - self.cum[i - 1]) / seg
        lat = a[0] + (b[0] - a[0]) * f
        lon = a[1] + (b[1] - a[1]) * f
        return lat, lon, geo.bearing_deg(*a, *b)


_ROUTES: dict[str, Route] = {}


def route(rid: str) -> Route:
    if rid not in _ROUTES:
        _ROUTES[rid] = Route(geo.routes()[rid])
    return _ROUTES[rid]


@dataclass
class Scenario:
    name: str
    started_ms: int
    params: dict = field(default_factory=dict)
    ended: bool = False


@dataclass
class Vehicle:
    vid: str
    driver_id: str
    powertrain: str
    vclass: str
    route_id: str
    s: float
    direction: int
    rng: random.Random
    speed: float = 0.0
    accel: float = 0.0
    cruise_kmh: float = 45.0
    dwell_s: float = 0.0
    signal_s: float = 0.0
    next_signal_s: float = 120.0
    odometer_km: float = 0.0
    coolant_c: float = 88.0
    oil_bar: float = 3.2
    battery_v: float = 14.1
    energy_pct: float = 80.0
    pack_c: float = 31.0
    rpm: float = 0.0
    stopped_s: float = 0.0
    hold_until_ms: int = 0
    complies: bool = True
    limp_at_ms: int | None = None
    home_route_id: str | None = None
    scenarios: dict[str, Scenario] = field(default_factory=dict)
    active_dtc: set[str] = field(default_factory=set)
    lat: float = 0.0
    lon: float = 0.0
    heading: float = 0.0

    @property
    def r(self) -> Route:
        return route(self.route_id)

    def scenario(self, name: str) -> Scenario | None:
        sc = self.scenarios.get(name)
        return sc if sc and not sc.ended else None

    def remaining_m(self) -> float:
        return (self.r.length - self.s) if self.direction > 0 else self.s

    def distance_to_next_zone(self, zone_type: str) -> float | None:
        best = None
        for d, zid in self.r.zone_marks:
            if not zid.startswith(zone_type):
                continue
            ahead = (d - self.s) * self.direction
            if ahead > 0 and (best is None or ahead < best):
                best = ahead
        return best

    def current_zones(self) -> list[geo.Zone]:
        return geo.zones_at(self.lat, self.lon)

    def step(self, now_ms: int, dt: float, time_scale: float, traffic: float) -> None:
        rng = self.rng
        r = self.r
        harsh = self.scenario("harsh_driver")
        speeding = self.scenario("school_speeding")

        target = self.cruise_kmh * traffic * KMH
        if self.dwell_s > 0:
            self.dwell_s -= dt
            target = 0.0
        elif now_ms < self.hold_until_ms:
            target = 0.0
        else:
            self.next_signal_s -= dt
            if self.signal_s > 0:
                self.signal_s -= dt
                target = 0.0
            elif self.next_signal_s <= 0:
                self.signal_s = rng.uniform(15, 40)
                self.next_signal_s = rng.uniform(90, 240)
            zone_types = {z.type for z in self.current_zones()}
            approaching_school = (self.distance_to_next_zone("school") or 1e9) < 150
            if ("school" in zone_types or approaching_school) and self.complies and not speeding:
                target = min(target, 22 * KMH)
            if speeding:
                target = max(target, 48 * KMH)
        a_dt = ROUTE_END_DECEL * max(dt, 0.2)
        target = min(target, max(0.5, a_dt * (math.sqrt(1 + 2 * self.remaining_m() / (a_dt * max(dt, 0.2))) - 1)))

        max_up, max_down = 1.0, -2.2
        if harsh and rng.random() < 0.04 * dt and self.speed > 8:
            self.accel = rng.uniform(-6.0, -4.5)
            self.speed = max(0.0, self.speed + self.accel * dt)
        elif harsh and rng.random() < 0.03 * dt and self.speed < 10:
            self.accel = rng.uniform(3.2, 4.2)
            self.speed = self.speed + self.accel * dt
        else:
            want = (target - self.speed) / max(dt, 1e-3)
            self.accel = max(max_down, min(max_up, want)) + rng.gauss(0, 0.05)
            self.speed = max(0.0, self.speed + self.accel * dt)

        self.s += self.speed * dt * self.direction
        if self.s >= r.length or self.s <= 0:
            self.s = min(max(self.s, 0.0), r.length)
            self.direction *= -1
            self.dwell_s = rng.uniform(60, 180)
            self.speed = 0.0
            if self.home_route_id and not any(not sc.ended for sc in self.scenarios.values()):
                self.route_id, self.home_route_id = self.home_route_id, None
                self.s, self.direction = 0.0, 1
        self.odometer_km += self.speed * dt / 1000
        self.lat, self.lon, hdg = r.locate(self.s)
        self.heading = hdg if self.direction > 0 else (hdg + 180) % 360
        self.stopped_s = self.stopped_s + dt if self.speed < 0.5 else 0.0

        kmh = self.speed * 3.6
        load = min(1.5, max(0.0, kmh / 60 + max(0.0, self.accel) / 2))
        if self.powertrain == "ICE":
            self._ice(now_ms, dt, time_scale, kmh, load)
        else:
            self._ev(now_ms, dt, time_scale, kmh, load)

    def _ice(self, now_ms: int, dt: float, ts: float, kmh: float, load: float) -> None:
        rng = self.rng
        self.rpm = 700 + rng.gauss(0, 15) if kmh < 1 else 900 + kmh * 26 + rng.gauss(0, 40)
        set_c = 88 + 5 * load
        oh = self.scenario("overheat")
        if oh:
            mins = (now_ms - oh.started_ms) / 60000 * ts
            rate = oh.params.get("rate_c_per_min", 2.5)
            set_c += rate * mins * 1.6
            if self.stopped_s > 30 and self._parked(now_ms):
                set_c = 86
                if self.coolant_c < 95:
                    oh.ended = True
        tau = 45.0
        self.coolant_c += (set_c - self.coolant_c) * min(1.0, dt / tau) + rng.gauss(0, 0.08)
        self.coolant_c = min(self.coolant_c, 125.0)
        oil = 1.6 + self.rpm / 1000 * 1.1
        leak = self.scenario("oil_leak")
        if leak:
            mins = (now_ms - leak.started_ms) / 60000 * ts
            oil = max(0.5, oil - leak.params.get("rate_bar_per_min", 0.3) * mins)
            if self.stopped_s > 60 and self._parked(now_ms):
                leak.ended = True
        self.oil_bar += (oil - self.oil_bar) * min(1.0, dt / 5) + rng.gauss(0, 0.03)
        self.battery_v = 14.1 + rng.gauss(0, 0.05)
        self.energy_pct = max(5.0, self.energy_pct - self.speed * dt / 1000 * 0.035)
        self.pack_c, hv = 0.0, 0.0
        self._dtc("P0217", self.coolant_c >= COOLANT_DTC_C, self.coolant_c < 100)
        self._dtc("P0524", self.oil_bar < OIL_DTC_BAR and self.rpm > 600, self.oil_bar > 1.6)
        self._hv = hv

    def _ev(self, now_ms: int, dt: float, ts: float, kmh: float, load: float) -> None:
        rng = self.rng
        self.rpm = kmh * 95 + (rng.gauss(0, 20) if kmh > 1 else 0)
        set_c = 38 + 8 * load
        self.coolant_c += (set_c - self.coolant_c) * min(1.0, dt / 60) + rng.gauss(0, 0.05)
        self.oil_bar = 0.0
        self.battery_v = 13.6 + rng.gauss(0, 0.04)
        km = self.speed * dt / 1000
        drain = km * (0.2 + 0.0015 * kmh) / 60 * 100
        low = self.scenario("low_energy")
        if low:
            drain *= 6.0 * ts
        self.energy_pct = max(1.0, self.energy_pct - drain)
        set_p = 31 + 6 * load
        th = self.scenario("ev_thermal")
        if th:
            mins = (now_ms - th.started_ms) / 60000 * ts
            set_p += th.params.get("rate_c_per_min", 2.6) * mins * 1.5
            if self.stopped_s > 45 and self._parked(now_ms):
                set_p = 33
                if self.pack_c < 40:
                    th.ended = True
        self.pack_c += (set_p - self.pack_c) * min(1.0, dt / 90) + rng.gauss(0, 0.04)
        self.pack_c = min(self.pack_c, 75.0)
        self._hv = 330 + self.energy_pct * 0.75 + rng.gauss(0, 0.5)
        self._dtc("P0A7E", self.pack_c >= PACK_DTC_C, self.pack_c < 50)

    def _parked(self, now_ms: int) -> bool:
        return now_ms < self.hold_until_ms or self.dwell_s > 0

    def _dtc(self, code: str, set_cond: bool, clear_cond: bool) -> None:
        if set_cond:
            self.active_dtc.add(code)
        elif clear_cond:
            self.active_dtc.discard(code)

    def frame(self, now_ms: int) -> dict:
        return {
            "devId": self.vid,
            "tsMs": now_ms,
            "lat": round(self.lat, 6),
            "lon": round(self.lon, 6),
            "spdKmh": round(self.speed * 3.6, 1),
            "hdgDeg": round(self.heading, 1),
            "odoKm": round(self.odometer_km, 3),
            "engRpm": round(self.rpm),
            "cltC": round(self.coolant_c, 2),
            "oilBar": round(self.oil_bar, 2),
            "batV": round(self.battery_v, 2),
            "energyPct": round(self.energy_pct, 2),
            "packC": round(self.pack_c, 2),
            "hvV": round(getattr(self, "_hv", 0.0), 1),
            "dtc": ",".join(sorted(self.active_dtc)),
            "drvId": self.driver_id,
            "vClass": self.vclass,
            "pwr": self.powertrain,
            "routeId": self.route_id,
        }


def traffic_factor(now_ms: int) -> float:
    from datetime import datetime

    h = datetime.fromtimestamp(now_ms / 1000, geo.IST).hour
    if 8 <= h < 11 or 17 <= h < 21:
        return 0.65
    if h >= 23 or h < 6:
        return 1.15
    return 0.9


def build_fleet(size: int, ev_share: float, seed: int) -> list[Vehicle]:
    master = random.Random(seed)
    n_ev = round(size * ev_share)
    fleet: list[Vehicle] = []
    for i in range(size):
        is_ev = i >= size - n_ev
        rid = (EV_ROUTES if is_ev else HGV_ROUTES)[i % 4]
        r = route(rid)
        rng = random.Random(seed * 1000 + i)
        v = Vehicle(
            vid=f"ZN-{'EVN' if is_ev else 'TRK'}-{i + 1:03d}",
            driver_id=f"DRV-{i + 1:03d}",
            powertrain="EV" if is_ev else "ICE",
            vclass="LCV" if is_ev else "HGV",
            route_id=rid,
            s=master.uniform(0.05, 0.95) * r.length,
            direction=master.choice((1, -1)),
            rng=rng,
            cruise_kmh=master.uniform(38, 50) if not is_ev else master.uniform(42, 55),
            energy_pct=master.uniform(55, 95),
            next_signal_s=master.uniform(10, 200),
            odometer_km=master.uniform(20_000, 240_000),
        )
        v.coolant_c = 88 + master.uniform(-2, 2) if not is_ev else 40.0
        v.lat, v.lon, v.heading = r.locate(v.s)
        fleet.append(v)
    return fleet


def place_before_zone(v: Vehicle, rid: str, zone_prefix: str, metres_before: float = 700.0) -> bool:
    r = route(rid)
    marks = [d for d, zid in r.zone_marks if zid.startswith(zone_prefix)]
    if not marks:
        return False
    if v.home_route_id is None:
        v.home_route_id = v.route_id
    v.route_id = rid
    v.direction = 1
    v.s = max(0.0, marks[0] - metres_before)
    v.dwell_s = v.signal_s = 0.0
    v.lat, v.lon, v.heading = r.locate(v.s)
    return True


def distance_m(v: Vehicle, lat: float, lon: float) -> float:
    return geo.haversine_m(v.lat, v.lon, lat, lon)


__all__ = ["Vehicle", "Scenario", "build_fleet", "traffic_factor", "place_before_zone", "route",
           "CBD_ROUTES", "COOLANT_DTC_C", "OIL_DTC_BAR", "PACK_DTC_C"]
