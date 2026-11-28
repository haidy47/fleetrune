from __future__ import annotations

import logging
import sys
import threading

from . import config, logs
from .bus import MemoryBus, make_bus
from .runtime import Runner, Stage, install_signal_handlers

log = logs.get("fleetpulse")


def stage_for(role: str, settings: config.Settings) -> Stage:
    if role == "sim":
        from .sim.stage import SimStage

        return SimStage(settings)
    if role == "enricher":
        from .enricher.stage import EnricherStage

        return EnricherStage()
    if role == "incidents":
        from .incidents.stage import IncidentStage

        return IncidentStage()
    shims = {"normalise": "NormaliseStage", "geofence": "GeofenceStage", "router": "RouterStage",
             "thermal": "ThermalAlertStage", "merge": "MergeStage"}
    if role in shims:
        from .shims import stages

        return getattr(stages, shims[role])()
    raise SystemExit(f"unknown APP_ROLE {role!r}; expected one of "
                     f"{sorted(['sim', 'enricher', 'incidents', *shims, 'dash', 'all', 'create-topics'])}")


PIPELINE = ("sim", "normalise", "enricher", "geofence", "router", "thermal", "merge", "incidents")


def run_all(settings: config.Settings) -> None:
    from .dash.app import serve

    stop = threading.Event()
    install_signal_handlers(stop)
    shared = MemoryBus() if settings.bus == "memory" else None
    threads = []
    for role in PIPELINE:
        bus = shared if shared is not None else make_bus(settings, f"{settings.prefix}-{role}")
        runner = Runner(stage_for(role, settings), settings, bus=bus, stop=stop)
        t = threading.Thread(target=runner.run, name=role, daemon=True)
        t.start()
        threads.append(t)
    logs.kv(log, logging.INFO, "local pipeline running", roles=list(PIPELINE), bus=settings.bus,
            dashboard=f"http://localhost:{settings.port}")
    serve(settings, bus=shared, stop=stop)
    stop.set()
    for t in threads:
        t.join(timeout=5)


def create_topics(settings: config.Settings) -> None:
    import os

    from confluent_kafka.admin import AdminClient, NewTopic

    partitions = int(os.environ.get("TOPIC_PARTITIONS", "2"))
    replication = int(os.environ.get("TOPIC_REPLICATION", "1"))
    admin = AdminClient(settings.kafka_config())
    names = settings.physical_topics()
    futures = admin.create_topics([NewTopic(n, partitions, replication) for n in names])
    for name, fut in futures.items():
        try:
            fut.result()
            logs.kv(log, logging.INFO, "topic created", topic=name)
        except Exception as exc:
            logs.kv(log, logging.WARNING, "topic not created", topic=name, reason=str(exc))


def main() -> int:
    settings = config.load()
    logs.setup(settings.log_level)
    logs.kv(log, logging.INFO, "starting", role=settings.role, prefix=settings.prefix, bus=settings.bus)
    if settings.role == "all":
        run_all(settings)
        return 0
    if settings.role == "create-topics":
        create_topics(settings)
        return 0
    if settings.role == "dash":
        from .dash.app import serve

        stop = threading.Event()
        serve(settings, bus=None, stop=stop)
        return 0
    if settings.bus != "kafka":
        logs.kv(log, logging.WARNING, "single role on the memory bus does nothing useful; set the KAFKA_* ENVs")
    stop = threading.Event()
    install_signal_handlers(stop)
    Runner(stage_for(settings.role, settings), settings, stop=stop).run()
    return 0


if __name__ == "__main__":
    sys.exit(main())
