from __future__ import annotations

import pytest

from fleetrune.config import Settings
from fleetrune.syncpipe import build

T0 = 1_764_300_000_000  # fixed epoch ms: Sat 28 Nov 2026 ~08:50 IST


@pytest.fixture
def settings() -> Settings:
    return Settings(fleet_size=12, seed=7)


@pytest.fixture
def pipeline(settings: Settings):
    pipe, sim = build(settings)
    t = pipe.run(T0, 20)  # warm-up: fill per-vehicle state
    return pipe, sim, t


def frame(vid: str = "ZN-TRK-001", ts: int = T0, **kw) -> dict:
    base = {
        "vehicle_id": vid, "ts": ts, "lat": 12.95, "lon": 77.70, "speed_kmh": 40.0, "heading_deg": 90.0,
        "odometer_km": 1000.0, "rpm": 1900, "coolant_c": 90.0, "oil_bar": 3.4, "battery_v": 14.1,
        "energy_pct": 70.0, "pack_c": 0.0, "hv_v": 0.0, "dtc": "", "driver_id": "DRV-001",
        "vehicle_class": "HGV", "powertrain": "ICE", "route_id": "peenya__whitefield",
        "schema_version": 1, "source": "fr-sim",
    }
    base.update(kw)
    return base
