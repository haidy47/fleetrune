from __future__ import annotations

FAMILY_TITLES = {
    "engine_thermal": "Engine overheating",
    "oil": "Oil pressure loss",
    "ev_battery": "HV battery thermal risk",
    "energy": "EV range risk",
    "driving": "Unsafe driving pattern",
    "compliance": "Zone rule violation",
    "electrical": "Electrical fault",
}

SEVERITY = {1: "info", 2: "warning", 3: "critical"}


def _bay(bay: dict | None) -> str:
    return f"{bay['name']} ({bay['km']} km)" if bay else "nearest partner workshop"


def _mins(s: float | None) -> str:
    return f"~{max(1, round(s / 60))} min" if s is not None else "soon"


def action(family: str, severity: int, ctx: dict) -> dict:
    bay = ctx.get("bay")
    vid = ctx.get("vehicle_id")
    ttt = ctx.get("ttt_s")
    if family == "engine_thermal":
        if severity >= 3:
            return {
                "ops": f"{vid}: engine over-temperature. Driver told to stop and switch off. "
                       f"Arrange tow or mobile mechanic from {_bay(bay)}.",
                "driver": "STOP SAFELY NOW and switch off the engine. Do not open the radiator cap.",
                "driver_code": "stop_safely",
                "maintenance": "Inspect cooling system: coolant level, fan clutch, thermostat, water pump.",
            }
        return {
            "ops": f"{vid}: coolant will reach 110 °C in {_mins(ttt)}. Driver told to pull over; "
                   f"nearest service {_bay(bay)}.",
            "driver": f"Engine running hot. Ease off and pull over safely within {_mins(ttt)}; "
                      "let the engine idle to cool.",
            "driver_code": "pull_over",
            "maintenance": "Pre-book cooling-system inspection (coolant leak / fan / thermostat).",
        }
    if family == "oil":
        return {
            "ops": f"{vid}: oil pressure falling{'' if severity >= 3 else f', low in {_mins(ttt)}'}. "
                   f"Stop to avoid bearing damage; service at {_bay(bay)}.",
            "driver": "Oil pressure dropping. Pull over and switch off the engine as soon as it is safe.",
            "driver_code": "pull_over",
            "maintenance": "Check for oil leak, oil level and pump; do not restart before inspection.",
        }
    if family == "ev_battery":
        return {
            "ops": f"{vid}: HV battery pack heating{'' if severity >= 3 else f' (limit in {_mins(ttt)})'}. "
                   f"Stop away from buildings, do not charge. EV technician from {_bay(bay)}.",
            "driver": "Battery overheating. Stop in an open area, power down, leave the cabin and "
                      "keep 15 m away.",
            "driver_code": "stop_safely",
            "maintenance": "HV battery thermal inspection: coolant pump, cell temperature spread, BMS log.",
        }
    if family == "energy":
        if ctx.get("status") == "resolved":
            return {"ops": f"{vid}: {ctx.get('detail', 'charged')}. Back in service.", "driver": "",
                    "driver_code": "", "maintenance": ""}
        return {
            "ops": f"{vid}: {ctx.get('detail', 'low charge')}. Re-route to charge at {_bay(bay)}; "
                   "reassign remaining drops if needed.",
            "driver": f"Low battery. Head to {_bay(bay)} to charge; next drops will be reassigned.",
            "driver_code": "reroute_charge",
            "maintenance": "",
        }
    if family == "driving":
        return {
            "ops": f"{ctx.get('driver_id')} on {vid}: {ctx.get('count', 'several')} harsh events "
                   "in 10 min. Coaching notice sent; review at end of shift.",
            "driver": "Several harsh braking or acceleration events. Please keep a safe distance and "
                      "drive smoothly.",
            "driver_code": "slow_down",
            "maintenance": "",
        }
    if family == "compliance":
        if ctx.get("zone_type") == "no_entry":
            return {
                "ops": f"{vid} (HGV) entered {ctx.get('zone_name')}. Driver told to exit by the nearest "
                       "permitted corridor; risk of a fine.",
                "driver": "You are inside a heavy-vehicle no-entry zone. Exit by the nearest permitted road.",
                "driver_code": "exit_zone",
                "maintenance": "",
            }
        return {
            "ops": f"{vid}: {ctx.get('speed', 0):.0f} km/h in {ctx.get('zone_name')} "
                   f"(cap {ctx.get('cap', 25)} km/h). Driver warned.",
            "driver": f"School zone: slow down to {ctx.get('cap', 25)} km/h now.",
            "driver_code": "slow_down",
            "maintenance": "",
        }
    return {"ops": f"{vid}: {ctx.get('detail', 'attention needed')}", "driver": "", "driver_code": "",
            "maintenance": "Inspect the reported fault."}
