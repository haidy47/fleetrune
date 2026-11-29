from __future__ import annotations

import asyncio
import json
import logging
import os
import socket
import statistics
import threading
import time
from collections import deque
from pathlib import Path

from fastapi import FastAPI, HTTPException, Request
from fastapi.responses import FileResponse, JSONResponse, StreamingResponse
from fastapi.staticfiles import StaticFiles

from .. import geo, logs
from ..bus import Bus, MemoryBus, make_bus
from ..config import Settings
from ..runtime import TRACE_KEY, now_ms
from ..sim.stage import SCENARIOS

log = logs.get("fleetrune.dash")
STATIC = Path(__file__).resolve().parent / "static"
VEHICLE_FIELDS = ("vehicle_id", "lat", "lon", "speed_kmh", "heading_deg", "powertrain", "vehicle_class",
                  "driver_id", "coolant_c", "oil_bar", "pack_c", "energy_pct", "health_score", "driver_score",
                  "forecast_signal", "forecast_ttt_s", "dtc", "range_km", "ts")


class DashState:

    def __init__(self) -> None:
        self.lock = threading.Lock()
        self.vehicles: dict[str, dict] = {}
        self.incidents: dict[str, dict] = {}
        self.dispatch: deque[dict] = deque(maxlen=200)
        self.acks: deque[dict] = deque(maxlen=50)
        self.kpi: dict = {}
        self.latency: deque[int] = deque(maxlen=600)
        self.seq = 0
        self.inc_seq: dict[str, int] = {}
        self.disp_seq: deque[tuple[int, dict]] = deque(maxlen=200)
        self.ack_seq: deque[tuple[int, dict]] = deque(maxlen=50)
        self.msgs = 0
        self.recv_times: deque[float] = deque(maxlen=20000)
        self.started = time.time()

    def on_message(self, logical: str, msg: dict, recv_ms: int) -> None:
        with self.lock:
            self.msgs += 1
            self.seq += 1
            self.recv_times.append(recv_ms / 1000)
            if logical == "enriched":
                self.vehicles[msg["vehicle_id"]] = {k: msg.get(k) for k in VEHICLE_FIELDS}
                if isinstance(msg.get("ts"), int | float):
                    self.latency.append(max(0, recv_ms - int(msg["ts"])))
            elif logical == "incidents":
                if msg.get("record") == "kpi":
                    self.kpi = msg
                    return
                iid = msg.get("incident_id")
                if not iid:
                    return
                prev = self.incidents.get(iid)
                if prev and prev.get("version", 0) > msg.get("version", 0):
                    return
                msg["dash_received_ts"] = recv_ms
                self.incidents[iid] = msg
                self.inc_seq[iid] = self.seq
                if len(self.incidents) > 400:
                    for k in sorted(self.incidents, key=lambda k: self.incidents[k].get("updated_ts", 0))[:50]:
                        if self.incidents[k].get("status") == "resolved":
                            self.incidents.pop(k, None)
                            self.inc_seq.pop(k, None)
            elif logical == "dispatch":
                if any(d.get("dispatch_id") == msg.get("dispatch_id") for d in self.dispatch):
                    return
                self.dispatch.append(msg)
                self.disp_seq.append((self.seq, msg))
            elif logical == "control" and msg.get("cmd") == "ack":
                self.acks.append(msg)
                self.ack_seq.append((self.seq, msg))

    def latency_stats(self) -> dict:
        lat = list(self.latency)
        if not lat:
            return {"p50_ms": None, "p95_ms": None}
        lat.sort()
        return {"p50_ms": int(statistics.median(lat)), "p95_ms": lat[min(len(lat) - 1, int(len(lat) * 0.95))]}

    def rate(self, window_s: float = 10.0) -> float:
        cutoff = time.time() - window_s
        n = sum(1 for t in reversed(self.recv_times) if t >= cutoff) if self.recv_times else 0
        return round(n / window_s, 1)

    def snapshot(self) -> dict:
        with self.lock:
            incs = sorted(self.incidents.values(), key=lambda i: i.get("updated_ts", 0), reverse=True)[:80]
            return {
                "type": "snapshot",
                "seq": self.seq,
                "vehicles": list(self.vehicles.values()),
                "incidents": incs,
                "dispatch": list(self.dispatch)[-40:],
                "acks": list(self.acks)[-10:],
                "kpi": self.kpi,
                "latency": self.latency_stats(),
                "rate": self.rate(),
                "server_ts": now_ms(),
            }

    def delta(self, since: int) -> dict:
        with self.lock:
            return {
                "type": "delta",
                "seq": self.seq,
                "vehicles": list(self.vehicles.values()),
                "incidents": [self.incidents[i] for i, s in self.inc_seq.items() if s > since and i in self.incidents],
                "dispatch": [d for s, d in self.disp_seq if s > since],
                "acks": [a for s, a in self.ack_seq if s > since],
                "kpi": self.kpi,
                "latency": self.latency_stats(),
                "rate": self.rate(),
                "server_ts": now_ms(),
            }


def _consume(settings: Settings, bus: Bus, state: DashState, stop: threading.Event,
             topics: tuple[str, ...], group_suffix: str, reset: str) -> None:
    host = socket.gethostname().split(".")[0][:20] or "local"
    physical = settings.physical_topics(topics)
    backoff = 1.0
    while not stop.is_set():
        consumer = None
        try:
            consumer = bus.consumer(physical, settings.group(f"fr-dash-{group_suffix}-{host}"), reset=reset)
            logs.kv(log, logging.INFO, "dashboard consumer started", topics=physical, reset=reset)
            while not stop.is_set():
                rec = consumer.poll(0.5)
                if rec is None:
                    continue
                try:
                    msg = json.loads(rec.value)
                except ValueError:
                    consumer.store(rec)
                    continue
                if isinstance(msg, dict) and (logical := settings.channel(rec.topic, msg, topics)):
                    state.on_message(logical, msg, now_ms())
                consumer.store(rec)
            backoff = 1.0
        except Exception as exc:
            logs.kv(log, logging.ERROR, "dashboard consumer crashed; retrying", error=repr(exc))
            stop.wait(backoff)
            backoff = min(backoff * 2, 30)
        finally:
            if consumer is not None:
                consumer.close()


def create_app(settings: Settings, bus: Bus, state: DashState) -> FastAPI:
    app = FastAPI(title="Fleetrune", docs_url=None, redoc_url=None)
    app.mount("/static", StaticFiles(directory=STATIC), name="static")
    token = os.environ.get("CONTROL_TOKEN") or None
    last_cmd = {"t": 0.0}
    min_gap_s = float(os.environ.get("CONTROL_MIN_GAP_S", "3"))

    @app.get("/")
    def index() -> FileResponse:
        return FileResponse(STATIC / "index.html", headers={"Cache-Control": "no-cache"})

    @app.get("/healthz")
    def healthz() -> dict:
        return {"ok": True, "uptime_s": round(time.time() - state.started), "messages": state.msgs}

    @app.get("/api/config")
    def cfg() -> dict:
        return {
            "prefix": settings.prefix,
            "control_topic": settings.topic("control"),
            "scenarios": list(SCENARIOS),
            "control_token_required": token is not None,
            "zones": [
                {"id": z.id, "name": z.name, "type": z.type, "shape": z.shape, "center": z.center,
                 "radius_m": z.radius_m, "polygon": z.polygon, "rule": z.rule}
                for z in geo.zones()
            ],
            "routes": [{"id": r["id"], "points": r["points"][::3]} for r in geo.routes().values()],
            "attribution": "Road geometry © OpenStreetMap contributors (ODbL). All vehicles, drivers, "
                           "zones and events are synthetic.",
        }

    @app.get("/api/state")
    def api_state() -> JSONResponse:
        return JSONResponse(state.snapshot())

    @app.post("/api/scenario")
    async def scenario(request: Request) -> dict:
        if token and request.headers.get("x-control-token") != token:
            raise HTTPException(status_code=401, detail="control token required")
        body = await request.json()
        cmd = body.get("cmd", "scenario")
        if cmd not in ("scenario", "clear", "reel"):
            raise HTTPException(status_code=400, detail="unknown command")
        if cmd == "scenario" and body.get("scenario") not in SCENARIOS:
            raise HTTPException(status_code=400, detail="unknown scenario")
        if time.time() - last_cmd["t"] < min_gap_s:
            raise HTTPException(status_code=429, detail=f"one command every {min_gap_s:g}s (shared cluster)")
        last_cmd["t"] = time.time()
        msg = {"cmd": cmd, "ts": now_ms(), "source": "fr-dash"}
        for k in ("scenario", "vehicle_id", "on"):
            if k in body:
                msg[k] = body[k]
        msg[TRACE_KEY] = [{"s": "fr-dash", "out": now_ms()}]
        bus.produce(settings.topic("control"), body.get("vehicle_id"), settings.tag("control", msg))
        return {"ok": True, "sent": msg}

    @app.get("/api/stream")
    async def stream(request: Request) -> StreamingResponse:
        async def gen():
            snap = state.snapshot()
            seq = snap["seq"]
            yield f"event: snapshot\ndata: {json.dumps(snap, default=str)}\n\n"
            while not await request.is_disconnected():
                await asyncio.sleep(1.0)
                d = state.delta(seq)
                seq = d["seq"]
                yield f"event: delta\ndata: {json.dumps(d, default=str)}\n\n"

        return StreamingResponse(gen(), media_type="text/event-stream",
                                 headers={"Cache-Control": "no-cache", "X-Accel-Buffering": "no"})

    return app


def serve(settings: Settings, bus: Bus | None, stop: threading.Event) -> None:
    import uvicorn

    if bus is None:
        bus = make_bus(settings, f"{settings.prefix}-fr-dash")
        if isinstance(bus, MemoryBus):
            logs.kv(log, logging.WARNING, "dashboard on an empty memory bus; set KAFKA_* ENVs or use APP_ROLE=all")
    state = DashState()
    threads = [
        threading.Thread(target=_consume, args=(settings, bus, state, stop, ("incidents", "dispatch"), "hist",
                                                "earliest"), daemon=True),
        threading.Thread(target=_consume, args=(settings, bus, state, stop, ("enriched", "control"), "live",
                                                "latest"), daemon=True),
    ]
    for t in threads:
        t.start()
    app = create_app(settings, bus, state)
    config = uvicorn.Config(app, host="0.0.0.0", port=settings.port, log_level="warning",
                            access_log=False)
    server = uvicorn.Server(config)

    def _watch() -> None:
        stop.wait()
        server.should_exit = True

    threading.Thread(target=_watch, daemon=True).start()
    logs.kv(log, logging.INFO, "dashboard listening", port=settings.port)
    server.run()
    stop.set()
    try:
        bus.flush(5)
    except Exception:
        log.exception("flush failed")
