from __future__ import annotations

import pytest

from fleetpulse.bus import KafkaBus
from fleetpulse.config import Settings

pytest.importorskip("confluent_kafka")


def settings(**kw) -> Settings:
    base = {"bus": "kafka", "bootstrap": "127.0.0.1:1", "username": "u", "password": "p"}
    base.update(kw)
    return Settings(**base)


def test_producer_and_consumer_configs_are_valid():
    bus = KafkaBus(settings(), "zoon-test")
    bus.produce("zoon.telemetry", "V1", {"x": 1})
    c = bus.consumer(["zoon.telemetry"], "zoon.cg.test", reset="earliest")
    assert c.poll(0.1) is None
    c.close()


def test_plaintext_protocol_needs_no_credentials():
    s = settings(security_protocol="PLAINTEXT", username=None, password=None)
    assert "sasl.username" not in s.kafka_config()


def test_missing_credentials_fail_fast():
    with pytest.raises(RuntimeError):
        settings(username=None).kafka_config()
    with pytest.raises(RuntimeError):
        settings(bootstrap=None).kafka_config()
