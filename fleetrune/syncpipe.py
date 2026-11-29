from __future__ import annotations

import json
import sys
from collections import defaultdict, deque

from .config import Settings
from .runtime import Out, Stage, _stamp


class SyncPipeline:
    def __init__(self, stages: list[Stage]) -> None:
        self.stages = stages
        self.consumers: dict[str, list[Stage]] = defaultdict(list)
        for s in stages:
            for t in s.inputs:
                self.consumers[t].append(s)
        self.log: dict[str, list[dict]] = defaultdict(list)
        self.next_tick: dict[str, int] = {}

    def _deliver(self, outs: list[Out], parent: dict | None, stage: Stage | None, now: int) -> None:
        queue: deque[tuple[Out, dict | None, Stage | None]] = deque((o, parent, stage) for o in outs)
        while queue:
            o, par, st = queue.popleft()
            value = _stamp(dict(o.value), st.name, now if par is not None else None, par) if st else dict(o.value)
            # JSON round-trip: exactly what a consumer would see on the wire
            value = json.loads(json.dumps(value, default=str))
            self.log[o.topic].append(value)
            for consumer in self.consumers.get(o.topic, []):
                for out in consumer.handle(o.topic, value, now):
                    queue.append((out, value, consumer))

    def publish(self, topic: str, value: dict, now: int) -> None:
        self._deliver([Out(topic, value)], None, None, now)

    def advance(self, now: int) -> None:
        for s in self.stages:
            if not s.tick_interval_ms:
                continue
            due = self.next_tick.get(s.name, now)
            if now >= due:
                self.next_tick[s.name] = now + s.tick_interval_ms
                self._deliver(list(s.tick(now)), None, s, now)

    def run(self, start_ms: int, seconds: int, step_ms: int = 1000) -> int:
        now = start_ms
        for _ in range(int(seconds * 1000 / step_ms)):
            self.advance(now)
            now += step_ms
        return now


def build(settings: Settings | None = None) -> tuple[SyncPipeline, Stage]:
    from .enricher.stage import EnricherStage
    from .incidents.stage import IncidentStage
    from .shims import stages as sh
    from .sim.stage import SimStage

    settings = settings or Settings()
    sim = SimStage(settings)
    stages = [sim, sh.NormaliseStage(), EnricherStage(), sh.GeofenceStage(), sh.RouterStage(),
              sh.ThermalAlertStage(), sh.MergeStage(), IncidentStage()]
    return SyncPipeline(stages), sim


def main() -> int:
    """Offline replay: inject each scenario and print the incident timeline."""
    pipe, sim = build(Settings(fleet_size=int(sys.argv[1]) if len(sys.argv) > 1 else 20))
    t = 1_764_300_000_000
    t = pipe.run(t, 30)
    for sc in ("overheat", "compound", "oil_leak", "ev_thermal", "low_energy", "harsh_driver",
               "school_speeding", "no_entry_breach"):
        pipe.publish("control", {"cmd": "scenario", "scenario": sc}, t)
    t = pipe.run(t, 900)
    seen = set()
    for inc in pipe.log["incidents"]:
        if inc.get("record") != "incident":
            continue
        k = (inc["incident_id"], inc["status"], inc["severity"])
        if k in seen:
            continue
        seen.add(k)
        print(f"{(inc['updated_ts'] - 1_764_300_030_000) / 1000:7.0f}s {inc['vehicle_id']:11} "
              f"{inc['family']:15} {inc['status']:9} {inc['severity']:8} {inc['change']:32} {inc['detail'][:70]}")
    kpi = [k for k in pipe.log["incidents"] if k.get("record") == "kpi"][-1]
    print(json.dumps(kpi, indent=1))
    return 0


if __name__ == "__main__":  # pragma: no cover
    raise SystemExit(main())
