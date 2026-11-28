from __future__ import annotations

import json
import math
import sys
import time
import urllib.request
from pathlib import Path

OSRM = "https://router.project-osrm.org/route/v1/driving/{coords}?overview=full&geometries=geojson"
OUT = Path(__file__).resolve().parent.parent / "fleetpulse" / "sim" / "data" / "routes.json"

PLACES = {
    "peenya": (13.0285, 77.5197),
    "whitefield": (12.9866, 77.7366),
    "electronic_city": (12.8452, 77.6602),
    "hebbal": (13.0358, 77.5970),
    "yeshwanthpur": (13.0237, 77.5503),
    "koramangala": (12.9352, 77.6245),
    "kengeri": (12.9081, 77.4820),
    "kr_puram": (13.0076, 77.6950),
    "hoskote": (13.0707, 77.7982),
    "airport": (13.1986, 77.7066),
    "majestic": (12.9767, 77.5713),
    "nelamangala": (13.0975, 77.3921),
    "bommasandra": (12.8166, 77.6942),
    "jayanagar": (12.9250, 77.5938),
}

ROUTES = [
    ("peenya", "whitefield"),
    ("electronic_city", "hebbal"),
    ("yeshwanthpur", "koramangala"),
    ("kengeri", "kr_puram"),
    ("hoskote", "peenya"),
    ("airport", "majestic"),
    ("nelamangala", "electronic_city"),
    ("bommasandra", "jayanagar"),
]


def haversine_m(a: tuple[float, float], b: tuple[float, float]) -> float:
    lat1, lon1, lat2, lon2 = map(math.radians, (a[0], a[1], b[0], b[1]))
    h = math.sin((lat2 - lat1) / 2) ** 2 + math.cos(lat1) * math.cos(lat2) * math.sin((lon2 - lon1) / 2) ** 2
    return 2 * 6_371_000 * math.asin(math.sqrt(h))


def thin(points: list[tuple[float, float]], min_gap_m: float = 40.0) -> list[tuple[float, float]]:
    out = [points[0]]
    for p in points[1:-1]:
        if haversine_m(out[-1], p) >= min_gap_m:
            out.append(p)
    out.append(points[-1])
    return out


def fetch(a: str, b: str) -> dict:
    (la1, lo1), (la2, lo2) = PLACES[a], PLACES[b]
    url = OSRM.format(coords=f"{lo1},{la1};{lo2},{la2}")
    req = urllib.request.Request(url, headers={"User-Agent": "fleetpulse-route-builder/1.0"})
    with urllib.request.urlopen(req, timeout=30) as r:
        data = json.load(r)
    if data.get("code") != "Ok":
        raise RuntimeError(f"OSRM error for {a}->{b}: {data.get('code')}")
    route = data["routes"][0]
    pts = [(round(lat, 6), round(lon, 6)) for lon, lat in route["geometry"]["coordinates"]]
    pts = thin(pts)
    return {
        "id": f"{a}__{b}",
        "from": a,
        "to": b,
        "distance_m": round(route["distance"]),
        "duration_s": round(route["duration"]),
        "points": pts,
    }


def main() -> int:
    routes = []
    for a, b in ROUTES:
        print(f"fetching {a} -> {b}", file=sys.stderr)
        routes.append(fetch(a, b))
        time.sleep(1.2)
    OUT.parent.mkdir(parents=True, exist_ok=True)
    OUT.write_text(
        json.dumps(
            {
                "attribution": "Road geometry (c) OpenStreetMap contributors, ODbL 1.0; routed with OSRM.",
                "places": PLACES,
                "routes": routes,
            },
            separators=(",", ":"),
        )
    )
    print(f"wrote {OUT} ({sum(len(r['points']) for r in routes)} points)", file=sys.stderr)
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
