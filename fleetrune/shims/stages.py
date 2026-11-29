from __future__ import annotations

from collections.abc import Iterable
from dataclasses import dataclass, field

from .. import dtc as DTC
from .. import geo
from ..contracts import normalise, stable_id
from ..runtime import Out, Stage


class NormaliseStage(Stage):
    """Data Utility equivalent: rename vendor fields to the canonical schema, add constants."""

    name = "fr-normalise"
    inputs = ("vendor",)

    def handle(self, topic: str, msg: dict, now: int) -> Iterable[Out]:  # noqa: ARG002
        if "devId" not in msg:
            raise ValueError("not a vendor frame (devId missing)")
        out = normalise(msg)
        return [Out("telemetry", out, key=out["vehicle_id"])]


class GeofenceStage(Stage):
    """Geofence equivalent: zone enter/exit transitions per vehicle."""

    name = "fr-geofence"
    inputs = ("enriched",)

    def __init__(self) -> None:
        self.inside: dict[str, set[str]] = {}

    def handle(self, topic: str, msg: dict, now: int) -> Iterable[Out]:  # noqa: ARG002
        vid = msg["vehicle_id"]
        lat, lon = float(msg["lat"]), float(msg["lon"])
        current = {z.id: z for z in geo.zones_at(lat, lon)}
        before = self.inside.get(vid, set())
        outs = []
        for zid in sorted(current.keys() - before):
            outs.append(self._evt(msg, current[zid], "enter"))
        for zid in sorted(before - current.keys()):
            z = next((z for z in geo.zones() if z.id == zid), None)
            if z:
                outs.append(self._evt(msg, z, "exit"))
        self.inside[vid] = set(current)
        return outs

    @staticmethod
    def _evt(msg: dict, z: geo.Zone, transition: str) -> Out:
        vid = msg["vehicle_id"]
        return Out("geofence", {
            "event_id": stable_id(vid, z.id, transition, msg["ts"]),
            "type": "geofence",
            "kind": "compliance",
            "transition": transition,
            "zone_id": z.id,
            "zone_name": z.name,
            "zone_type": z.type,
            "vehicle_id": vid,
            "driver_id": msg.get("driver_id"),
            "vehicle_class": msg.get("vehicle_class"),
            "powertrain": msg.get("powertrain"),
            "ts": msg["ts"],
            "lat": msg["lat"],
            "lon": msg["lon"],
            "speed_kmh": msg.get("speed_kmh"),
        }, key=vid)


class RouterStage(Stage):
    """Split Utility equivalent (First Match Only): kind == safety -> events.safety,
    kind == health -> events.health. Anything else is dropped, exactly like an
    unmatched Split profile."""

    name = "fr-router"
    inputs = ("events",)
    ROUTES = (("kind", "safety", "safety"), ("kind", "health", "health"))

    def handle(self, topic: str, msg: dict, now: int) -> Iterable[Out]:  # noqa: ARG002
        for fld, value, dest in self.ROUTES:
            if msg.get(fld) == value:
                return [Out(dest, msg, key=msg.get("vehicle_id"))]
        return ()


_SIGNAL_FAMILY = {"coolant_c": "engine_thermal", "pack_c": "ev_battery", "oil_bar": "oil"}


def _family(msg: dict) -> str | None:
    for k in ("signal", "field"):
        if msg.get(k) in _SIGNAL_FAMILY:
            return _SIGNAL_FAMILY[msg[k]]
    if msg.get("dtc_code"):
        return DTC.family(msg["dtc_code"]) or None
    return msg.get("family")

@dataclass
class _Rule:
    name: str
    field: str
    threshold: float
    duration_ms: int


@dataclass
class _Episode:
    since: int | None = None
    fired: bool = False


class ThermalAlertStage(Stage):
    """Alerts Utility equivalent: Group By vehicle_id; fire once when a rule holds for the
    whole Duration; re-arm when the condition clears."""

    name = "fr-thermal"
    inputs = ("enriched",)
    RULES = (
        _Rule("coolant_c > 105 for 30s", "coolant_c", 105.0, 30_000),
        _Rule("pack_c > 52 for 30s", "pack_c", 52.0, 30_000),
    )

    def __init__(self) -> None:
        self.ep: dict[tuple[str, str], _Episode] = {}

    def handle(self, topic: str, msg: dict, now: int) -> Iterable[Out]:  # noqa: ARG002
        vid = msg["vehicle_id"]
        ts = int(msg["ts"])
        outs = []
        for r in self.RULES:
            v = msg.get(r.field)
            if v is None:
                continue
            ep = self.ep.setdefault((vid, r.name), _Episode())
            if float(v) > r.threshold:
                ep.since = ep.since or ts
                if not ep.fired and ts - ep.since >= r.duration_ms:
                    ep.fired = True
                    outs.append(Out("thermal", {
                        "alert_id": stable_id(vid, r.name, ep.since),
                        "type": "threshold_alert",
                        "rule": r.name,
                        "field": r.field,
                        "value": v,
                        "threshold": r.threshold,
                        "vehicle_id": vid,
                        "ts": ts,
                        "since_ts": ep.since,
                    }, key=vid))
            else:
                ep.since, ep.fired = None, False
        return outs


@dataclass
class _Pending:
    ts: int
    msg: dict


@dataclass
class MergeState:
    health: dict[str, list[_Pending]] = field(default_factory=dict)
    alerts: dict[str, list[_Pending]] = field(default_factory=dict)


class MergeStage(Stage):
    """Merge Utility equivalent: Stream A = events.health, Stream B = alerts.thermal,
    Join Key A = Join Key B = vehicle_id, Maximum Grace Period = 10 min,
    Timeout Strategy = Drop unmatched, Key collision = Append source suffixes."""

    name = "fr-merge"
    inputs = ("health", "thermal")
    GRACE_MS = 10 * 60_000

    def __init__(self) -> None:
        self.s = MergeState()

    def _gc(self, now_ts: int) -> None:
        for book in (self.s.health, self.s.alerts):
            for k in list(book):
                book[k] = [p for p in book[k] if now_ts - p.ts <= self.GRACE_MS]
                if not book[k]:
                    del book[k]

    @staticmethod
    def _merge(a: dict, b: dict) -> dict:
        out = {}
        for k, v in a.items():
            if k == "_trace":
                continue
            out[f"{k}_source_a" if k in b and b[k] != v else k] = v
        for k, v in b.items():
            if k == "_trace":
                continue
            out[f"{k}_source_b" if k in a and a[k] != v else k] = v
        out["_trace"] = a.get("_trace", [])
        out["corroborated"] = True
        return out

    def handle(self, topic: str, msg: dict, now: int) -> Iterable[Out]:  # noqa: ARG002
        vid = msg["vehicle_id"]
        ts = int(msg["ts"])
        self._gc(ts)
        if topic == "health":
            if msg.get("type") not in ("predictive_warning", "dtc_raised"):
                return ()
            alerts = [p for p in self.s.alerts.get(vid, []) if _family(p.msg) == _family(msg)]
            if alerts:
                return [Out("context", self._merge(msg, alerts[-1].msg), key=vid)]
            self.s.health.setdefault(vid, []).append(_Pending(ts, msg))
            return ()
        pend = self.s.health.get(vid, [])
        match = [p for p in pend if _family(p.msg) == _family(msg)]
        self.s.health[vid] = [p for p in pend if p not in match]
        if not self.s.health[vid]:
            del self.s.health[vid]
        self.s.alerts.setdefault(vid, []).append(_Pending(ts, msg))
        return [Out("context", self._merge(p.msg, msg), key=vid) for p in match[-1:]]
