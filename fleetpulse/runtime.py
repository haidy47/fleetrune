from __future__ import annotations

import contextlib
import json
import logging
import random
import signal
import threading
import time
from collections.abc import Iterable
from dataclasses import dataclass

from . import logs
from .bus import Bus, Consumer, Record, make_bus
from .config import Settings

log = logs.get("fleetpulse.runtime")

TRACE_KEY = "_trace"
MAX_TRACE_HOPS = 16


def now_ms() -> int:
    return int(time.time() * 1000)


@dataclass
class Out:
    topic: str
    value: dict
    key: str | None = None


class Stage:
    name: str = "stage"
    inputs: tuple[str, ...] = ()
    tick_interval_ms: int | None = None

    def handle(self, topic: str, msg: dict, now: int) -> Iterable[Out]:
        return ()

    def tick(self, now: int) -> Iterable[Out]:
        return ()

    def stats(self) -> dict:
        return {}


def _stamp(value: dict, stage: str, t_in: int | None, parent: dict | None) -> dict:
    trace = value.get(TRACE_KEY)
    if not isinstance(trace, list):
        trace = list(parent.get(TRACE_KEY, [])) if parent and isinstance(parent.get(TRACE_KEY), list) else []
    hop = {"s": stage, "out": now_ms()}
    if t_in is not None:
        hop["in"] = t_in
    value[TRACE_KEY] = (trace + [hop])[-MAX_TRACE_HOPS:]
    return value


class Runner:
    def __init__(self, stage: Stage, settings: Settings, bus: Bus | None = None,
                 stop: threading.Event | None = None) -> None:
        self.stage = stage
        self.settings = settings
        self.bus = bus
        self.stop = stop or threading.Event()
        self.counts = {"in": 0, "out": 0, "dlq": 0, "errors": 0, "skipped": 0}

    def _emit(self, bus: Bus, outs: Iterable[Out], t_in: int | None, parent: dict | None) -> None:
        for o in outs:
            value = self.settings.tag(o.topic, _stamp(dict(o.value), self.stage.name, t_in, parent))
            bus.produce(self.settings.topic(o.topic), o.key, value)
            self.counts["out"] += 1

    def _dlq(self, bus: Bus, rec: Record, reason: str) -> None:
        self.counts["dlq"] += 1
        bus.produce(
            self.settings.topic("dlq"),
            rec.key,
            self.settings.tag("dlq", {
                "stage": self.stage.name,
                "reason": reason[:300],
                "source_topic": rec.topic,
                "offset": rec.offset,
                "raw": rec.value[:2000].decode("utf-8", errors="replace"),
                "ts": now_ms(),
            }),
        )

    def _topics(self) -> list[str]:
        return self.settings.physical_topics(self.stage.inputs)

    def run(self) -> None:
        backoff = 1.0
        while not self.stop.is_set():
            bus = self.bus or make_bus(self.settings, client_id=f"{self.settings.prefix}-{self.stage.name}")
            consumer: Consumer | None = None
            try:
                if self.stage.inputs:
                    consumer = bus.consumer(self._topics(), self.settings.group(self.stage.name))
                logs.kv(log, logging.INFO, "stage started", stage=self.stage.name,
                        inputs=self._topics(), bus=self.settings.bus)
                self._loop(bus, consumer)
                backoff = 1.0
            except Exception as exc:
                self.counts["errors"] += 1
                logs.kv(log, logging.ERROR, "stage crashed; restarting", stage=self.stage.name,
                        error=repr(exc), backoff_s=round(backoff, 1))
                self.stop.wait(backoff + random.random())
                backoff = min(backoff * 2, 30.0)
            finally:
                if consumer is not None:
                    consumer.close()
                try:
                    bus.flush(10)
                except Exception:
                    log.exception("flush failed")
        logs.kv(log, logging.INFO, "stage stopped", stage=self.stage.name, **self.counts)

    def _loop(self, bus: Bus, consumer: Consumer | None) -> None:
        interval = self.stage.tick_interval_ms
        next_tick = now_ms() if interval else None
        next_stats = now_ms() + 30_000
        while not self.stop.is_set():
            t = now_ms()
            if next_tick is not None and t >= next_tick:
                self._emit(bus, self.stage.tick(t), None, None)
                next_tick = t + interval if interval else None
            if t >= next_stats:
                logs.kv(log, logging.INFO, "stats", stage=self.stage.name, **self.counts, **self.stage.stats())
                next_stats = t + 30_000
            if consumer is None:
                wait = ((next_tick or t + 1000) - now_ms()) / 1000
                self.stop.wait(max(0.0, min(wait, 1.0)))
                continue
            timeout = 0.5 if next_tick is None else max(0.0, min(0.5, (next_tick - now_ms()) / 1000))
            rec = consumer.poll(timeout)
            if rec is None:
                continue
            self.counts["in"] += 1
            t_in = now_ms()
            try:
                msg = json.loads(rec.value)
                if not isinstance(msg, dict):
                    raise ValueError("message is not a JSON object")
            except (ValueError, UnicodeDecodeError) as exc:
                self._dlq(bus, rec, f"undecodable: {exc}")
                consumer.store(rec)
                continue
            logical = self.settings.channel(rec.topic, msg, self.stage.inputs)
            if logical is None:
                self.counts["skipped"] += 1
                consumer.store(rec)
                continue
            try:
                outs = list(self.stage.handle(logical, msg, t_in))
            except (KeyError, TypeError, ValueError) as exc:
                self._dlq(bus, rec, f"invalid: {exc!r}")
                consumer.store(rec)
                continue
            self._emit(bus, outs, t_in, msg)
            consumer.store(rec)


def install_signal_handlers(stop: threading.Event) -> None:
    def _handler(signum, _frame):
        logs.kv(log, logging.INFO, "shutdown signal", signal=signum)
        stop.set()

    for s in (signal.SIGTERM, signal.SIGINT):
        with contextlib.suppress(ValueError):
            signal.signal(s, _handler)
