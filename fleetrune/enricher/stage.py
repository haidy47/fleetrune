from __future__ import annotations

import math
from collections.abc import Iterable
from dataclasses import dataclass, field

from .. import dtc as DTC
from ..contracts import dtc_list, stable_id, validate_canonical
from ..runtime import Out, Stage
from .trend import Trend, time_to_threshold

HARSH_BRAKE = -3.5
HARSH_ACCEL = 3.0
OVERSPEED = {"HGV": 65.0, "LCV": 70.0}
HORIZON_S = 15 * 60
EV_PACK_KWH = 60.0
EV_KWH_PER_KM = 0.25


@dataclass(frozen=True)
class SignalSpec:
    field: str
    threshold: float
    rising: bool
    guard: float
    min_rate_per_min: float
    dtc: str
    label: str
    unit: str
    powertrain: str


SIGNALS = (
    SignalSpec("coolant_c", 110.0, True, 96.0, 0.6, "P0217", "Engine coolant", "°C", "ICE"),
    SignalSpec("oil_bar", 1.0, False, 2.0, 0.08, "P0524", "Oil pressure", "bar", "ICE"),
    SignalSpec("pack_c", 58.0, True, 44.0, 0.4, "P0A7E", "HV battery pack", "°C", "EV"),
)


@dataclass
class VehicleState:
    last_ts: int | None = None
    last_speed: float | None = None
    driver_score: float = 100.0
    dtc: set[str] = field(default_factory=set)
    trends: dict[str, Trend] = field(default_factory=dict)
    warn_active: dict[str, int] = field(default_factory=dict)
    warn_quiet_since: dict[str, int] = field(default_factory=dict)
    last_harsh: int = 0
    over_since: int | None = None
    last_overspeed_evt: int = 0
    last_energy_evt: int = 0


class EnricherStage(Stage):
    name = "fr-enricher"
    inputs = ("telemetry",)

    def __init__(self) -> None:
        self.state: dict[str, VehicleState] = {}
        self.events = 0

    def _event(self, msg: dict, etype: str, kind: str, severity: int, detail: str, **extra) -> Out:
        vid = msg["vehicle_id"]
        ev = {
            "event_id": stable_id(vid, etype, msg["ts"], extra.get("signal", extra.get("dtc_code", ""))),
            "type": etype,
            "kind": kind,
            "severity": severity,
            "vehicle_id": vid,
            "driver_id": msg.get("driver_id"),
            "powertrain": msg.get("powertrain"),
            "vehicle_class": msg.get("vehicle_class"),
            "ts": msg["ts"],
            "lat": msg["lat"],
            "lon": msg["lon"],
            "speed_kmh": msg["speed_kmh"],
            "detail": detail,
            **extra,
        }
        self.events += 1
        return Out("events", ev, key=vid)

    def handle(self, topic: str, msg: dict, now: int) -> Iterable[Out]:
        validate_canonical(msg)
        vid = msg["vehicle_id"]
        st = self.state.setdefault(vid, VehicleState())
        ts = int(msg["ts"])
        if st.last_ts is not None and ts <= st.last_ts:
            return ()
        speed = float(msg["speed_kmh"])
        outs: list[Out] = []

        accel = 0.0
        if st.last_ts is not None and st.last_speed is not None:
            dt = (ts - st.last_ts) / 1000
            if 0 < dt <= 10:
                accel = (speed - st.last_speed) / 3.6 / dt
        st.last_ts, st.last_speed = ts, speed

        if accel <= HARSH_BRAKE and ts - st.last_harsh > 5000:
            st.last_harsh = ts
            st.driver_score = max(0.0, st.driver_score - 4)
            outs.append(self._event(msg, "harsh_brake", "safety", 2,
                                    f"Harsh braking {accel:.1f} m/s² at {speed:.0f} km/h",
                                    value=round(accel, 2)))
        elif accel >= HARSH_ACCEL and ts - st.last_harsh > 5000:
            st.last_harsh = ts
            st.driver_score = max(0.0, st.driver_score - 2)
            outs.append(self._event(msg, "harsh_accel", "safety", 1,
                                    f"Harsh acceleration {accel:.1f} m/s²", value=round(accel, 2)))
        limit = OVERSPEED.get(str(msg.get("vehicle_class")), 70.0)
        if speed > limit:
            st.over_since = st.over_since or ts
            if ts - st.over_since >= 5000 and ts - st.last_overspeed_evt > 60_000:
                st.last_overspeed_evt = ts
                st.driver_score = max(0.0, st.driver_score - 3)
                outs.append(self._event(msg, "overspeed", "safety", 2,
                                        f"{speed:.0f} km/h over the {limit:.0f} km/h fleet limit",
                                        value=speed, threshold=limit))
        else:
            st.over_since = None
        st.driver_score = min(100.0, st.driver_score + 0.01)

        codes = set(dtc_list(msg.get("dtc")))
        for code in sorted(codes - st.dtc):
            outs.append(self._event(msg, "dtc_raised", "health", 4,
                                    f"{code}: {DTC.describe(code)}", dtc_code=code,
                                    component=DTC.component(code), family=DTC.family(code)))
        for code in sorted(st.dtc - codes):
            outs.append(self._event(msg, "dtc_cleared", "health", 1, f"{code} cleared", dtc_code=code,
                                    family=DTC.family(code)))
        st.dtc = codes

        best = None
        for spec in SIGNALS:
            if msg.get("powertrain") != spec.powertrain or spec.field not in msg:
                continue
            value = float(msg[spec.field])
            trend = st.trends.setdefault(spec.field, Trend())
            fit = trend.update(ts / 1000, value)
            if fit is None:
                continue
            beyond_guard = fit.level > spec.guard if spec.rising else fit.level < spec.guard
            if spec.field == "oil_bar" and float(msg.get("rpm", 0)) < 600:
                beyond_guard = False
            fc = time_to_threshold(fit, spec.threshold, spec.rising) if beyond_guard else None
            rate_ok = abs(fit.slope) * 60 >= spec.min_rate_per_min
            firing = bool(
                fc and fc.ttt_s <= HORIZON_S and fit.n >= 20 and rate_ok and fit.t_stat >= 4 and fit.r2 >= 0.6
                and spec.dtc not in codes
            )
            if firing and fc:
                st.warn_quiet_since.pop(spec.field, None)
                last = st.warn_active.get(spec.field)
                if last is None or ts - last >= 30_000:
                    first = last is None
                    st.warn_active[spec.field] = ts
                    sev = 4 if fc.ttt_s < 300 else 3
                    mins = fc.ttt_s / 60
                    outs.append(self._event(
                        msg, "predictive_warning", "health", sev,
                        f"{spec.label} {fit.level:.1f} {spec.unit}, trending {fc.slope_per_min:+.2f} "
                        f"{spec.unit}/min: reaches {spec.threshold:g} {spec.unit} in ~{mins:.1f} min",
                        signal=spec.field, value=round(fit.level, 2), threshold=spec.threshold,
                        forecast={"ttt_s": round(fc.ttt_s), "lo_s": round(fc.lo_s),
                                  "hi_s": round(fc.hi_s) if fc.hi_s is not None else None,
                                  "slope_per_min": round(fc.slope_per_min, 3), "r2": round(fc.r2, 3)},
                        expected_dtc=spec.dtc, family=DTC.family(spec.dtc), first=first,
                    ))
                if best is None or fc.ttt_s < best[1].ttt_s:
                    best = (spec, fc)
            elif spec.field in st.warn_active:
                quiet = st.warn_quiet_since.setdefault(spec.field, ts)
                if ts - quiet >= 60_000 or spec.dtc in codes:
                    st.warn_active.pop(spec.field, None)
                    st.warn_quiet_since.pop(spec.field, None)
                    if spec.dtc not in codes:
                        outs.append(self._event(msg, "predictive_cleared", "health", 1,
                                                f"{spec.label} trend back to normal", signal=spec.field,
                                                family=DTC.family(spec.dtc)))

        range_km = None
        if msg.get("powertrain") == "EV":
            soc = float(msg.get("energy_pct", 100))
            range_km = soc / 100 * EV_PACK_KWH / EV_KWH_PER_KM
            if soc < 20 and ts - st.last_energy_evt > 5 * 60_000:
                st.last_energy_evt = ts
                outs.append(self._event(msg, "low_energy", "health", 3 if soc >= 10 else 4,
                                        f"State of charge {soc:.0f}% (~{range_km:.0f} km range left)",
                                        value=round(soc, 1), range_km=round(range_km, 1),
                                        family="energy"))

        health = 100.0
        if msg.get("powertrain") == "ICE":
            health -= max(0.0, float(msg.get("coolant_c", 0)) - 98) * 3
            health -= max(0.0, 2.0 - float(msg.get("oil_bar", 3))) * 30 if float(msg.get("rpm", 0)) > 600 else 0
        else:
            health -= max(0.0, float(msg.get("pack_c", 0)) - 42) * 3
        health -= 20 * len(codes)
        if best:
            health -= 10
        health = max(0.0, min(100.0, health))

        enriched = {
            **msg,
            "accel_mps2": round(accel, 2),
            "driver_score": round(st.driver_score, 1),
            "health_score": round(health, 1),
            "forecast_signal": best[0].field if best else "",
            "forecast_ttt_s": round(best[1].ttt_s) if best else -1,
            "dtc_count": len(codes),
            "range_km": round(range_km, 1) if range_km is not None else -1,
        }
        outs.insert(0, Out("enriched", enriched, key=vid))
        return outs

    def stats(self) -> dict:
        return {"vehicles": len(self.state), "events": self.events}


def _finite(x: float) -> bool:
    return not (math.isinf(x) or math.isnan(x))
