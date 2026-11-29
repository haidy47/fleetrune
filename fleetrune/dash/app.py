from __future__ import annotations

import asyncio
import hmac
import json
import logging
import os
import socket
import statistics
import threading
import time
import uuid
from collections import deque
from pathlib import Path

from fastapi import FastAPI, HTTPException, Request
from fastapi.responses import FileResponse, JSONResponse, StreamingResponse
from fastapi.staticfiles import StaticFiles

from .. import geo, logs
from ..bus import Bus, MemoryBus, make_bus
from ..config import TOPICS, Settings
from ..runtime import TRACE_KEY, now_ms
from ..sim.stage import SCENARIOS

log = logs.get("fleetrune.dash")
STATIC = Path(__file__).resolve().parent / "static"
VEHICLE_FIELDS = ("vehicle_id", "lat", "lon", "speed_kmh", "heading_deg", "powertrain", "vehicle_class",
                  "driver_id", "coolant_c", "oil_bar", "pack_c", "energy_pct", "health_score", "driver_score",
                  "forecast_signal", "forecast_ttt_s", "dtc", "range_km", "ts")
HISTORY_FIELDS = ("ts", "lat", "lon", "speed_kmh", "coolant_c", "pack_c", "oil_bar", "energy_pct", "health_score",
                  "driver_score")
HISTORY_EVERY_MS = 10_000
HISTORY_LEN = 180
TREND_EVERY_MS = 15_000
TREND_LEN = 120
LIVE_MS = 30 * 60_000
ASSIGN_KINDS = ("take", "note", "release")
STAGES = ("fr-sim", "fr-normalise", "fr-enricher", "fr-router", "fr-thermal", "fr-geofence", "fr-merge",
          "fr-incidents", "fr-dash")
RATE_WINDOW_S = 10.0


def _ts(m: dict) -> int:
    return int(m.get("ts") or 0)


def _p50(values) -> int | None:
    vals = sorted(values)
    return int(statistics.median(vals)) if vals else None


class StageStats:

    def __init__(self) -> None:
        self.last_ms = 0
        self.seen: deque[float] = deque(maxlen=5000)
        self.proc: deque[int] = deque(maxlen=300)
        self.transit: deque[int] = deque(maxlen=300)

    def view(self, name: str, now_s: float) -> dict:
        cutoff = now_s - RATE_WINDOW_S
        n = sum(1 for t in reversed(self.seen) if t >= cutoff)
        return {"stage": name, "rate": round(n / RATE_WINDOW_S, 1), "p50_proc_ms": _p50(self.proc),
                "p50_transit_ms": _p50(self.transit), "last_seen_ms": self.last_ms or None}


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
        self.history: dict[str, deque[dict]] = {}
        self.trend: deque[dict] = deque(maxlen=TREND_LEN)
        self.stages: dict[str, StageStats] = {s: StageStats() for s in STAGES}

    def _trace(self, msg: dict, recv_ms: int) -> None:
        trace = msg.get(TRACE_KEY)
        if not isinstance(trace, list):
            return
        now_s = recv_ms / 1000
        prev_out = None
        for hop in trace:
            if not isinstance(hop, dict) or hop.get("s") not in self.stages:
                prev_out = None
                continue
            st = self.stages[hop["s"]]
            out, inn = hop.get("out"), hop.get("in")
            st.seen.append(now_s)
            if isinstance(out, int | float):
                st.last_ms = max(st.last_ms, int(out))
                if isinstance(inn, int | float):
                    st.proc.append(max(0, int(out - inn)))
            if isinstance(inn, int | float) and prev_out is not None:
                st.transit.append(max(0, int(inn - prev_out)))
            prev_out = out if isinstance(out, int | float) else None
        dash = self.stages["fr-dash"]
        dash.seen.append(now_s)
        dash.last_ms = recv_ms
        if prev_out is not None:
            dash.transit.append(max(0, int(recv_ms - prev_out)))

    def _sample(self, msg: dict, recv_ms: int) -> None:
        vid = msg["vehicle_id"]
        hist = self.history.setdefault(vid, deque(maxlen=HISTORY_LEN))
        ts = int(msg.get("ts") or recv_ms)
        if hist and ts - hist[-1]["ts"] < HISTORY_EVERY_MS:
            return
        row = {k: msg.get(k) for k in HISTORY_FIELDS}
        row["ts"] = ts
        hist.append(row)

    def _trend(self, recv_ms: int) -> None:
        if self.trend and recv_ms - self.trend[-1]["ts"] < TREND_EVERY_MS:
            return
        live = [i for i in self.incidents.values() if i.get("status") in ("open", "escalated")
                and recv_ms - int(i.get("updated_ts") or 0) < LIVE_MS]
        hs = [v["health_score"] for v in self.vehicles.values() if isinstance(v.get("health_score"), int | float)]
        self.trend.append({
            "ts": recv_ms,
            "open": len(live),
            "critical": sum(1 for i in live if i.get("severity") == "critical"),
            "avg_health": round(sum(hs) / len(hs), 1) if hs else None,
            "raw": self.kpi.get("raw_events"),
            "opened": self.kpi.get("incidents_opened"),
            "prevented": self.kpi.get("failures_prevented"),
            "compression": self.kpi.get("compression_ratio"),
        })

    def driver(self, did: str) -> dict | None:
        with self.lock:
            vid = next((v["vehicle_id"] for v in self.vehicles.values() if v.get("driver_id") == did), None)
        if vid is None:
            return None
        data = self.vehicle(vid)
        if data is None:
            return None
        data["driver_id"] = did
        data["driving"] = [i for i in data["incidents"] if i.get("family") in ("driving", "compliance")]
        data["coaching"] = [d for d in data["dispatch"] if d.get("channel") == "driver"]
        return data

    def replay(self) -> dict:
        with self.lock:
            vehicles = {vid: [[h["ts"], h.get("lat"), h.get("lon"), h.get("health_score"), h.get("speed_kmh")]
                              for h in hist if h.get("lat") is not None]
                        for vid, hist in self.history.items()}
            incs = [{"incident_id": i.get("incident_id"), "vehicle_id": i.get("vehicle_id"),
                     "opened_ts": i.get("opened_ts"), "resolved_ts": i.get("resolved_ts"),
                     "severity": i.get("severity"), "family": i.get("family"), "title": i.get("title")}
                    for i in self.incidents.values()]
        return {"vehicles": vehicles, "incidents": incs, "server_ts": now_ms()}

    def pipeline(self) -> list[dict]:
        now_s = time.time()
        return [self.stages[s].view(s, now_s) for s in STAGES]

    def vehicle(self, vid: str) -> dict | None:
        with self.lock:
            v = self.vehicles.get(vid)
            if v is None:
                return None
            incs = sorted((i for i in self.incidents.values() if i.get("vehicle_id") == vid),
                          key=lambda i: i.get("opened_ts", 0), reverse=True)[:60]
            disp = sorted((d for d in self.dispatch if d.get("vehicle_id") == vid), key=_ts)[-40:]
            hist = list(self.history.get(vid, ()))
            v = dict(v)
        zones, bay = [], None
        if isinstance(v.get("lat"), int | float) and isinstance(v.get("lon"), int | float):
            zones = [{"id": z.id, "name": z.name, "type": z.type} for z in geo.zones_at(v["lat"], v["lon"])]
            bay = geo.nearest_service_bay(v["lat"], v["lon"], v.get("powertrain") or "ICE")
        by_family: dict[str, int] = {}
        for i in incs:
            by_family[i.get("family", "other")] = by_family.get(i.get("family", "other"), 0) + 1
        summary = {
            "incidents": len(incs),
            "open": sum(1 for i in incs if i.get("status") in ("open", "escalated")),
            "by_family": by_family,
            "faults": sum(1 for i in incs if any(e.get("type") == "dtc_raised" for e in i.get("evidence") or [])),
            "last_incident_ts": incs[0].get("opened_ts") if incs else None,
        }
        return {"vehicle": v, "history": hist, "incidents": incs, "dispatch": disp, "zones": zones,
                "service_bay": bay, "summary": summary, "server_ts": now_ms()}

    def on_message(self, logical: str, msg: dict, recv_ms: int) -> None:
        with self.lock:
            self.msgs += 1
            self.seq += 1
            self.recv_times.append(recv_ms / 1000)
            if logical in ("enriched", "incidents"):
                self._trace(msg, recv_ms)
            self._trend(recv_ms)
            if logical == "enriched":
                self.vehicles[msg["vehicle_id"]] = {k: msg.get(k) for k in VEHICLE_FIELDS}
                self._sample(msg, recv_ms)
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
                "dispatch": sorted(self.dispatch, key=_ts)[-40:],
                "acks": sorted(self.acks, key=_ts)[-10:],
                "kpi": self.kpi,
                "latency": self.latency_stats(),
                "rate": self.rate(),
                "pipeline": self.pipeline(),
                "trend": list(self.trend),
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
                "pipeline": self.pipeline(),
                "trend": list(self.trend)[-1:],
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
                    try:
                        state.on_message(logical, msg, now_ms())
                    except Exception as exc:
                        logs.kv(log, logging.WARNING, "dashboard skipped a bad message", topic=rec.topic,
                                error=repr(exc))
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
    last_assign = {"t": 0.0}
    repo = os.environ.get("GITHUB_REPO", "haidy47/workspace").strip().strip("/")

    def _authorise(request: Request) -> None:
        given = request.headers.get("x-control-token") or ""
        if token and not hmac.compare_digest(given.encode(), token.encode()):
            raise HTTPException(status_code=401, detail="control token required")

    async def _json_object(request: Request) -> dict:
        try:
            body = await request.json()
        except ValueError:
            raise HTTPException(status_code=400, detail="body must be JSON") from None
        if not isinstance(body, dict):
            raise HTTPException(status_code=400, detail="body must be a JSON object")
        return body

    def _clean(value, limit: int, field: str) -> str:
        if value is None:
            return ""
        if not isinstance(value, str) or len(value) > limit:
            raise HTTPException(status_code=400, detail=f"{field} must be text of at most {limit} characters")
        return "".join(c for c in value if c.isprintable()).strip()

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
            "github_repo": repo,
            "topics": {k: settings.topic(k) for k in TOPICS if k != "dlq"},
            "zones": [
                {"id": z.id, "name": z.name, "type": z.type, "shape": z.shape, "center": z.center,
                 "radius_m": z.radius_m, "polygon": z.polygon, "rule": z.rule,
                 "capabilities": list(z.capabilities)}
                for z in geo.zones()
            ],
            "routes": [{"id": r["id"], "points": r["points"][::3]} for r in geo.routes().values()],
            "attribution": "Road geometry © OpenStreetMap contributors (ODbL). All vehicles, drivers, "
                           "zones and events are synthetic.",
        }

    @app.get("/api/state")
    def api_state() -> JSONResponse:
        return JSONResponse(state.snapshot())

    @app.get("/api/vehicle/{vid}")
    def api_vehicle(vid: str) -> JSONResponse:
        if not 0 < len(vid) <= 32:
            raise HTTPException(status_code=400, detail="vehicle_id must be a short string")
        data = state.vehicle(vid)
        if data is None:
            raise HTTPException(status_code=404, detail="unknown vehicle")
        return JSONResponse(data)

    @app.get("/api/driver/{did}")
    def api_driver(did: str) -> JSONResponse:
        if not 0 < len(did) <= 32:
            raise HTTPException(status_code=400, detail="driver_id must be a short string")
        data = state.driver(did)
        if data is None:
            raise HTTPException(status_code=404, detail="unknown driver")
        return JSONResponse(data)

    @app.get("/api/replay")
    def api_replay() -> JSONResponse:
        return JSONResponse(state.replay())

    @app.post("/api/incident/{iid}/assign")
    async def assign(iid: str, request: Request) -> dict:
        _authorise(request)
        body = await _json_object(request)
        with state.lock:
            inc = state.incidents.get(iid)
        if inc is None:
            raise HTTPException(status_code=404, detail="unknown incident")
        kind = body.get("kind", "take")
        if kind not in ASSIGN_KINDS:
            raise HTTPException(status_code=400, detail="kind must be take, note or release")
        name = _clean(body.get("name"), 40, "name")
        note = _clean(body.get("note"), 280, "note")
        if not name:
            raise HTTPException(status_code=400, detail="name is required")
        if kind == "note" and not note:
            raise HTTPException(status_code=400, detail="note is required")
        if time.time() - last_assign["t"] < 1.0:
            raise HTTPException(status_code=429, detail="one action per second")
        last_assign["t"] = time.time()
        verb = {"take": "took this incident", "note": "added a note", "release": "released this incident"}[kind]
        ts = now_ms()
        msg = {"dispatch_id": f"asg-{uuid.uuid4().hex[:16]}", "incident_id": iid, "vehicle_id": inc.get("vehicle_id"),
               "channel": "ops", "kind": kind, "assignee": name, "note": note, "source": "fr-dash", "ts": ts,
               "text": f"{name} {verb}" + (f": {note}" if note else "")}
        msg[TRACE_KEY] = [{"s": "fr-dash", "out": ts}]
        bus.produce(settings.topic("dispatch"), inc.get("vehicle_id"), settings.tag("dispatch", msg))
        return {"ok": True, "sent": msg}

    @app.post("/api/scenario")
    async def scenario(request: Request) -> dict:
        _authorise(request)
        body = await _json_object(request)
        vid = body.get("vehicle_id")
        if vid is not None and (not isinstance(vid, str) or not 0 < len(vid) <= 32):
            raise HTTPException(status_code=400, detail="vehicle_id must be a short string")
        if "on" in body and not isinstance(body["on"], bool):
            raise HTTPException(status_code=400, detail="on must be true or false")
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
