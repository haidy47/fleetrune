from __future__ import annotations

import pytest

from fleetrune.config import Settings
from fleetrune.syncpipe import build

T0 = 1_764_300_000_000


def incidents(pipe):
    return [r for r in pipe.log["incidents"] if r.get("record") == "incident"]


def latest(pipe):
    out = {}
    for r in incidents(pipe):
        out[r["incident_id"]] = r
    return out


def inject(pipe, scenario, t, vehicle_id=None):
    pipe.publish("control", {"cmd": "scenario", "scenario": scenario, "vehicle_id": vehicle_id}, t)
    ack = [a for a in pipe.log["control"] if a.get("cmd") == "ack"][-1]
    assert ack["ok"], ack
    return ack["vehicle_id"]


@pytest.fixture
def warm():
    pipe, sim = build(Settings(fleet_size=16, seed=11))
    t = pipe.run(T0, 30)
    return pipe, sim, t


def test_overheat_is_predicted_driver_pulls_over_and_failure_is_prevented(warm):
    pipe, sim, t = warm
    vid = inject(pipe, "overheat", t)
    pipe.run(t, 600)
    mine = [r for r in incidents(pipe) if r["vehicle_id"] == vid and r["family"] == "engine_thermal"]
    assert mine, "overheat should open an engine_thermal incident"
    first = mine[0]
    assert first["change"] == "opened" and first["ttt_s"] and first["ttt_s"] > 60
    assert any(r["status"] in ("mitigated", "resolved") for r in mine)
    assert not any(e["type"] == "dtc_raised" for r in mine for e in r["evidence"])
    drv = [d for d in pipe.log["dispatch"] if d["vehicle_id"] == vid and d["channel"] == "driver"]
    assert drv and drv[0]["action_code"] == "pull_over"
    wo = [d for d in pipe.log["dispatch"] if d["vehicle_id"] == vid and d["channel"] == "maintenance"]
    assert wo and wo[0]["work_order"]["wo_id"].startswith("WO-")
    kpi = [k for k in pipe.log["incidents"] if k.get("record") == "kpi"][-1]
    assert kpi["failures_prevented"] >= 1


def test_compound_escalates_and_measures_lead_time(warm):
    pipe, sim, t = warm
    vid = inject(pipe, "compound", t)
    pipe.run(t, 900)
    mine = [r for r in incidents(pipe) if r["vehicle_id"] == vid and r["family"] == "engine_thermal"]
    assert any(r["status"] == "escalated" and r["severity"] == "critical" for r in mine)
    final = mine[-1]
    assert final["lead_time_s"] and final["lead_time_s"] >= 60, "warning must precede the fault code"
    assert any(e["type"] == "notice_ignored" for e in final["evidence"])


@pytest.mark.parametrize("scenario,family", [
    ("oil_leak", "oil"), ("ev_thermal", "ev_battery"), ("low_energy", "energy"),
    ("school_speeding", "compliance"), ("no_entry_breach", "compliance"),
])
def test_each_scenario_opens_the_right_incident(warm, scenario, family):
    pipe, sim, t = warm
    vid = inject(pipe, scenario, t)
    pipe.run(t, 600)
    fams = {r["family"] for r in incidents(pipe) if r["vehicle_id"] == vid}
    assert family in fams, f"{scenario} -> {fams}"


def test_harsh_driver_pattern_not_single_events(warm):
    pipe, sim, t = warm
    vid = inject(pipe, "harsh_driver", t)
    pipe.run(t, 600)
    raw = [e for e in pipe.log["safety"] if e["vehicle_id"] == vid]
    drv = [r for r in incidents(pipe) if r["vehicle_id"] == vid and r["family"] == "driving"]
    assert len(raw) >= 3
    assert drv and drv[0]["raw_event_count"] >= 3
    assert len({r["incident_id"] for r in drv}) <= max(1, len(raw) // 3)


def test_quiet_fleet_raises_no_health_incidents():
    pipe, _ = build(Settings(fleet_size=16, seed=5))
    pipe.run(T0, 900)
    health = [r for r in incidents(pipe) if r["family"] in ("engine_thermal", "oil", "ev_battery")]
    assert health == [], "false positives on a healthy fleet"


def test_incident_ids_are_stable_and_versions_increase(warm):
    pipe, sim, t = warm
    inject(pipe, "overheat", t)
    pipe.run(t, 400)
    by_id = {}
    for r in incidents(pipe):
        by_id.setdefault(r["incident_id"], []).append(r["version"])
    assert by_id
    for versions in by_id.values():
        assert versions == sorted(versions) and len(set(versions)) == len(versions)


def test_trace_shows_every_custom_stage(warm):
    pipe, sim, t = warm
    inject(pipe, "overheat", t)
    pipe.run(t, 400)
    rec = next(r for r in incidents(pipe) if r["family"] == "engine_thermal")
    stages = [h["s"] for h in rec["_trace"]]
    assert stages[0] == "fr-sim" and stages[-1] == "fr-incidents"
    assert "fr-enricher" in stages


def test_compression_kpi(warm):
    pipe, sim, t = warm
    for sc in ("overheat", "harsh_driver", "school_speeding"):
        inject(pipe, sc, t)
    pipe.run(t, 600)
    kpi = [k for k in pipe.log["incidents"] if k.get("record") == "kpi"][-1]
    assert kpi["incidents_opened"] >= 3
    assert kpi["raw_events"] > kpi["incidents_opened"]


def test_merge_corroboration_is_visible_even_after_the_threshold_rule(warm):
    pipe, sim, t = warm
    vid = inject(pipe, "compound", t)
    pipe.run(t, 900)
    assert pipe.log["context"], "fr-merge should have joined prediction + threshold alert"
    final = [r for r in incidents(pipe) if r["vehicle_id"] == vid and r["family"] == "engine_thermal"][-1]
    kinds = [e["type"] for e in final["evidence"]]
    assert final["corroborated"] and "threshold_alert" in kinds
    assert kinds.count("merged_context") == 1
    merged = next(e for e in final["evidence"] if e["type"] == "merged_context")
    assert "fr-merge" in merged["via"]
    assert merged["ts"], "the merge line needs a time on the card"


@pytest.mark.parametrize("seed", [8, 11, 14])
def test_one_oil_leak_is_one_incident_and_counted_once(seed):
    pipe, sim = build(Settings(fleet_size=16, seed=seed, time_scale=2.0))
    t = pipe.run(T0, 30)
    vid = inject(pipe, "oil_leak", t)
    pipe.run(t, 900)
    oil = {r["incident_id"] for r in incidents(pipe) if r["vehicle_id"] == vid and r["family"] == "oil"}
    assert len(oil) == 1, f"one leak opened {len(oil)} incidents"
    wos = {d["work_order"]["wo_id"] for d in pipe.log["dispatch"]
           if d["vehicle_id"] == vid and d["channel"] == "maintenance"}
    assert len(wos) == 1
    kpi = [k for k in pipe.log["incidents"] if k.get("record") == "kpi"][-1]
    assert kpi["failures_prevented"] + kpi["failures_occurred"] <= len(
        {r["incident_id"] for r in incidents(pipe) if r["family"] in ("engine_thermal", "oil", "ev_battery")})


@pytest.mark.parametrize("seed", [8, 11, 14])
def test_ev_range_risk_resolves_once_the_van_has_charged(seed):
    pipe, sim = build(Settings(fleet_size=16, seed=seed, time_scale=2.0))
    t = pipe.run(T0, 30)
    vid = inject(pipe, "low_energy", t)
    pipe.run(t, 900)
    mine = [r for r in incidents(pipe) if r["vehicle_id"] == vid and r["family"] == "energy"]
    assert mine, "low_energy should open an energy incident"
    assert len({r["incident_id"] for r in mine}) == 1
    final = mine[-1]
    assert final["status"] == "resolved", final["status"]
    assert final["evidence"][-1]["type"] == "charged"
    assert any(d["vehicle_id"] == vid and d.get("action_code") == "reroute_charge" for d in pipe.log["dispatch"])


def test_quiet_fleet_has_no_harsh_braking_at_route_ends():
    pipe, _ = build(Settings(fleet_size=30, seed=7, time_scale=2.0))
    pipe.run(T0, 2400)
    hb = [e for e in pipe.log["safety"] if e["type"] == "harsh_brake"]
    assert hb == [], [e["detail"] for e in hb][:5]
    drv = [r for r in incidents(pipe) if r["family"] == "driving"]
    assert drv == []


def test_compound_driver_is_finally_stopped_by_engine_protection():
    pipe, sim = build(Settings(fleet_size=16, seed=11, time_scale=2.0))
    t = pipe.run(T0, 30)
    vid = inject(pipe, "compound", t)
    pipe.run(t, 1500)
    mine = [r for r in incidents(pipe) if r["vehicle_id"] == vid and r["family"] == "engine_thermal"]
    assert any(r["status"] == "escalated" for r in mine)
    assert mine[-1]["status"] == "resolved", mine[-1]["status"]
    assert sim.by_id[vid].complies and sim.by_id[vid].coolant_c < 100


def test_no_entry_truck_returns_to_its_own_route():
    pipe, sim = build(Settings(fleet_size=8, seed=11, time_scale=2.0))
    t = pipe.run(T0, 30)
    home = {v.vid: v.route_id for v in sim.fleet}
    vid = inject(pipe, "no_entry_breach", t)
    assert sim.by_id[vid].route_id != home[vid]
    pipe.run(t, 7200)
    assert sim.by_id[vid].route_id == home[vid]


def test_zone_transitions_are_not_counted_as_alerts():
    pipe, _ = build(Settings(fleet_size=30, seed=7, time_scale=2.0))
    pipe.run(T0, 600)
    kpi = [k for k in pipe.log["incidents"] if k.get("record") == "kpi"][-1]
    assert pipe.log["geofence"], "fleet should cross some zones"
    assert kpi["raw_events"] == 0


def test_driving_detail_counts_only_the_last_10_minutes(warm):
    pipe, sim, t = warm
    vid = inject(pipe, "harsh_driver", t)
    pipe.run(t, 900)
    last = [r for r in incidents(pipe) if r["vehicle_id"] == vid and r["family"] == "driving"][-1]
    n = int(last["detail"].split()[0])
    ev = [e for e in pipe.log["safety"] if e["vehicle_id"] == vid]
    last_ts = max(e["ts"] for e in ev)
    assert n == sum(1 for e in ev if last_ts - e["ts"] <= 10 * 60_000)


def test_work_order_is_sent_once_per_priority():
    pipe, sim = build(Settings(fleet_size=50, seed=3, time_scale=2.0))
    t = pipe.run(T0, 30)
    for sc in ("compound", "oil_leak", "overheat", "ev_thermal"):
        inject(pipe, sc, t)
        t = pipe.run(t, 5)
    pipe.run(t, 900)
    seen = {}
    for d in pipe.log["dispatch"]:
        if d["channel"] == "maintenance":
            key = (d["incident_id"], d["work_order"]["priority"])
            assert key not in seen, f"duplicate work order {key}"
            seen[key] = d
    assert seen


def test_resolved_energy_card_does_not_ask_to_reroute():
    from fleetrune.incidents.playbook import action

    text = action("energy", 2, {"vehicle_id": "V1", "detail": "Charged to 31%", "status": "resolved"})
    assert "Back in service" in text["ops"] and "Re-route" not in text["ops"] and text["driver"] == ""
