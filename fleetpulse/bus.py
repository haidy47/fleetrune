from __future__ import annotations

import json
import logging
import threading
import time
from collections import defaultdict
from dataclasses import dataclass
from typing import Protocol

from . import logs
from .config import Settings

log = logs.get("fleetpulse.bus")


@dataclass
class Record:
    topic: str
    key: str | None
    value: bytes
    partition: int = 0
    offset: int = 0
    timestamp_ms: int = 0


class Consumer(Protocol):
    def poll(self, timeout_s: float) -> Record | None: ...
    def store(self, rec: Record) -> None: ...
    def close(self) -> None: ...


class Bus(Protocol):
    def produce(self, topic: str, key: str | None, value: dict) -> None: ...
    def consumer(self, topics: list[str], group: str, reset: str | None = None) -> Consumer: ...
    def flush(self, timeout_s: float = 10.0) -> None: ...
    def close(self) -> None: ...


def encode(value: dict) -> bytes:
    return json.dumps(value, separators=(",", ":"), default=str).encode()


class MemoryBus:
    def __init__(self) -> None:
        self._logs: dict[str, list[Record]] = defaultdict(list)
        self._offsets: dict[tuple[str, str], int] = {}
        self._cv = threading.Condition()

    def produce(self, topic: str, key: str | None, value: dict) -> None:
        with self._cv:
            log_ = self._logs[topic]
            log_.append(Record(topic, key, encode(value), 0, len(log_), int(time.time() * 1000)))
            self._cv.notify_all()

    def produce_raw(self, topic: str, key: str | None, raw: bytes) -> None:
        with self._cv:
            log_ = self._logs[topic]
            log_.append(Record(topic, key, raw, 0, len(log_), int(time.time() * 1000)))
            self._cv.notify_all()

    def consumer(self, topics: list[str], group: str, reset: str | None = None) -> MemoryConsumer:
        return MemoryConsumer(self, list(topics), group)

    def messages(self, topic: str) -> list[dict]:
        with self._cv:
            return [json.loads(r.value) for r in self._logs.get(topic, [])]

    def count(self, topic: str) -> int:
        with self._cv:
            return len(self._logs.get(topic, []))

    def flush(self, timeout_s: float = 10.0) -> None:
        return None

    def close(self) -> None:
        with self._cv:
            self._cv.notify_all()


class MemoryConsumer:
    def __init__(self, bus: MemoryBus, topics: list[str], group: str) -> None:
        self.bus, self.topics, self.group = bus, topics, group
        self._rr = 0
        with bus._cv:
            for t in topics:
                bus._offsets.setdefault((group, t), 0)

    def _next(self) -> Record | None:
        b = self.bus
        n = len(self.topics)
        for i in range(n):
            t = self.topics[(self._rr + i) % n]
            off = b._offsets[(self.group, t)]
            log_ = b._logs.get(t)
            if log_ and off < len(log_):
                b._offsets[(self.group, t)] = off + 1
                self._rr = (self._rr + i + 1) % n
                return log_[off]
        return None

    def poll(self, timeout_s: float) -> Record | None:
        deadline = time.monotonic() + max(0.0, timeout_s)
        with self.bus._cv:
            while True:
                rec = self._next()
                if rec is not None:
                    return rec
                remaining = deadline - time.monotonic()
                if remaining <= 0:
                    return None
                self.bus._cv.wait(remaining)

    def store(self, rec: Record) -> None:
        return None

    def close(self) -> None:
        return None


class KafkaBus:
    def __init__(self, settings: Settings, client_id: str) -> None:
        from confluent_kafka import Producer

        self.settings = settings
        self.client_id = client_id
        base = settings.kafka_config()
        self._base = base
        self._failed = 0
        self._producer = Producer(
            {
                **base,
                "client.id": client_id,
                "acks": "all",
                "linger.ms": 20,
                "compression.type": "lz4",
                "enable.idempotence": settings.idempotence,
                "message.timeout.ms": 120000,
                "reconnect.backoff.max.ms": 10000,
                "error_cb": self._on_error,
            }
        )

    def _on_error(self, err) -> None:
        logs.kv(log, logging.WARNING, "kafka client error", client=self.client_id, error=str(err))

    def _on_delivery(self, err, msg) -> None:
        if err is not None:
            self._failed += 1
            if self._failed % 50 == 1:
                logs.kv(log, logging.ERROR, "delivery failed", topic=msg.topic(), error=str(err),
                        failed_total=self._failed)

    def produce(self, topic: str, key: str | None, value: dict) -> None:
        payload = encode(value)
        while True:
            try:
                self._producer.produce(topic, value=payload, key=key, on_delivery=self._on_delivery)
                break
            except BufferError:
                self._producer.poll(0.5)
        self._producer.poll(0)

    def consumer(self, topics: list[str], group: str, reset: str | None = None) -> KafkaConsumer:
        return KafkaConsumer(self._base, topics, group, reset or self.settings.auto_offset_reset, self.client_id)

    def flush(self, timeout_s: float = 10.0) -> None:
        self._producer.flush(timeout_s)

    def close(self) -> None:
        self.flush()


class KafkaConsumer:
    def __init__(self, base: dict, topics: list[str], group: str, reset: str, client_id: str) -> None:
        from confluent_kafka import Consumer as CKConsumer

        self._c = CKConsumer(
            {
                **base,
                "group.id": group,
                "client.id": client_id,
                "auto.offset.reset": reset,
                "enable.auto.commit": True,
                "enable.auto.offset.store": False,
                "session.timeout.ms": 45000,
                "reconnect.backoff.max.ms": 10000,
                "error_cb": lambda err: logs.kv(log, logging.WARNING, "kafka consumer error",
                                                client=client_id, error=str(err)),
            }
        )
        self._c.subscribe(topics)
        self._missing_logged: set[str] = set()

    def poll(self, timeout_s: float) -> Record | None:
        from confluent_kafka import KafkaError

        msg = self._c.poll(timeout_s)
        if msg is None:
            return None
        err = msg.error()
        if err is not None:
            if err.code() == KafkaError._PARTITION_EOF:
                return None
            if err.code() in (KafkaError.UNKNOWN_TOPIC_OR_PART, KafkaError.TOPIC_AUTHORIZATION_FAILED):
                t = msg.topic() or "?"
                if t not in self._missing_logged:
                    self._missing_logged.add(t)
                    logs.kv(log, logging.WARNING, "topic missing or not authorised (check prefix/ACL)",
                            topic=t, error=str(err))
                return None
            if err.fatal():
                raise RuntimeError(f"fatal consumer error: {err}")
            logs.kv(log, logging.WARNING, "consumer error", error=str(err))
            return None
        k = msg.key()
        ts_type, ts = msg.timestamp()
        return Record(msg.topic(), k.decode() if k else None, msg.value() or b"", msg.partition(),
                      msg.offset(), ts if ts_type else 0)

    def store(self, rec: Record) -> None:
        from confluent_kafka import TopicPartition

        self._c.store_offsets(offsets=[TopicPartition(rec.topic, rec.partition, rec.offset + 1)])

    def close(self) -> None:
        try:
            self._c.close()
        except Exception:
            log.exception("consumer close failed")


def make_bus(settings: Settings, client_id: str, shared: MemoryBus | None = None) -> Bus:
    if settings.bus == "kafka":
        return KafkaBus(settings, client_id)
    return shared if shared is not None else MemoryBus()
