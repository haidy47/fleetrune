from __future__ import annotations

import os
from dataclasses import dataclass, field

TOPICS: dict[str, str] = {
    "vendor": "can.vendor",
    "control": "ops",
    "telemetry": "telemetry",
    "enriched": "telemetry.enriched",
    "events": "events.raw",
    "geofence": "events.geofence",
    "safety": "events.safety",
    "health": "events.health",
    "thermal": "alerts.thermal",
    "context": "events.context",
    "incidents": "ops",
    "dispatch": "ops",
    "dlq": "ops",
}
MAX_TOPICS = 10

CHANNEL_KEY = "_ch"


def infer_channel(msg: dict) -> str | None:
    if "cmd" in msg:
        return "control"
    if msg.get("record") in ("incident", "kpi"):
        return "incidents"
    if "dispatch_id" in msg:
        return "dispatch"
    if "reason" in msg and "source_topic" in msg:
        return "dlq"
    return None


def _env(name: str, default: str | None = None) -> str | None:
    v = os.environ.get(name)
    return v if v not in (None, "") else default


def _env_int(name: str, default: int) -> int:
    v = _env(name)
    return int(v) if v is not None else default


def _env_float(name: str, default: float) -> float:
    v = _env(name)
    return float(v) if v is not None else default


def _env_bool(name: str, default: bool) -> bool:
    v = _env(name)
    return default if v is None else v.strip().lower() in {"1", "true", "yes", "on"}


@dataclass(frozen=True)
class Settings:
    role: str = "all"
    prefix: str = "zoon_"
    bus: str = "memory"
    bootstrap: str | None = None
    username: str | None = None
    password: str | None = field(default=None, repr=False)
    security_protocol: str = "SASL_SSL"
    sasl_mechanism: str = "SCRAM-SHA-512"
    auto_offset_reset: str = "latest"
    idempotence: bool = False
    fleet_size: int = 50
    ev_share: float = 0.3
    tick_ms: int = 1000
    seed: int = 2026
    time_scale: float = 1.0
    demo_reel: bool = False
    port: int = 8080
    log_level: str = "INFO"
    topic_overrides: dict[str, str] = field(default_factory=dict)

    @property
    def sep(self) -> str:
        return self.prefix[-1] if self.prefix and not self.prefix[-1].isalnum() else "."

    def _join(self, name: str) -> str:
        sep = self.sep
        head = self.prefix if self.prefix[-1:] == sep else self.prefix + sep
        return head + name.replace(".", sep)

    def topic(self, logical: str) -> str:
        if logical in self.topic_overrides:
            return self.topic_overrides[logical]
        return self._join(TOPICS[logical])

    def group(self, app: str) -> str:
        return self._join(f"cg.{app}")

    def physical_topics(self, logicals=None) -> list[str]:
        out: list[str] = []
        for t in TOPICS if logicals is None else logicals:
            name = self.topic(t)
            if name not in out:
                out.append(name)
        return out

    def is_shared(self, physical: str) -> bool:
        return sum(1 for t in TOPICS if self.topic(t) == physical) > 1

    def tag(self, logical: str, value: dict) -> dict:
        if self.is_shared(self.topic(logical)):
            value[CHANNEL_KEY] = logical
        return value

    def channel(self, physical: str, msg: dict, wanted) -> str | None:
        cands = [t for t in wanted if self.topic(t) == physical]
        if not cands:
            return None
        if not self.is_shared(physical):
            return cands[0]
        ch = msg.get(CHANNEL_KEY) or infer_channel(msg)
        return ch if ch in cands else None

    def kafka_config(self) -> dict[str, str]:
        if not self.bootstrap:
            raise RuntimeError("KAFKA_BOOTSTRAP_SERVERS is not set (add it in the Condense ENV panel)")
        cfg = {"bootstrap.servers": self.bootstrap, "security.protocol": self.security_protocol}
        if self.security_protocol.upper().startswith("SASL"):
            if not (self.username and self.password):
                raise RuntimeError("KAFKA_USERNAME / KAFKA_PASSWORD are not set")
            cfg.update(
                {
                    "sasl.mechanism": self.sasl_mechanism,
                    "sasl.username": self.username,
                    "sasl.password": self.password,
                }
            )
        return cfg


def load() -> Settings:
    overrides = {
        logical: v
        for logical in TOPICS
        if (v := _env(f"TOPIC_{logical.upper()}")) is not None
    }
    return Settings(
        role=_env("APP_ROLE", "all") or "all",
        prefix=_env("TOPIC_PREFIX", "zoon_") or "zoon_",
        bus=(_env("BUS", "kafka" if _env("KAFKA_BOOTSTRAP_SERVERS") else "memory") or "memory").lower(),
        bootstrap=_env("KAFKA_BOOTSTRAP_SERVERS"),
        username=_env("KAFKA_USERNAME"),
        password=_env("KAFKA_PASSWORD"),
        security_protocol=_env("KAFKA_SECURITY_PROTOCOL", "SASL_SSL") or "SASL_SSL",
        sasl_mechanism=_env("KAFKA_SASL_MECHANISM", "SCRAM-SHA-512") or "SCRAM-SHA-512",
        auto_offset_reset=_env("KAFKA_AUTO_OFFSET_RESET", "latest") or "latest",
        idempotence=_env_bool("KAFKA_IDEMPOTENCE", False),
        fleet_size=_env_int("FLEET_SIZE", 50),
        ev_share=_env_float("EV_SHARE", 0.3),
        tick_ms=max(1000, _env_int("TICK_MS", 1000)),
        seed=_env_int("SIM_SEED", 2026),
        time_scale=max(0.1, _env_float("SCENARIO_TIME_SCALE", 1.0)),
        demo_reel=_env_bool("DEMO_REEL", False),
        port=_env_int("PORT", 8080),
        log_level=_env("LOG_LEVEL", "INFO") or "INFO",
        topic_overrides=overrides,
    )
