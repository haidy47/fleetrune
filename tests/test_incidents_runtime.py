from __future__ import annotations

import threading
import time

from fleetrune.bus import MemoryBus
from fleetrune.config import Settings
from fleetrune.runtime import Runner


def test_threaded_local_pipeline_produces_incident_records():
    from fleetrune.__main__ import PIPELINE, stage_for

    s = Settings(prefix="zoon", fleet_size=6, bus="memory")
    bus = MemoryBus()
    stop = threading.Event()
    threads = [threading.Thread(target=Runner(stage_for(r, s), s, bus=bus, stop=stop).run, daemon=True)
               for r in PIPELINE]
    for th in threads:
        th.start()
    time.sleep(6.5)
    stop.set()
    for th in threads:
        th.join(timeout=5)
    assert bus.count("zoon.can.vendor") >= 6 * 5
    assert bus.count("zoon.telemetry.enriched") >= 6 * 4
    assert any(r.get("record") == "kpi" for r in bus.messages("zoon.ops"))

