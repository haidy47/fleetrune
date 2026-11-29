from __future__ import annotations

from fleetrune.dash.app import DashState


def test_snapshot_lists_dispatch_and_acks_in_time_order_after_a_replay():
    st = DashState()
    for ts in (3000, 1000, 2000):
        st.on_message("dispatch", {"dispatch_id": f"d{ts}", "incident_id": "i", "channel": "ops", "ts": ts}, ts)
        st.on_message("control", {"cmd": "ack", "ok": True, "scenario": "overheat", "ts": ts}, ts)
    snap = st.snapshot()
    assert [d["ts"] for d in snap["dispatch"]] == [1000, 2000, 3000]
    assert [a["ts"] for a in snap["acks"]] == [1000, 2000, 3000]


def test_a_bad_message_does_not_stall_the_dashboard_feed():
    import threading
    import time

    from fleetrune.bus import MemoryBus
    from fleetrune.config import Settings
    from fleetrune.dash.app import _consume

    s = Settings(prefix="zoon_")
    bus = MemoryBus()
    st = DashState()
    bus.produce(s.topic("enriched"), "k", {"ts": 1})
    bus.produce(s.topic("enriched"), "V1", {"vehicle_id": "V1", "ts": 2, "lat": 12.9, "lon": 77.6})
    stop = threading.Event()
    th = threading.Thread(target=_consume, args=(s, bus, st, stop, ("enriched",), "t", "earliest"), daemon=True)
    th.start()
    time.sleep(1.5)
    stop.set()
    th.join(timeout=3)
    assert "V1" in st.vehicles


def test_scenario_api_rejects_bad_requests(monkeypatch):
    from fastapi.testclient import TestClient

    from fleetrune.bus import MemoryBus
    from fleetrune.config import Settings
    from fleetrune.dash.app import create_app

    monkeypatch.setenv("CONTROL_TOKEN", "t0k")
    monkeypatch.setenv("CONTROL_MIN_GAP_S", "0")
    c = TestClient(create_app(Settings(prefix="zoon_"), MemoryBus(), DashState()))
    h = {"X-Control-Token": "t0k"}
    assert c.post("/api/scenario", json={"cmd": "clear"}).status_code == 401
    assert c.post("/api/scenario", json={"cmd": "clear"}, headers={"X-Control-Token": "nope"}).status_code == 401
    assert c.post("/api/scenario", content=b"not json", headers=h).status_code == 400
    assert c.post("/api/scenario", json=["clear"], headers=h).status_code == 400
    assert c.post("/api/scenario", json={"cmd": "scenario", "scenario": "overheat", "vehicle_id": 7},
                  headers=h).status_code == 400
    assert c.post("/api/scenario", json={"cmd": "reel", "on": "false"}, headers=h).status_code == 400
    assert c.post("/api/scenario", json={"cmd": "reel", "on": False}, headers=h).status_code == 200


def _enriched(vid, ts, **kw):
    msg = {"vehicle_id": vid, "ts": ts, "lat": 12.97, "lon": 77.59, "powertrain": "ICE", "coolant_c": 90.0,
           "health_score": 95, "driver_score": 98, "speed_kmh": 40}
    msg.update(kw)
    return msg


def test_vehicle_history_is_sampled_every_ten_seconds():
    st = DashState()
    for k in range(0, 31_000, 1000):
        st.on_message("enriched", _enriched("V1", 1_000_000 + k, coolant_c=90 + k / 1000), 1_000_000 + k)
    hist = list(st.history["V1"])
    assert [h["ts"] - 1_000_000 for h in hist] == [0, 10_000, 20_000, 30_000]
    assert hist[-1]["coolant_c"] == 120.0


def test_vehicle_profile_lists_only_that_vehicles_incidents_and_404s_unknown():
    from fastapi.testclient import TestClient

    from fleetrune.bus import MemoryBus
    from fleetrune.config import Settings
    from fleetrune.dash.app import create_app

    st = DashState()
    st.on_message("enriched", _enriched("V1", 5000), 5000)
    st.on_message("enriched", _enriched("V2", 5000), 5000)
    for iid, vid, opened in (("a", "V1", 1000), ("b", "V2", 2000), ("c", "V1", 3000)):
        st.on_message("incidents", {"record": "incident", "incident_id": iid, "vehicle_id": vid, "version": 1,
                                    "family": "oil", "status": "resolved", "opened_ts": opened,
                                    "updated_ts": opened}, opened)
    st.on_message("dispatch", {"dispatch_id": "d1", "vehicle_id": "V1", "channel": "driver", "ts": 1500}, 1500)
    c = TestClient(create_app(Settings(prefix="zoon_"), MemoryBus(), st))
    body = c.get("/api/vehicle/V1").json()
    assert [i["incident_id"] for i in body["incidents"]] == ["c", "a"]
    assert [d["dispatch_id"] for d in body["dispatch"]] == ["d1"]
    assert body["summary"]["by_family"] == {"oil": 2}
    assert body["service_bay"] is not None
    assert len(body["history"]) == 1
    assert c.get("/api/vehicle/NOPE").status_code == 404


def test_pipeline_stats_come_from_message_traces():
    st = DashState()
    trace = [{"s": "fr-sim", "out": 1000}, {"s": "fr-normalise", "in": 1010, "out": 1012},
             {"s": "fr-enricher", "in": 1020, "out": 1025}]
    st.on_message("enriched", _enriched("V1", 1000, _trace=trace), 1040)
    view = {p["stage"]: p for p in st.pipeline()}
    assert list(view) == ["fr-sim", "fr-normalise", "fr-enricher", "fr-router", "fr-thermal", "fr-geofence",
                          "fr-merge", "fr-incidents", "fr-dash"]
    assert view["fr-normalise"]["p50_proc_ms"] == 2
    assert view["fr-normalise"]["p50_transit_ms"] == 10
    assert view["fr-enricher"]["p50_transit_ms"] == 8
    assert view["fr-dash"]["p50_transit_ms"] == 15
    assert view["fr-merge"]["last_seen_ms"] is None


def _client(st, monkeypatch, token=None):
    from fastapi.testclient import TestClient

    from fleetrune.bus import MemoryBus
    from fleetrune.config import Settings
    from fleetrune.dash.app import create_app

    if token:
        monkeypatch.setenv("CONTROL_TOKEN", token)
    else:
        monkeypatch.delenv("CONTROL_TOKEN", raising=False)
    s = Settings(prefix="zoon_")
    bus = MemoryBus()
    return TestClient(create_app(s, bus, st)), bus, s


def _incident(st, iid="i1", vid="V1", family="driving", ts=1000):
    st.on_message("incidents", {"record": "incident", "incident_id": iid, "vehicle_id": vid, "version": 1,
                                "family": family, "status": "open", "opened_ts": ts, "updated_ts": ts}, ts)


def test_assign_validates_and_round_trips_into_the_dispatch_log(monkeypatch):
    import json

    st = DashState()
    _incident(st)
    c, bus, s = _client(st, monkeypatch, token="t0k")
    assert c.post("/api/incident/i1/assign", json={"name": "Asha"}).status_code == 401
    h = {"X-Control-Token": "t0k"}
    assert c.post("/api/incident/nope/assign", json={"name": "Asha"}, headers=h).status_code == 404
    assert c.post("/api/incident/i1/assign", json={"name": ""}, headers=h).status_code == 400
    assert c.post("/api/incident/i1/assign", json={"name": "Asha", "kind": "nuke"}, headers=h).status_code == 400
    assert c.post("/api/incident/i1/assign", json={"name": "x" * 41}, headers=h).status_code == 400
    r = c.post("/api/incident/i1/assign", json={"name": "Asha", "note": "calling driver"}, headers=h)
    assert r.status_code == 200
    consumer = bus.consumer([s.topic("dispatch")], "g", reset="earliest")
    rec = consumer.poll(1.0)
    msg = json.loads(rec.value)
    assert s.channel(rec.topic, msg, ("dispatch",)) == "dispatch"
    st.on_message("dispatch", msg, 2000)
    d = st.snapshot()["dispatch"][-1]
    assert (d["kind"], d["assignee"], d["note"], d["incident_id"]) == ("take", "Asha", "calling driver", "i1")


def test_driver_profile_and_replay(monkeypatch):
    st = DashState()
    st.on_message("enriched", _enriched("V1", 5000, driver_id="DRV-1"), 5000)
    _incident(st, "i1", "V1", "driving")
    _incident(st, "i2", "V1", "oil", 2000)
    c, _, _ = _client(st, monkeypatch)
    body = c.get("/api/driver/DRV-1").json()
    assert body["vehicle"]["vehicle_id"] == "V1"
    assert [i["incident_id"] for i in body["driving"]] == ["i1"]
    assert c.get("/api/driver/NOPE").status_code == 404
    rp = c.get("/api/replay").json()
    assert rp["vehicles"]["V1"][0][:3] == [5000, 12.97, 77.59]
    assert {i["incident_id"] for i in rp["incidents"]} == {"i1", "i2"}


def test_trend_is_sampled_every_fifteen_seconds():
    st = DashState()
    for k in range(0, 46_000, 1000):
        st.on_message("enriched", _enriched("V1", k), 100_000 + k)
    assert [p["ts"] - 100_000 for p in st.trend] == [0, 15_000, 30_000, 45_000]
    assert st.trend[-1]["avg_health"] == 95
    assert st.delta(0)["trend"] == [st.trend[-1]]
