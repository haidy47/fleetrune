from __future__ import annotations

import json
from pathlib import Path

import pytest

from fleetrune.config import Settings
from fleetrune.syncpipe import build

jsonschema = pytest.importorskip("jsonschema")
SCHEMAS = Path(__file__).resolve().parent.parent / "schemas"
TOPIC_SCHEMA = {
    "vendor": "vendor-frame", "telemetry": "telemetry", "enriched": "telemetry-enriched", "events": "event",
    "safety": "event", "health": "event", "geofence": "geofence-event", "thermal": "threshold-alert",
    "dispatch": "dispatch", "control": "control",
}


def load(name: str) -> dict:
    return json.loads((SCHEMAS / f"{name}.schema.json").read_text())


@pytest.fixture(scope="module")
def log():
    pipe, _ = build(Settings(fleet_size=16, seed=3))
    t = pipe.run(1_764_300_000_000, 20)
    for sc in ("overheat", "compound", "oil_leak", "ev_thermal", "low_energy", "harsh_driver",
               "school_speeding", "no_entry_breach"):
        pipe.publish("control", {"cmd": "scenario", "scenario": sc}, t)
    pipe.run(t, 700)
    return pipe.log


@pytest.mark.parametrize("topic", sorted(TOPIC_SCHEMA))
def test_topic_messages_match_schema(log, topic):
    schema = load(TOPIC_SCHEMA[topic])
    msgs = log[topic]
    assert msgs, f"no messages on {topic}"
    for m in msgs[:2000]:
        jsonschema.validate(m, schema)


def test_incident_and_kpi_records_match_schema(log):
    inc, kpi = load("incident"), load("kpi")
    recs = log["incidents"]
    assert any(r["record"] == "incident" for r in recs) and any(r["record"] == "kpi" for r in recs)
    for r in recs:
        jsonschema.validate(r, inc if r["record"] == "incident" else kpi)
