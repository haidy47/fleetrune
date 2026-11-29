from conftest import T0, frame

from fleetrune import geo
from fleetrune.contracts import VENDOR_TO_CANONICAL, normalise
from fleetrune.shims.stages import GeofenceStage, MergeStage, NormaliseStage, RouterStage, ThermalAlertStage


def test_normalise_maps_every_vendor_field():
    vendor = {k: i for i, k in enumerate(VENDOR_TO_CANONICAL)}
    out = normalise(vendor)
    assert set(VENDOR_TO_CANONICAL.values()) <= set(out)
    assert out["schema_version"] == 1 and out["source"] == "fr-sim"


def test_normalise_rejects_non_vendor_frames():
    import pytest

    with pytest.raises(ValueError):
        list(NormaliseStage().handle("vendor", {"foo": 1}, T0))


def test_router_first_match():
    r = RouterStage()
    assert [o.topic for o in r.handle("events", {"kind": "safety"}, T0)] == ["safety"]
    assert [o.topic for o in r.handle("events", {"kind": "health"}, T0)] == ["health"]
    assert list(r.handle("events", {"kind": "other"}, T0)) == []


def test_geofence_enter_and_exit():
    school = next(z for z in geo.zones() if z.type == "school")
    g = GeofenceStage()
    inside = list(g.handle("enriched", frame(ts=T0, lat=school.center[0], lon=school.center[1]), T0))
    assert any(o.value["transition"] == "enter" and o.value["zone_id"] == school.id for o in inside)
    outside = list(g.handle("enriched", frame(ts=T0 + 1000, lat=13.5, lon=78.5), T0))
    assert any(o.value["transition"] == "exit" and o.value["zone_id"] == school.id for o in outside)


def test_cbd_polygon_contains_centre():
    z = next(z for z in geo.zones() if z.type == "no_entry")
    assert z.contains(12.97, 77.59) and not z.contains(13.10, 77.59)


def test_thermal_alert_needs_full_duration_and_rearms():
    a = ThermalAlertStage()
    outs = []
    for i in range(40):
        outs += list(a.handle("enriched", frame(ts=T0 + i * 1000, coolant_c=106), T0))
    assert len(outs) == 1  # fired once after 30 s
    a.handle("enriched", frame(ts=T0 + 41_000, coolant_c=99), T0)
    outs = []
    for i in range(31):
        outs += list(a.handle("enriched", frame(ts=T0 + 42_000 + i * 1000, coolant_c=107), T0))
    assert len(outs) == 1  # re-armed after the condition cleared


def test_merge_joins_on_vehicle_within_grace():
    m = MergeStage()
    health = {"vehicle_id": "V1", "ts": T0, "type": "predictive_warning", "signal": "coolant_c", "value": 101}
    assert list(m.handle("health", health, T0)) == []
    alert = {"vehicle_id": "V1", "ts": T0 + 60_000, "type": "threshold_alert", "field": "coolant_c", "value": 106}
    out = list(m.handle("thermal", alert, T0))
    assert len(out) == 1 and out[0].value["corroborated"] is True
    assert out[0].value["value_source_a"] == 101 and out[0].value["value_source_b"] == 106


def test_merge_drops_unmatched_after_grace():
    m = MergeStage()
    m.handle("health", {"vehicle_id": "V1", "ts": T0, "type": "dtc_raised"}, T0)
    late = {"vehicle_id": "V1", "ts": T0 + 11 * 60_000, "type": "threshold_alert", "field": "coolant_c"}
    assert list(m.handle("thermal", late, T0)) == []


def test_merge_only_pairs_alerts_of_the_same_family():
    m = MergeStage()
    alert = {"vehicle_id": "V1", "ts": T0, "type": "threshold_alert", "field": "coolant_c"}
    assert list(m.handle("thermal", alert, T0)) == []
    oil = {"vehicle_id": "V1", "ts": T0 + 1000, "type": "predictive_warning", "signal": "oil_bar", "family": "oil"}
    assert list(m.handle("health", oil, T0 + 1000)) == []
    hot = {"vehicle_id": "V1", "ts": T0 + 2000, "type": "predictive_warning", "signal": "coolant_c",
           "family": "engine_thermal"}
    out = list(m.handle("health", hot, T0 + 2000))
    assert len(out) == 1 and out[0].value["signal"] == "coolant_c"
    pack = {"vehicle_id": "V1", "ts": T0 + 3000, "type": "threshold_alert", "field": "pack_c"}
    assert list(m.handle("thermal", pack, T0 + 3000)) == []


def test_school_hours_can_be_overridden(monkeypatch):
    school = next(z for z in geo.zones() if z.type == "school")
    night = 1_764_342_000_000
    monkeypatch.delenv("SCHOOL_HOURS", raising=False)
    assert school.rule_active(night) is False
    monkeypatch.setenv("SCHOOL_HOURS", "0-24")
    assert school.rule_active(night) is True
    monkeypatch.setenv("SCHOOL_HOURS", "nonsense")
    assert school.rule_active(night) is False
