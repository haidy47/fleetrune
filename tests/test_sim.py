from __future__ import annotations

import json
from pathlib import Path

import pytest

from fleetrune.config import Settings
from fleetrune.sim.stage import SCENARIOS, SimStage

T0 = 1_764_300_000_000


def frames(seed: int, ticks: int = 5) -> list[dict]:
    sim = SimStage(Settings(fleet_size=8, seed=seed))
    out = []
    for i in range(ticks):
        out += [o.value for o in sim.tick(T0 + i * 1000) if o.topic == "vendor"]
    return out


def test_one_frame_per_vehicle_per_tick():
    assert len(frames(1, ticks=5)) == 8 * 5


def test_same_seed_same_frames():
    assert frames(42) == frames(42)


def test_frames_match_vendor_schema():
    jsonschema = pytest.importorskip("jsonschema")
    schema = json.loads((Path(__file__).resolve().parent.parent / "schemas" / "vendor-frame.schema.json").read_text())
    for f in frames(3):
        jsonschema.validate(f, schema)


@pytest.mark.parametrize("scenario", SCENARIOS)
def test_every_scenario_is_acknowledged(scenario):
    sim = SimStage(Settings(fleet_size=12, seed=5))
    for i in range(3):
        list(sim.tick(T0 + i * 1000))
    acks = [o.value for o in sim.handle("control", {"cmd": "scenario", "scenario": scenario}, T0 + 3000)]
    assert acks and acks[0]["cmd"] == "ack" and acks[0]["ok"] is True


def test_unknown_scenario_is_rejected():
    sim = SimStage(Settings(fleet_size=4, seed=5))
    ack = list(sim.handle("control", {"cmd": "scenario", "scenario": "warp_drive"}, T0))[0].value
    assert ack["ok"] is False


def test_compliant_driver_pulls_over_after_notice():
    sim = SimStage(Settings(fleet_size=4, seed=5))
    list(sim.tick(T0))
    vid = sim.fleet[0].vid
    sim.handle("dispatch", {"channel": "driver", "vehicle_id": vid, "action_code": "pull_over"}, T0)
    list(sim.tick(T0 + 16_000))
    assert sim.by_id[vid].hold_until_ms > T0 + 16_000


def test_compliant_ev_driver_stops_to_charge_after_reroute_notice():
    sim = SimStage(Settings(fleet_size=12, seed=5))
    list(sim.tick(T0))
    ack = list(sim.handle("control", {"cmd": "scenario", "scenario": "low_energy"}, T0))[0].value
    v = sim.by_id[ack["vehicle_id"]]
    v.energy_pct = 3.0
    sim.handle("dispatch", {"channel": "driver", "vehicle_id": v.vid, "action_code": "reroute_charge"}, T0)
    t = T0
    for _ in range(59):
        t += 1000
        list(sim.tick(t))
    assert v.dwell_s <= 0 and not v.scenarios["low_energy"].ended
    for _ in range(400):
        t += 1000
        list(sim.tick(t))
    assert v.scenarios["low_energy"].ended, "charging stop ends the fast drain"
    assert v.energy_pct >= 85, f"charged to {v.energy_pct:.0f}%"


def test_vehicle_slows_into_the_route_end_and_still_turns_round():
    sim = SimStage(Settings(fleet_size=4, seed=5))
    list(sim.tick(T0))
    v = sim.fleet[0]
    v.direction, v.s, v.speed, v.dwell_s, v.signal_s = 1, v.r.length - 300, 11.0, 0.0, 0.0
    v.next_signal_s = 1e9
    speeds, t = [], T0
    while v.direction == 1 and t < T0 + 300_000:
        t += 1000
        list(sim.tick(t))
        speeds.append(v.speed)
    assert v.direction == -1, "vehicle never reached the route end"
    steps = [b - a for a, b in zip(speeds, speeds[1:], strict=False)]
    assert min(steps) > -3.0, f"hard stop at the route end: {min(steps):.1f} m/s per s"


@pytest.mark.parametrize("scenario", ["compound", "overheat", "oil_leak", "ev_thermal"])
def test_scenarios_pick_a_vehicle_with_road_ahead(scenario):
    sim = SimStage(Settings(fleet_size=20, seed=9))
    for i in range(5):
        list(sim.tick(T0 + i * 1000))
    ack = list(sim.handle("control", {"cmd": "scenario", "scenario": scenario}, T0 + 5000))[0].value
    assert sim.by_id[ack["vehicle_id"]].remaining_m() >= 6000


@pytest.mark.parametrize("seed", [3, 5, 6, 7, 10, 11])
def test_school_scenario_never_uses_a_heavy_truck(seed):
    sim = SimStage(Settings(fleet_size=30, seed=seed))
    for i in range(3):
        list(sim.tick(T0 + i * 1000))
    ack = list(sim.handle("control", {"cmd": "scenario", "scenario": "school_speeding"}, T0 + 3000))[0].value
    assert sim.by_id[ack["vehicle_id"]].vclass != "HGV"


def test_clear_cancels_pending_stops():
    sim = SimStage(Settings(fleet_size=4, seed=5))
    list(sim.tick(T0))
    vid = sim.fleet[0].vid
    sim.handle("dispatch", {"channel": "driver", "vehicle_id": vid, "action_code": "pull_over"}, T0)
    sim.handle("control", {"cmd": "clear"}, T0 + 1000)
    list(sim.tick(T0 + 16_000))
    assert sim.by_id[vid].hold_until_ms == 0


def test_reel_off_as_text_turns_it_off():
    sim = SimStage(Settings(fleet_size=4, seed=5))
    ack = list(sim.handle("control", {"cmd": "reel", "on": "false"}, T0))[0].value
    assert ack["on"] is False and sim.reel_on is False


def test_school_ack_warns_when_the_rule_is_inactive(monkeypatch):
    sim = SimStage(Settings(fleet_size=12, seed=5))
    list(sim.tick(T0))
    monkeypatch.setenv("SCHOOL_HOURS", "7-8")
    ack = list(sim.handle("control", {"cmd": "scenario", "scenario": "school_speeding"}, T0 + 1000))[0].value
    assert "inactive" in ack.get("note", "")
    monkeypatch.setenv("SCHOOL_HOURS", "0-24")
    ack = list(sim.handle("control", {"cmd": "scenario", "scenario": "school_speeding"}, T0 + 2000))[0].value
    assert "note" not in ack
