from __future__ import annotations

import hashlib

SCHEMA_VERSION = 1

VENDOR_TO_CANONICAL: dict[str, str] = {
    "devId": "vehicle_id",
    "tsMs": "ts",
    "lat": "lat",
    "lon": "lon",
    "spdKmh": "speed_kmh",
    "hdgDeg": "heading_deg",
    "odoKm": "odometer_km",
    "engRpm": "rpm",
    "cltC": "coolant_c",
    "oilBar": "oil_bar",
    "batV": "battery_v",
    "energyPct": "energy_pct",
    "packC": "pack_c",
    "hvV": "hv_v",
    "dtc": "dtc",
    "drvId": "driver_id",
    "vClass": "vehicle_class",
    "pwr": "powertrain",
    "routeId": "route_id",
}

CANONICAL_CONSTANTS = {"schema_version": SCHEMA_VERSION, "source": "fr-sim"}

CANONICAL_REQUIRED = ("vehicle_id", "ts", "lat", "lon", "speed_kmh", "powertrain")


def normalise(frame: dict) -> dict:
    out = {canon: frame[vendor] for vendor, canon in VENDOR_TO_CANONICAL.items() if vendor in frame}
    out.update(CANONICAL_CONSTANTS)
    if "_trace" in frame:
        out["_trace"] = frame["_trace"]
    return out


def validate_canonical(msg: dict) -> None:
    missing = [k for k in CANONICAL_REQUIRED if k not in msg]
    if missing:
        raise ValueError(f"telemetry missing fields: {missing}")
    if not (-90 <= float(msg["lat"]) <= 90 and -180 <= float(msg["lon"]) <= 180):
        raise ValueError("lat/lon out of range")


def dtc_list(value: object) -> list[str]:
    if isinstance(value, list):
        return [str(v) for v in value if v]
    if isinstance(value, str):
        return [c.strip() for c in value.split(",") if c.strip()]
    return []


def stable_id(*parts: object, n: int = 12) -> str:
    return hashlib.sha1("|".join(map(str, parts)).encode()).hexdigest()[:n]
