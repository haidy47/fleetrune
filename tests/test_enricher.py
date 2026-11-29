from conftest import T0, frame

from fleetrune.enricher.stage import EnricherStage


def run(stage, frames):
    outs = []
    for f in frames:
        outs += list(stage.handle("telemetry", f, f["ts"]))
    return outs


def events(outs, etype=None):
    return [o.value for o in outs if o.topic == "events" and (etype is None or o.value["type"] == etype)]


def test_every_frame_is_enriched():
    st = EnricherStage()
    outs = run(st, [frame(ts=T0 + i * 1000) for i in range(5)])
    enriched = [o.value for o in outs if o.topic == "enriched"]
    assert len(enriched) == 5
    for k in ("accel_mps2", "driver_score", "health_score", "forecast_ttt_s", "range_km"):
        assert k in enriched[-1]


def test_harsh_brake_detected_and_scored():
    st = EnricherStage()
    outs = run(st, [frame(ts=T0, speed_kmh=50), frame(ts=T0 + 1000, speed_kmh=30)])
    ev = events(outs, "harsh_brake")
    assert len(ev) == 1 and ev[0]["kind"] == "safety"
    assert [o.value for o in outs if o.topic == "enriched"][-1]["driver_score"] < 100


def test_duplicate_and_out_of_order_frames_are_ignored():
    st = EnricherStage()
    outs = run(st, [frame(ts=T0 + 1000), frame(ts=T0 + 1000), frame(ts=T0)])
    assert len([o for o in outs if o.topic == "enriched"]) == 1


def test_dtc_raise_and_clear_events():
    st = EnricherStage()
    outs = run(st, [frame(ts=T0), frame(ts=T0 + 1000, dtc="P0217"), frame(ts=T0 + 2000, dtc="")])
    raised, cleared = events(outs, "dtc_raised"), events(outs, "dtc_cleared")
    assert raised[0]["dtc_code"] == "P0217" and raised[0]["family"] == "engine_thermal"
    assert cleared and cleared[0]["dtc_code"] == "P0217"


def test_coolant_ramp_triggers_predictive_warning_before_threshold():
    st = EnricherStage()
    frames = [frame(ts=T0 + i * 1000, coolant_c=95 + 0.05 * i) for i in range(120)]
    warn = events(run(st, frames), "predictive_warning")
    assert warn, "expected a predictive warning"
    first = warn[0]
    assert first["signal"] == "coolant_c" and first["expected_dtc"] == "P0217"
    assert first["value"] < 110
    assert 0 < first["forecast"]["ttt_s"] <= 15 * 60
    ts = [w["ts"] for w in warn]
    assert all(b - a >= 30_000 for a, b in zip(ts, ts[1:], strict=False))


def test_normal_operation_is_quiet():
    st = EnricherStage()
    frames = [frame(ts=T0 + i * 1000, coolant_c=90 + (i % 3) * 0.1) for i in range(300)]
    assert not events(run(st, frames), "predictive_warning")


def test_ev_low_energy():
    st = EnricherStage()
    outs = run(st, [frame(vid="ZN-EVN-001", ts=T0, powertrain="EV", vehicle_class="LCV", energy_pct=15,
                          pack_c=33, oil_bar=0, rpm=3000)])
    ev = events(outs, "low_energy")
    assert ev and ev[0]["range_km"] < 40
