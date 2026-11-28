from __future__ import annotations

import argparse
import json
import math
from pathlib import Path

GEO = Path(__file__).resolve().parent.parent / "fleetpulse" / "sim" / "data" / "geo.json"


def ring(z: dict, sides: int = 32) -> list[list[float]]:
    if z["shape"] == "polygon":
        pts = [list(p) for p in z["polygon"]]
    else:
        lat0, lon0 = z["center"]
        r = z["radius_m"]
        dlat = r / 111_320
        dlon = r / (111_320 * math.cos(math.radians(lat0)))
        pts = [[round(lat0 + dlat * math.sin(2 * math.pi * i / sides), 6),
                round(lon0 + dlon * math.cos(2 * math.pi * i / sides), 6)] for i in range(sides)]
    return pts + [pts[0]]


def main() -> None:
    ap = argparse.ArgumentParser()
    ap.add_argument("--geojson", action="store_true")
    ap.add_argument("--wkt", action="store_true")
    ap.add_argument("--type")
    a = ap.parse_args()
    zones = [z for z in json.loads(GEO.read_text())["zones"] if not a.type or z["type"].startswith(a.type)]
    if a.geojson:
        feats = [{"type": "Feature", "properties": {k: z[k] for k in ("id", "name", "type")},
                  "geometry": {"type": "Polygon", "coordinates": [[[lon, lat] for lat, lon in ring(z)]]}}
                 for z in zones]
        print(json.dumps({"type": "FeatureCollection", "features": feats}, indent=1))
    elif a.wkt:
        for z in zones:
            print(z["id"], "POLYGON((" + ", ".join(f"{lon} {lat}" for lat, lon in ring(z)) + "))")
    else:
        for z in zones:
            geom = (f"circle centre {z['center'][0]}, {z['center'][1]} radius {z['radius_m']} m"
                    if z["shape"] == "circle" else "polygon " + " | ".join(f"{p[0]}, {p[1]}" for p in z["polygon"]))
            print(f"{z['id']:<22} {z['type']:<9} {geom}")


if __name__ == "__main__":
    main()
