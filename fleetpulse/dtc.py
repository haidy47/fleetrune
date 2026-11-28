from __future__ import annotations

DTC = {
    "P0217": {"desc": "Engine coolant over-temperature condition", "component": "cooling system",
              "family": "engine_thermal"},
    "P0524": {"desc": "Engine oil pressure too low", "component": "lubrication system", "family": "oil"},
    "P0A7E": {"desc": "Hybrid/EV battery pack over-temperature", "component": "HV battery thermal system",
              "family": "ev_battery"},
    "P0A80": {"desc": "Replace hybrid/EV battery pack", "component": "HV battery pack", "family": "ev_battery"},
    "P0562": {"desc": "System voltage low", "component": "charging system", "family": "electrical"},
}


def describe(code: str) -> str:
    return DTC.get(code, {}).get("desc", "Unknown code")


def family(code: str) -> str:
    return DTC.get(code, {}).get("family", "other")


def component(code: str) -> str:
    return DTC.get(code, {}).get("component", "unknown")
