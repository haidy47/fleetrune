from __future__ import annotations

import threading
import time

from fleetpulse.bus import MemoryBus
from fleetpulse.config import Settings
from fleetpulse.runtime import Out, Runner, Stage


class Echo(Stage):
    name = "echo"
    inputs = ("telemetry",)

    def handle(self, topic, msg, now):
        if msg.get("boom"):
            raise ValueError("bad payload")
        return [Out("enriched", {**msg, "seen": True}, key=msg.get("vehicle_id"))]


def _run(stage, bus, settings, seconds=0.6):
    stop = threading.Event()
    th = threading.Thread(target=Runner(stage, settings, bus=bus, stop=stop).run, daemon=True)
    th.start()
    time.sleep(seconds)
    stop.set()
    th.join(timeout=3)


def test_dlq_receives_undecodable_and_invalid_messages():
    s = Settings(prefix="zoon")
    bus = MemoryBus()
    bus.produce_raw("zoon.telemetry", "k", b"{not json")
    bus.produce("zoon.telemetry", "k", {"boom": True})
    bus.produce("zoon.telemetry", "k", {"vehicle_id": "V1"})
    _run(Echo(), bus, s)
    dlq = [m for m in bus.messages("zoon.ops") if m.get("_ch") == "dlq"]
    assert len(dlq) == 2
    assert {d["reason"].split(":")[0] for d in dlq} == {"undecodable", "invalid"}
    out = bus.messages("zoon.telemetry.enriched")
    assert len(out) == 1 and out[0]["seen"] is True


def test_trace_hops_are_appended():
    s = Settings(prefix="zoon")
    bus = MemoryBus()
    bus.produce("zoon.telemetry", "k", {"vehicle_id": "V1", "_trace": [{"s": "fp-sim", "out": 1}]})
    _run(Echo(), bus, s)
    trace = bus.messages("zoon.telemetry.enriched")[0]["_trace"]
    assert [h["s"] for h in trace] == ["fp-sim", "echo"]
    assert trace[-1]["out"] >= trace[-1]["in"]


def test_every_topic_and_group_uses_the_team_prefix():
    from fleetpulse.config import TOPICS

    s = Settings(prefix="zoon")
    assert all(s.topic(t).startswith("zoon.") for t in TOPICS)
    assert s.group("fp-enricher") == "zoon.cg.fp-enricher"


def test_settings_never_print_secrets():
    s = Settings(password="hunter2")
    assert "hunter2" not in repr(s)


def test_underscore_prefix_is_used_exactly_as_sent():
    from fleetpulse.config import TOPICS

    s = Settings(prefix="zoon_")
    assert s.topic("vendor") == "zoon_can_vendor" and s.topic("enriched") == "zoon_telemetry_enriched"
    assert s.group("fp-enricher") == "zoon_cg_fp-enricher"
    assert all(s.topic(t).startswith("zoon_") for t in TOPICS)


def test_topic_count_fits_the_cluster_limit():
    from fleetpulse.config import MAX_TOPICS

    s = Settings(prefix="zoon_")
    names = s.physical_topics()
    assert len(names) <= MAX_TOPICS and len(names) == len(set(names))
    assert {s.topic(t) for t in ("control", "dispatch", "incidents", "dlq")} == {"zoon_ops"}


def test_shared_topic_routes_by_channel_and_skips_other_streams():
    from fleetpulse.runtime import Out

    class Probe(Stage):
        name = "probe"
        inputs = ("control", "dispatch")

        def __init__(self):
            self.seen = []

        def handle(self, topic, msg, now):
            self.seen.append((topic, msg.get("n")))
            return [Out("control", {"cmd": "ack", "n": msg.get("n")})] if topic == "control" else []

    s = Settings(prefix="zoon_")
    bus = MemoryBus()
    bus.produce("zoon_ops", None, s.tag("control", {"cmd": "scenario", "n": 1}))
    bus.produce("zoon_ops", None, s.tag("incidents", {"record": "kpi", "n": 2}))
    bus.produce("zoon_ops", None, s.tag("dispatch", {"dispatch_id": "d", "n": 3}))
    bus.produce("zoon_ops", None, {"cmd": "scenario", "n": 4})
    p = Probe()
    _run(p, bus, s, seconds=1.0)
    assert ("control", 1) in p.seen and ("dispatch", 3) in p.seen and ("control", 4) in p.seen
    assert all(n != 2 for _, n in p.seen)
    acks = [m for m in bus.messages("zoon_ops") if m.get("cmd") == "ack"]
    assert acks and all(a["_ch"] == "control" for a in acks)
