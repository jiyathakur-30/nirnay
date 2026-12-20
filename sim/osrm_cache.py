"""Generate and load cached real OSRM road ETAs/distances for 40 Mumbai pickups.

Queries the self-hosted OSRM server at http://127.0.0.1:5000 once and caches the
results under `sim/osrm_eta_cache.json` so evaluations reproduce deterministically
offline without touching Django or PostgreSQL.
"""

from __future__ import annotations

import json
import urllib.request
from pathlib import Path
from typing import Any

REPO_ROOT = Path(__file__).resolve().parent.parent
HOSPITALS_PATH = REPO_ROOT / "data" / "hospitals.json"
CACHE_PATH = Path(__file__).resolve().parent / "osrm_eta_cache.json"

# 40 diverse Mumbai pickup coordinates spanning South, Central, Western, and Eastern suburbs.
# All lie well inside BBBike Bombay.poly (72.75..73.16 E, 18.84..19.36 N).
MUMBAI_PICKUPS: tuple[tuple[str, str, float, float], ...] = (
    ("S01", "Colaba Causeway", 18.9220, 72.8315),
    ("S02", "Nariman Point", 18.9260, 72.8235),
    ("S03", "Churchgate", 18.9352, 72.8277),
    ("S04", "CST / Fort", 18.9400, 72.8355),
    ("S05", "Marine Drive", 18.9440, 72.8232),
    ("S06", "Girgaon Chowpatty", 18.9545, 72.8125),
    ("S07", "Charni Road", 18.9565, 72.8185),
    ("S08", "Grant Road", 18.9630, 72.8165),
    ("S09", "Byculla Zoo", 18.9790, 72.8350),
    ("S10", "Mazgaon Dock", 18.9690, 72.8450),
    ("S11", "Tardeo Circle", 18.9720, 72.8140),
    ("S12", "Haji Ali", 18.9827, 72.8090),
    ("S13", "Worli Sea Face", 19.0050, 72.8155),
    ("S14", "Lower Parel", 18.9980, 72.8280),
    ("S15", "Parel TT", 19.0030, 72.8415),
    ("S16", "Sewri", 18.9990, 72.8555),
    ("S17", "Wadala", 19.0185, 72.8595),
    ("S18", "Dadar TT", 19.0176, 72.8428),
    ("S19", "Shivaji Park", 19.0270, 72.8385),
    ("S20", "Matunga East", 19.0285, 72.8550),
    ("S21", "Sion Circle", 19.0400, 72.8615),
    ("S22", "Mahim Junction", 19.0410, 72.8415),
    ("S23", "Dharavi", 19.0420, 72.8520),
    ("S24", "Bandra Reclamation", 19.0510, 72.8290),
    ("S25", "Bandra Linking Rd", 19.0600, 72.8362),
    ("S26", "Khar West", 19.0700, 72.8365),
    ("S27", "Santacruz West", 19.0820, 72.8360),
    ("S28", "BKC", 19.0655, 72.8685),
    ("S29", "Kurla West", 19.0725, 72.8790),
    ("S30", "Chembur Naka", 19.0620, 72.8990),
    ("S31", "Vile Parle East", 19.0990, 72.8520),
    ("S32", "Juhu Tara", 19.0985, 72.8265),
    ("S33", "Andheri West", 19.1200, 72.8270),
    ("S34", "Versova", 19.1355, 72.8155),
    ("S35", "Andheri East", 19.1190, 72.8690),
    ("S36", "Ghatkopar East", 19.0860, 72.9080),
    ("S37", "Powai Lake", 19.1190, 72.9050),
    ("S38", "Vikhroli West", 19.1100, 72.9270),
    ("S39", "Bhandup West", 19.1460, 72.9370),
    ("S40", "Mulund West", 19.1720, 72.9460),
)


def load_verified_hospitals() -> list[dict[str, Any]]:
    data = json.loads(HOSPITALS_PATH.read_text(encoding="utf-8"))
    return list(data["hospitals"])


def build_osrm_cache(base_url: str = "http://127.0.0.1:5000", out_path: Path = CACHE_PATH) -> dict[str, Any]:
    hospitals = load_verified_hospitals()
    base = base_url.rstrip("/")
    scenarios_cache: dict[str, Any] = {}

    for sid, label, plat, plon in MUMBAI_PICKUPS:
        routes: dict[str, dict[str, float]] = {}
        for h in hospitals:
            url = (
                f"{base}/route/v1/driving/"
                f"{plon:.6f},{plat:.6f};{h['lon']:.6f},{h['lat']:.6f}"
                "?overview=false"
            )
            with urllib.request.urlopen(url, timeout=10) as resp:
                data = json.loads(resp.read().decode("utf-8"))
            if data.get("code") != "Ok" or not data.get("routes"):
                raise RuntimeError(f"OSRM failed for {sid} -> {h['id']}: {data.get('code')}")
            r = data["routes"][0]
            routes[h["id"]] = {
                "eta_minutes": round(float(r["duration"]) / 60.0, 4),
                "distance_meters": round(float(r["distance"]), 2),
            }
        scenarios_cache[sid] = {
            "label": label,
            "pickup_lat": plat,
            "pickup_lon": plon,
            "routes": routes,
        }

    payload = {
        "source": f"self-hosted OSRM ({base}), BBBike Bombay.osm.pbf (2026-12-19)",
        "eta_disclaimer": "Static free-flow OSM road estimates; no live traffic.",
        "pickup_count": len(MUMBAI_PICKUPS),
        "hospital_count": len(hospitals),
        "scenarios": scenarios_cache,
    }
    out_path.write_text(json.dumps(payload, indent=2), encoding="utf-8")
    return payload


def load_osrm_cache(cache_path: Path = CACHE_PATH) -> dict[str, Any]:
    return json.loads(cache_path.read_text(encoding="utf-8"))


if __name__ == "__main__":
    cache = build_osrm_cache()
    print(f"Cached {cache['pickup_count']} pickups x {cache['hospital_count']} hospitals -> {CACHE_PATH}")
