from __future__ import annotations

import json
from pathlib import Path

DATA = Path(__file__).resolve().parent.parent / "fleetpulse" / "sim" / "data"


def at_fraction(points: list[list[float]], frac: float) -> list[float]:
    return points[min(len(points) - 1, int(len(points) * frac))]


def main() -> int:
    routes = {r["id"]: r for r in json.loads((DATA / "routes.json").read_text())["routes"]}
    zones = []

    seen = set()
    for r in routes.values():
        if r["from"] in seen:
            continue
        seen.add(r["from"])
        lat, lon = r["points"][0]
        zones.append({"id": f"depot-{r['from']}", "name": f"{r['from'].replace('_', ' ').title()} Depot",
                      "type": "depot", "shape": "circle", "center": [lat, lon], "radius_m": 400})

    school_spots = [
        ("yeshwanthpur__koramangala", 0.35), ("yeshwanthpur__koramangala", 0.72),
        ("electronic_city__hebbal", 0.55), ("peenya__whitefield", 0.42),
        ("bommasandra__jayanagar", 0.66), ("kengeri__kr_puram", 0.30),
    ]
    for i, (rid, f) in enumerate(school_spots, 1):
        lat, lon = at_fraction(routes[rid]["points"], f)
        zones.append({"id": f"school-{i:02d}", "name": f"School Zone {i:02d}", "type": "school",
                      "shape": "circle", "center": [lat, lon], "radius_m": 300,
                      "rule": {"speed_cap_kmh": 25, "hours": [[7, 0, 18, 0]]}})

    zones.append({
        "id": "noentry-cbd", "name": "CBD Heavy-Vehicle No-Entry Zone", "type": "no_entry",
        "shape": "polygon",
        "polygon": [[12.985, 77.565], [12.985, 77.615], [12.955, 77.615], [12.955, 77.565]],
        "rule": {"vehicle_classes": ["HGV"], "hours": [[0, 0, 23, 59]]},
    })

    bay_spots = [
        ("peenya__whitefield", 0.2, "Peenya Truck Care"), ("peenya__whitefield", 0.8, "Whitefield Service Hub"),
        ("electronic_city__hebbal", 0.25, "Hosur Road Fleet Service"),
        ("airport__majestic", 0.5, "Hebbal North Workshop"),
        ("nelamangala__electronic_city", 0.45, "Mysore Road Service Point"),
        ("kengeri__kr_puram", 0.7, "Old Madras Road EV & Truck Bay"),
        ("hoskote__peenya", 0.35, "KR Puram Heavy Vehicle Centre"),
    ]
    for i, (rid, f, name) in enumerate(bay_spots, 1):
        lat, lon = at_fraction(routes[rid]["points"], f)
        zones.append({"id": f"bay-{i:02d}", "name": name, "type": "service_bay", "shape": "circle",
                      "center": [round(lat + 0.0015, 6), round(lon + 0.0015, 6)], "radius_m": 150,
                      "capabilities": ["ICE", "EV"] if "EV" in name or i % 2 else ["ICE"]})

    out = {"note": "Synthetic points of interest for the FleetPulse simulator; not official data.",
           "zones": zones}
    (DATA / "geo.json").write_text(json.dumps(out, indent=1))
    print(f"wrote {DATA / 'geo.json'} with {len(zones)} zones")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
