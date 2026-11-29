from __future__ import annotations

import logging
from collections.abc import Iterable

from .. import geo, logs
from ..config import Settings
from ..runtime import Out, Stage
from . import fleet as F

log = logs.get("fleetrune.sim")

SCENARIOS = ("overheat", "compound", "oil_leak", "ev_thermal", "low_energy", "harsh_driver",
             "school_speeding", "no_entry_breach")

REEL = [(20, "overheat"), (80, "harsh_driver"), (140, "school_speeding"), (200, "ev_thermal"),
        (260, "no_entry_breach"), (320, "compound"), (400, "oil_leak"), (460, "low_energy")]
REEL_PERIOD_S = 720

CHARGE_REACTION_MS = 60_000
LIMP_AFTER_DTC_MS = 60_000
LIMP_HOLD_MS = 5 * 60_000
MIN_ROUTE_LEFT_M = 6000.0
CHARGE_PCT_PER_S = 0.6
CHARGE_TARGET_PCT = 90.0

TIMED = {"harsh_driver": 8 * 60_000, "school_speeding": 6 * 60_000, "no_entry_breach": 10 * 60_000}


class SimStage(Stage):
    name = "fr-sim"
    inputs = ("control", "dispatch")
    tick_interval_ms = 1000

    def __init__(self, settings: Settings) -> None:
        self.settings = settings
        self.tick_interval_ms = settings.tick_ms
        self.fleet = F.build_fleet(settings.fleet_size, settings.ev_share, settings.seed)
        self.by_id = {v.vid: v for v in self.fleet}
        self.last_tick: int | None = None
        self.reel_on = settings.demo_reel
        self.reel_start: int | None = None
        self.reel_done: set[int] = set()
        self.pending: list[Out] = []
        self.injected = 0
        self.pending_holds: dict[str, int] = {}
        self.pending_charge: dict[str, int] = {}

    def handle(self, topic: str, msg: dict, now: int) -> Iterable[Out]:
        if topic == "dispatch":
            self._on_dispatch(msg, now)
            return ()
        cmd = msg.get("cmd")
        if cmd == "scenario":
            return self.inject(str(msg.get("scenario")), msg.get("vehicle_id"), msg.get("params") or {}, now)
        if cmd == "clear":
            self.clear(msg.get("vehicle_id"))
            return [Out("control", {"cmd": "ack", "action": "clear", "vehicle_id": msg.get("vehicle_id"),
                                    "ts": now})]
        if cmd == "reel":
            on = msg.get("on", True)
            self.reel_on = on if isinstance(on, bool) else str(on).strip().lower() in ("1", "true", "on", "yes")
            self.reel_start, self.reel_done = None, set()
            return [Out("control", {"cmd": "ack", "action": "reel", "on": self.reel_on, "ts": now})]
        return ()

    def _on_dispatch(self, msg: dict, now: int) -> None:
        if msg.get("channel") != "driver":
            return
        v = self.by_id.get(str(msg.get("vehicle_id")))
        if not v or not v.complies:
            return
        code = msg.get("action_code")
        if code in ("pull_over", "stop_safely"):
            self.pending_holds[v.vid] = now + 15_000
        elif code == "reroute_charge" and v.powertrain == "EV":
            self.pending_charge.setdefault(v.vid, now + CHARGE_REACTION_MS)
        elif code == "slow_down":
            sc = v.scenario("school_speeding")
            if sc:
                sc.ended = True
            hd = v.scenario("harsh_driver")
            if hd and msg.get("family") == "driving":
                hd.ended = True

    @staticmethod
    def _charging_stop(v: F.Vehicle) -> None:
        low = v.scenario("low_energy")
        if low:
            low.ended = True
        v.dwell_s = max(v.dwell_s, (CHARGE_TARGET_PCT - v.energy_pct) / CHARGE_PCT_PER_S + 10)

    def clear(self, vehicle_id: str | None) -> None:
        targets = [self.by_id[vehicle_id]] if vehicle_id in self.by_id else self.fleet
        for v in targets:
            for sc in v.scenarios.values():
                sc.ended = True
            v.complies = True
            v.hold_until_ms = 0
            v.limp_at_ms = None
            self.pending_holds.pop(v.vid, None)
            self.pending_charge.pop(v.vid, None)

    def _pick(self, scenario: str, now: int) -> F.Vehicle | None:
        def free(v: F.Vehicle) -> bool:
            return not any(not s.ended for s in v.scenarios.values()) and v.dwell_s <= 0 and v.speed > 4

        if scenario in ("overheat", "compound", "oil_leak", "no_entry_breach"):
            pool = [v for v in self.fleet if v.powertrain == "ICE"]
        elif scenario in ("ev_thermal", "low_energy"):
            pool = [v for v in self.fleet if v.powertrain == "EV"]
        elif scenario == "school_speeding":
            pool = [v for v in self.fleet if v.vclass != "HGV"] or list(self.fleet)
        else:
            pool = list(self.fleet)
        cands = [v for v in pool if free(v)] or [v for v in pool if not v.scenarios] or pool
        cands = [v for v in cands if v.remaining_m() >= MIN_ROUTE_LEFT_M] or cands
        if scenario == "school_speeding":
            ranked = sorted(cands, key=lambda v: v.distance_to_next_zone("school") or 1e12)
            return ranked[0] if ranked else None
        return cands[(now // 1000) % len(cands)] if cands else None

    def inject(self, scenario: str, vehicle_id: str | None, params: dict, now: int) -> list[Out]:
        if scenario not in SCENARIOS:
            return [Out("control", {"cmd": "ack", "ok": False, "error": f"unknown scenario {scenario}",
                                    "ts": now})]
        v = self.by_id.get(vehicle_id) if vehicle_id else self._pick(scenario, now)
        if v is None:
            return [Out("control", {"cmd": "ack", "ok": False, "error": "no vehicle available", "ts": now})]
        name = "overheat" if scenario == "compound" else scenario
        v.scenarios[name] = F.Scenario(name, now, dict(params))
        if scenario == "compound":
            v.complies = False
        if scenario == "low_energy":
            v.energy_pct = min(v.energy_pct, 24.0)
        if scenario == "school_speeding":
            for rid in ("yeshwanthpur__koramangala", "electronic_city__hebbal", "kengeri__kr_puram"):
                if F.place_before_zone(v, rid, "school", 400):
                    break
        if scenario == "no_entry_breach":
            F.place_before_zone(v, F.CBD_ROUTES[self.injected % len(F.CBD_ROUTES)], "noentry", 350)
        self.injected += 1
        logs.kv(log, logging.INFO, "scenario injected", scenario=scenario, vehicle_id=v.vid)
        ack = {"cmd": "ack", "ok": True, "scenario": scenario, "vehicle_id": v.vid, "powertrain": v.powertrain,
               "ts": now}
        if scenario == "school_speeding":
            school = next((z for z in geo.zones() if z.type == "school"), None)
            if school and not school.rule_active(now):
                hours = geo.school_hours_override() or school.rule.get("hours") or []
                ack["note"] = f"school-zone rule inactive now ({geo.hours_label(hours)} IST): no incident expected"
        return [Out("control", ack, key=v.vid)]

    def _engine_protection(self, v: F.Vehicle, now: int) -> None:
        if v.complies:
            return
        if not v.scenario("overheat"):
            v.complies, v.limp_at_ms = True, None
            return
        if "P0217" not in v.active_dtc:
            return
        if v.limp_at_ms is None:
            v.limp_at_ms = now + int(LIMP_AFTER_DTC_MS / max(self.settings.time_scale, 0.1))
        elif now >= v.limp_at_ms and now >= v.hold_until_ms:
            v.hold_until_ms = now + LIMP_HOLD_MS

    def tick(self, now: int) -> Iterable[Out]:
        dt = 1.0 if self.last_tick is None else max(0.2, min(5.0, (now - self.last_tick) / 1000))
        self.last_tick = now
        outs: list[Out] = self._reel(now)
        traffic = F.traffic_factor(now)
        for vid, t in list(self.pending_holds.items()):
            if now >= t:
                self.by_id[vid].hold_until_ms = now + 5 * 60_000
                del self.pending_holds[vid]
        for vid, t in list(self.pending_charge.items()):
            if now >= t:
                self._charging_stop(self.by_id[vid])
                del self.pending_charge[vid]
        for v in self.fleet:
            for name, sc in v.scenarios.items():
                if not sc.ended and name in TIMED and now - sc.started_ms > TIMED[name]:
                    sc.ended = True
            self._engine_protection(v, now)
            if v.powertrain == "EV" and v.dwell_s > 0 and v.energy_pct < 90:
                v.energy_pct = min(CHARGE_TARGET_PCT, v.energy_pct + CHARGE_PCT_PER_S * dt)
            v.step(now, dt, self.settings.time_scale, traffic)
            outs.append(Out("vendor", v.frame(now), key=v.vid))
        return outs

    def _reel(self, now: int) -> list[Out]:
        if not self.reel_on:
            return []
        if self.reel_start is None:
            self.reel_start = now
        elapsed = (now - self.reel_start) / 1000
        if elapsed >= REEL_PERIOD_S:
            self.reel_start, self.reel_done = now, set()
            elapsed = 0
        outs = []
        for i, (off, scenario) in enumerate(REEL):
            if i not in self.reel_done and elapsed >= off:
                self.reel_done.add(i)
                outs += self.inject(scenario, None, {}, now)
        return outs

    def stats(self) -> dict:
        active = sum(1 for v in self.fleet for s in v.scenarios.values() if not s.ended)
        return {"vehicles": len(self.fleet), "active_scenarios": active, "injected": self.injected}
