from __future__ import annotations

import json
import statistics
from collections import deque
from collections.abc import Iterable
from dataclasses import dataclass, field

from .. import dtc as DTC
from .. import geo
from ..contracts import stable_id
from ..runtime import TRACE_KEY, Out, Stage
from .playbook import FAMILY_TITLES, SEVERITY, action

DRIVING_WINDOW_MS = 10 * 60_000
DRIVING_MIN_EVENTS = 3
DRIVING_QUIET_RESOLVE_MS = 10 * 60_000
ESCALATE_IF_MOVING_MS = 90_000
STOPPED_MITIGATE_MS = 45_000
REOPEN_WINDOW_MS = 3 * 60_000
ENERGY_RECOVERED_PCT = 30.0
SCHOOL_TOLERANCE_KMH = 5
SCHOOL_PERSIST_MS = 5_000
HEALTH_FAMILIES = ("engine_thermal", "oil", "ev_battery", "electrical")
SIGNAL_FAMILY = {"coolant_c": "engine_thermal", "oil_bar": "oil", "pack_c": "ev_battery"}
ALERT_FAMILY = {"coolant_c": "engine_thermal", "pack_c": "ev_battery"}
MAX_EVIDENCE = 15


@dataclass
class Incident:
    incident_id: str
    vehicle_id: str
    family: str
    opened_ts: int
    severity: int = 2
    status: str = "open"
    driver_id: str | None = None
    powertrain: str | None = None
    updated_ts: int = 0
    resolved_ts: int | None = None
    first_warning_ts: int | None = None
    failure_ts: int | None = None
    ttt_s: float | None = None
    eta_failure_ts: int | None = None
    corroborated: bool = False
    merge_seen: bool = False
    wo_priority: str | None = None
    window_events: int = 0
    prevented_counted: bool = False
    raw_event_count: int = 0
    evidence: list[dict] = field(default_factory=list)
    trace: list = field(default_factory=list)
    version: int = 0
    notice_ts: int | None = None
    zone: dict | None = None
    peak_speed: float = 0.0
    detail: str = ""
    lat: float = 0.0
    lon: float = 0.0
    dispatched: set[str] = field(default_factory=set)

    @property
    def lead_time_s(self) -> float | None:
        if self.first_warning_ts and self.failure_ts and self.failure_ts > self.first_warning_ts:
            return (self.failure_ts - self.first_warning_ts) / 1000
        return None


@dataclass
class VehicleCtx:
    lat: float = 0.0
    lon: float = 0.0
    speed: float = 0.0
    ts: int = 0
    powertrain: str = "ICE"
    vclass: str = "HGV"
    driver_id: str | None = None
    moving_since: int | None = None
    stopped_since: int | None = None
    zones: dict[str, dict] = field(default_factory=dict)
    school_over_since: int | None = None
    safety_events: deque = field(default_factory=lambda: deque(maxlen=50))
    dtc: set[str] = field(default_factory=set)


class IncidentStage(Stage):
    name = "fr-incidents"
    inputs = ("safety", "health", "geofence", "thermal", "context", "enriched")
    tick_interval_ms = 5000

    def __init__(self) -> None:
        self.vehicles: dict[str, VehicleCtx] = {}
        self.open: dict[tuple[str, str], Incident] = {}
        self.closed: deque[Incident] = deque(maxlen=200)
        self.raw_events = 0
        self.opened = 0
        self.lead_times: deque[float] = deque(maxlen=50)
        self.warn_ahead: deque[float] = deque(maxlen=50)
        self.by_family: dict[str, int] = {}
        self.prevented = 0
        self.failures = 0
        self._now = 0
        self._clock = 0

    def _ctx(self, vid: str) -> VehicleCtx:
        return self.vehicles.setdefault(vid, VehicleCtx())

    def _record(self, inc: Incident) -> tuple[dict, dict]:
        ctx = self._ctx(inc.vehicle_id)
        bay = geo.nearest_service_bay(ctx.lat or inc.lat, ctx.lon or inc.lon, inc.powertrain or "ICE")
        text = action(inc.family, inc.severity, {
            "vehicle_id": inc.vehicle_id, "driver_id": inc.driver_id, "ttt_s": inc.ttt_s, "bay": bay,
            "detail": inc.detail, "count": inc.window_events or inc.raw_event_count, "status": inc.status,
            "zone_type": (inc.zone or {}).get("zone_type"), "zone_name": (inc.zone or {}).get("zone_name"),
            "speed": inc.peak_speed or ctx.speed, "cap": ((inc.zone or {}).get("rule") or {}).get("speed_cap_kmh", 25),
        })
        return {
            "record": "incident",
            "incident_id": inc.incident_id,
            "version": inc.version,
            "vehicle_id": inc.vehicle_id,
            "driver_id": inc.driver_id,
            "powertrain": inc.powertrain,
            "family": inc.family,
            "title": FAMILY_TITLES.get(inc.family, inc.family),
            "severity": SEVERITY.get(inc.severity, "warning"),
            "severity_level": inc.severity,
            "status": inc.status,
            "detail": inc.detail,
            "action": text["ops"],
            "driver_notice": text["driver"],
            "opened_ts": inc.opened_ts,
            "updated_ts": inc.updated_ts,
            "resolved_ts": inc.resolved_ts,
            "eta_failure_ts": inc.eta_failure_ts,
            "ttt_s": round(inc.ttt_s) if inc.ttt_s is not None else None,
            "lead_time_s": round(inc.lead_time_s) if inc.lead_time_s is not None else None,
            "corroborated": inc.corroborated,
            "raw_event_count": inc.raw_event_count,
            "nearest_service": bay,
            "location": {"lat": ctx.lat or inc.lat, "lon": ctx.lon or inc.lon, "speed_kmh": ctx.speed},
            "zone": inc.zone,
            "evidence": inc.evidence[-MAX_EVIDENCE:],
            TRACE_KEY: list(inc.trace),
        }, text

    def _emit(self, inc: Incident, now: int, reason: str) -> list[Out]:
        t = self._clock or now
        inc.version += 1
        inc.updated_ts = t
        rec, text = self._record(inc)
        rec["change"] = reason
        outs = [Out("incidents", rec, key=inc.vehicle_id)]
        step = f"{inc.status}:{inc.severity}"
        if inc.status in ("open", "escalated") and step not in inc.dispatched:
            inc.dispatched.add(step)
            base = {"incident_id": inc.incident_id, "vehicle_id": inc.vehicle_id, "ts": t,
                    "family": inc.family, "severity": rec["severity"], _TRACE: list(inc.trace)}
            outs.append(Out("dispatch", {**base, "dispatch_id": stable_id(inc.incident_id, step, "ops"),
                                         "channel": "ops", "text": text["ops"]}, key=inc.vehicle_id))
            if text["driver"]:
                inc.notice_ts = inc.notice_ts or t
                outs.append(Out("dispatch", {**base, "dispatch_id": stable_id(inc.incident_id, step, "drv"),
                                             "channel": "driver", "text": text["driver"],
                                             "action_code": text["driver_code"]}, key=inc.vehicle_id))
            priority = "P1" if inc.severity >= 3 else "P2"
            if text["maintenance"] and inc.family in HEALTH_FAMILIES and priority != inc.wo_priority:
                inc.wo_priority = priority
                bay = rec["nearest_service"]
                outs.append(Out("dispatch", {
                    **base, "dispatch_id": stable_id(inc.incident_id, step, "wo"), "channel": "maintenance",
                    "text": text["maintenance"],
                    "work_order": {
                        "wo_id": "WO-" + stable_id(inc.incident_id, n=8).upper(),
                        "priority": priority,
                        "component": _component(inc),
                        "dtc": sorted(self._ctx(inc.vehicle_id).dtc),
                        "recommended_bay": bay,
                    },
                }, key=inc.vehicle_id))
        if inc.status == "resolved":
            self.open.pop((inc.vehicle_id, inc.family), None)
            self.closed.append(inc)
            if (inc.family in HEALTH_FAMILIES and inc.failure_ts is None and inc.first_warning_ts
                    and not inc.prevented_counted):
                inc.prevented_counted = True
                self.prevented += 1
        return outs

    def _get_or_open(self, msg: dict, family: str, now: int) -> tuple[Incident, bool]:
        vid = msg["vehicle_id"]
        key = (vid, family)
        inc = self.open.get(key)
        if inc:
            return inc, False
        ts = int(msg.get("ts", now))
        if family in HEALTH_FAMILIES:
            inc = self._reopen(key, ts)
            if inc:
                return inc, False
        inc = Incident(incident_id=stable_id(vid, family, ts), vehicle_id=vid, family=family, opened_ts=ts,
                       driver_id=msg.get("driver_id"), powertrain=msg.get("powertrain"),
                       lat=float(msg.get("lat", 0) or 0), lon=float(msg.get("lon", 0) or 0))
        self.open[key] = inc
        self.opened += 1
        self.by_family[family] = self.by_family.get(family, 0) + 1
        return inc, True

    def _reopen(self, key: tuple[str, str], ts: int) -> Incident | None:
        for inc in reversed(self.closed):
            recent = inc.resolved_ts is not None and 0 <= ts - inc.resolved_ts <= REOPEN_WINDOW_MS
            if (inc.vehicle_id, inc.family) == key and recent:
                self.closed.remove(inc)
                inc.status = "escalated" if inc.failure_ts else "open"
                inc.resolved_ts = None
                self.open[key] = inc
                return inc
        return None

    @staticmethod
    def _evidence(inc: Incident, msg: dict, kind: str, detail: str) -> None:
        trace = msg.get(TRACE_KEY) or []
        inc.evidence.append({
            "type": kind,
            "ts": msg.get("ts"),
            "detail": detail,
            "event_id": msg.get("event_id") or msg.get("alert_id"),
            "via": [h.get("s") for h in trace if isinstance(h, dict)],
        })
        inc.evidence = inc.evidence[-MAX_EVIDENCE:]
        inc.raw_event_count += 1
        if trace:
            inc.trace = trace

    def handle(self, topic: str, msg: dict, now: int) -> Iterable[Out]:
        self._now = now
        ts = msg.get("ts") or msg.get("ts_source_b") or msg.get("ts_source_a")
        self._clock = int(ts) if isinstance(ts, int | float) else now
        if topic == "enriched":
            return self._on_telemetry(msg, now)
        if topic in ("safety", "health", "thermal"):
            self.raw_events += 1
        if topic == "geofence":
            return self._on_geofence(msg, now)
        if topic == "thermal":
            return self._on_alert(msg, now)
        if topic == "context":
            return self._on_context(msg, now)
        if topic == "safety":
            return self._on_safety(msg, now)
        if topic == "health":
            return self._on_health(msg, now)
        return ()

    def _on_telemetry(self, msg: dict, now: int) -> list[Out]:
        vid = msg["vehicle_id"]
        c = self._ctx(vid)
        c.lat, c.lon, c.speed, c.ts = float(msg["lat"]), float(msg["lon"]), float(msg["speed_kmh"]), int(msg["ts"])
        c.powertrain = msg.get("powertrain", c.powertrain)
        c.vclass = msg.get("vehicle_class", c.vclass)
        c.driver_id = msg.get("driver_id", c.driver_id)
        if c.speed < 2:
            c.stopped_since = c.stopped_since or c.ts
            c.moving_since = None
        else:
            c.moving_since = c.moving_since or c.ts
            c.stopped_since = None
        outs: list[Out] = []
        school = next((z for z in c.zones.values() if z.get("zone_type") == "school"), None)
        if school:
            zone = next((z for z in geo.zones() if z.id == school["zone_id"]), None)
            cap = (zone.rule.get("speed_cap_kmh", 25) if zone else 25)
            active = zone.rule_active(c.ts) if zone else True
            if active and c.speed > cap + SCHOOL_TOLERANCE_KMH:
                c.school_over_since = c.school_over_since or c.ts
                if c.ts - c.school_over_since >= SCHOOL_PERSIST_MS:
                    inc, new = self._get_or_open(msg, "compliance", now)
                    inc.peak_speed = max(inc.peak_speed, c.speed)
                    if new or (inc.zone or {}).get("zone_id") != school["zone_id"]:
                        inc.zone = {**{k: school.get(k) for k in ("zone_id", "zone_name", "zone_type")},
                                    "rule": {"speed_cap_kmh": cap}}
                        inc.detail = f"{c.speed:.0f} km/h in {school.get('zone_name')} (cap {cap} km/h)"
                        self._evidence(inc, msg, "zone_speeding", inc.detail)
                        self.raw_events += 1
                        outs += self._emit(inc, now, "opened" if new else "updated")
            else:
                c.school_over_since = None
        for fam in HEALTH_FAMILIES:
            inc = self.open.get((vid, fam))
            if not inc:
                continue
            if (inc.status in ("open", "escalated") and inc.notice_ts and c.stopped_since
                    and c.ts - max(c.stopped_since, inc.notice_ts) >= STOPPED_MITIGATE_MS):
                inc.status = "mitigated"
                self._evidence(inc, msg, "vehicle_stopped", "Vehicle stopped safely after notice")
                outs += self._emit(inc, now, "mitigated")
            elif (inc.status == "open" and inc.notice_ts and c.moving_since and c.speed > 10
                  and c.ts - inc.notice_ts >= ESCALATE_IF_MOVING_MS):
                inc.status, inc.severity = "escalated", 3
                self._evidence(inc, msg, "notice_ignored",
                               f"Still driving at {c.speed:.0f} km/h {round((c.ts - inc.notice_ts) / 1000)} s "
                               "after the stop notice")
                outs += self._emit(inc, now, "escalated: driver did not stop")
            elif inc.status == "mitigated" and c.moving_since and c.ts - c.moving_since > 30_000 and c.speed > 10:
                inc.status, inc.severity = "escalated", 3
                self._evidence(inc, msg, "moving_again", "Vehicle moving again before the fault cleared")
                outs += self._emit(inc, now, "escalated: moving again")
        inc = self.open.get((vid, "energy"))
        soc = msg.get("energy_pct")
        if inc and isinstance(soc, int | float) and soc >= ENERGY_RECOVERED_PCT:
            inc.status, inc.resolved_ts = "resolved", c.ts
            inc.detail = f"Charged to {soc:.0f}%"
            self._evidence(inc, msg, "charged", inc.detail)
            outs += self._emit(inc, now, "resolved: charged")
        return outs

    def _on_safety(self, msg: dict, now: int) -> list[Out]:
        c = self._ctx(msg["vehicle_id"])
        ts = int(msg["ts"])
        c.safety_events.append((ts, msg))
        recent = [m for t, m in c.safety_events if ts - t <= DRIVING_WINDOW_MS]
        inc = self.open.get((msg["vehicle_id"], "driving"))
        if inc is None and len(recent) < DRIVING_MIN_EVENTS and int(msg.get("severity", 1)) < 3:
            return []
        inc, new = self._get_or_open(msg, "driving", now)
        if new:
            for m in recent[:-1]:
                self._evidence(inc, m, m.get("type", "safety"), m.get("detail", ""))
        self._evidence(inc, msg, msg.get("type", "safety"), msg.get("detail", ""))
        inc.window_events = len(recent)
        inc.detail = f"{len(recent)} harsh/overspeed events in 10 min"
        return self._emit(inc, now, "opened" if new else "updated")

    def _on_health(self, msg: dict, now: int) -> list[Out]:
        etype = msg.get("type")
        vid = msg["vehicle_id"]
        c = self._ctx(vid)
        if etype == "predictive_warning":
            fam = SIGNAL_FAMILY.get(msg.get("signal", ""), msg.get("family", "other"))
            inc, new = self._get_or_open(msg, fam, now)
            fc = msg.get("forecast") or {}
            inc.ttt_s = fc.get("ttt_s")
            ts = int(msg["ts"])
            inc.eta_failure_ts = ts + int(inc.ttt_s * 1000) if inc.ttt_s is not None else None
            if inc.first_warning_ts is None:
                inc.first_warning_ts = ts
                if inc.ttt_s is not None:
                    self.warn_ahead.append(float(inc.ttt_s))
            inc.detail = msg.get("detail", "")
            self._evidence(inc, msg, "predictive_warning", msg.get("detail", ""))
            return self._emit(inc, now, "opened" if new else "forecast updated")
        if etype == "dtc_raised":
            code = msg.get("dtc_code", "")
            c.dtc.add(code)
            fam = DTC.family(code)
            inc, new = self._get_or_open(msg, fam, now)
            if inc.failure_ts is None:
                inc.failure_ts = int(msg["ts"])
                self.failures += 1
                if inc.prevented_counted:
                    inc.prevented_counted = False
                    self.prevented -= 1
                if inc.lead_time_s:
                    self.lead_times.append(inc.lead_time_s)
            inc.severity = 3
            if inc.status in ("open", "mitigated"):
                inc.status = "escalated" if not new else "open"
            inc.detail = msg.get("detail", "")
            inc.ttt_s, inc.eta_failure_ts = 0, int(msg["ts"])
            self._evidence(inc, msg, "dtc_raised", msg.get("detail", ""))
            return self._emit(inc, now, "opened (fault code)" if new else "escalated: fault code set")
        if etype in ("dtc_cleared", "predictive_cleared"):
            if etype == "dtc_cleared":
                c.dtc.discard(msg.get("dtc_code", ""))
            fam = msg.get("family") or SIGNAL_FAMILY.get(msg.get("signal", ""), "")
            inc = self.open.get((vid, fam))
            if not inc:
                return []
            still = any(DTC.family(d) == fam for d in c.dtc)
            self._evidence(inc, msg, etype, msg.get("detail", ""))
            if still:
                return self._emit(inc, now, "updated")
            inc.status, inc.resolved_ts = "resolved", int(msg["ts"])
            return self._emit(inc, now, "resolved")
        if etype == "low_energy":
            inc, new = self._get_or_open(msg, "energy", now)
            inc.detail = msg.get("detail", "")
            if float(msg.get("value", 100)) < 10:
                inc.severity = 3
            self._evidence(inc, msg, "low_energy", inc.detail)
            return self._emit(inc, now, "opened" if new else "updated")
        return []

    @staticmethod
    def _alert_family(msg: dict) -> str | None:
        fam = ALERT_FAMILY.get(str(msg.get("field", "")))
        if fam:
            return fam
        blob = json.dumps({k: v for k, v in msg.items() if k != TRACE_KEY}, default=str)
        for sig, family in ALERT_FAMILY.items():
            if sig in blob:
                return family
        return None

    def _on_alert(self, msg: dict, now: int) -> list[Out]:
        fam = self._alert_family(msg)
        if not fam or "vehicle_id" not in msg:
            return []
        inc = self.open.get((msg["vehicle_id"], fam))
        if not inc:
            inc, new = self._get_or_open(msg, fam, now)
            inc.detail = f"Threshold rule fired: {msg.get('rule')}"
            self._evidence(inc, msg, "threshold_alert", inc.detail)
            return self._emit(inc, now, "opened (threshold rule)")
        self._evidence(inc, msg, "threshold_alert", f"Independent threshold rule fired: {msg.get('rule')}")
        inc.corroborated = True
        return self._emit(inc, now, "corroborated by threshold rule")

    def _on_context(self, msg: dict, now: int) -> list[Out]:
        sig = msg.get("signal") or msg.get("signal_source_a") or ""
        fam = SIGNAL_FAMILY.get(sig) or DTC.family(msg.get("dtc_code", "")) or ""
        alert_field = msg.get("field_source_b") or msg.get("field") or ""
        if not fam or ALERT_FAMILY.get(alert_field) != fam:
            return []
        inc = self.open.get((msg["vehicle_id"], fam))
        if not inc or inc.merge_seen:
            return []
        first = not inc.corroborated
        inc.corroborated = inc.merge_seen = True
        msg = {**msg, "ts": msg.get("ts") or msg.get("ts_source_b") or msg.get("ts_source_a") or now}
        self._evidence(inc, msg, "merged_context", "Prediction and threshold rule agree (Merge)")
        return self._emit(inc, now, "corroborated (merge)" if first else "merge confirms threshold rule")

    def _on_geofence(self, msg: dict, now: int) -> list[Out]:
        vid = msg["vehicle_id"]
        c = self._ctx(vid)
        zid = msg.get("zone_id", "")
        if msg.get("transition") == "enter":
            c.zones[zid] = msg
        else:
            c.zones.pop(zid, None)
        if msg.get("zone_type") != "no_entry":
            inc = self.open.get((vid, "compliance"))
            if inc and msg.get("transition") == "exit" and (inc.zone or {}).get("zone_id") == zid:
                inc.status, inc.resolved_ts = "resolved", int(msg["ts"])
                self._evidence(inc, msg, "zone_exit", f"Left {msg.get('zone_name')}")
                return self._emit(inc, now, "resolved")
            return []
        zone = next((z for z in geo.zones() if z.id == zid), None)
        classes = (zone.rule.get("vehicle_classes") if zone else None) or ["HGV"]
        if (msg.get("vehicle_class") or c.vclass) not in classes:
            return []
        if msg.get("transition") == "enter" and (zone is None or zone.rule_active(int(msg["ts"]))):
            self.raw_events += 1
            inc, new = self._get_or_open(msg, "compliance", now)
            inc.zone = {k: msg.get(k) for k in ("zone_id", "zone_name", "zone_type")}
            inc.detail = f"HGV entered {msg.get('zone_name')}"
            self._evidence(inc, msg, "zone_enter", inc.detail)
            return self._emit(inc, now, "opened" if new else "updated")
        inc = self.open.get((vid, "compliance"))
        if inc and (inc.zone or {}).get("zone_id") == zid:
            inc.status, inc.resolved_ts = "resolved", int(msg["ts"])
            self._evidence(inc, msg, "zone_exit", f"Left {msg.get('zone_name')}")
            return self._emit(inc, now, "resolved")
        return []

    def tick(self, now: int) -> Iterable[Out]:
        outs: list[Out] = []
        for (vid, fam), inc in list(self.open.items()):
            c = self._ctx(vid)
            self._clock = c.ts or now
            if fam == "driving":
                last = max((t for t, _ in c.safety_events), default=inc.opened_ts)
                if c.ts and c.ts - last > DRIVING_QUIET_RESOLVE_MS:
                    inc.status, inc.resolved_ts = "resolved", c.ts
                    outs += self._emit(inc, now, "resolved: no further events")
            elif fam == "compliance" and inc.zone and inc.zone.get("zone_type") == "school":
                if inc.zone.get("zone_id") not in c.zones and c.ts - inc.updated_ts > 30_000:
                    inc.status, inc.resolved_ts = "resolved", c.ts
                    outs += self._emit(inc, now, "resolved: left zone")
            elif fam in HEALTH_FAMILIES and inc.status == "mitigated" and not any(
                DTC.family(d) == fam for d in c.dtc
            ) and c.ts - inc.updated_ts > 120_000:
                inc.status, inc.resolved_ts = "resolved", c.ts
                outs += self._emit(inc, now, "resolved: cooled down")
        outs.append(Out("incidents", self.kpis(now)))
        return outs

    def kpis(self, now: int) -> dict:
        lt = list(self.lead_times)
        wa = list(self.warn_ahead)
        return {
            "record": "kpi",
            "ts": now,
            "raw_events": self.raw_events,
            "incidents_opened": self.opened,
            "open_now": sum(1 for i in self.open.values() if i.status in ("open", "escalated")),
            "compression_ratio": round(self.raw_events / self.opened, 1) if self.opened else None,
            "median_lead_time_s": round(statistics.median(lt)) if lt else None,
            "median_warning_s": round(statistics.median(wa)) if wa else None,
            "failures_prevented": self.prevented,
            "failures_occurred": self.failures,
            "lead_times_s": [round(x) for x in lt[-20:]],
            "by_family": dict(self.by_family),
            "vehicles_tracked": len(self.vehicles),
        }

    def stats(self) -> dict:
        return {"open": len(self.open), "opened": self.opened, "raw_events": self.raw_events}


_TRACE = TRACE_KEY


def _component(inc: Incident) -> str:
    return {"engine_thermal": "cooling system", "oil": "lubrication system",
            "ev_battery": "HV battery thermal system", "electrical": "charging system"}.get(inc.family, "unknown")
