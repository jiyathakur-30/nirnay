"""Self-hosted OSRM HTTP client for NIRNAY backend.

Strictly fails with OSRMUnavailableError on connection errors, timeouts,
HTTP errors, or malformed responses. Never substitutes straight-line distances
or fabricated ETAs (Spec §15.3).
"""

from __future__ import annotations

import json
import math
import urllib.error
import urllib.request
from dataclasses import dataclass
from typing import Iterable, Protocol


class OSRMUnavailableError(RuntimeError):
    """Raised when OSRM cannot supply a valid road route/ETA."""


@dataclass(frozen=True)
class OSRMRoute:
    eta_minutes: float
    distance_meters: float
    geometry: tuple[tuple[float, float], ...]


class HasCoordsAndCode(Protocol):
    code: str
    lat: float
    lon: float


class OSRMClient:
    """Reusable HTTP client targeting self-hosted OSRM `/route/v1/driving/`."""

    def __init__(self, base_url: str, timeout_seconds: float = 5.0) -> None:
        self.base_url = base_url.rstrip("/")
        self.timeout_seconds = float(timeout_seconds)

    def fetch_route(
        self,
        origin_lat: float,
        origin_lon: float,
        dest_lat: float,
        dest_lon: float,
    ) -> OSRMRoute:
        url = (
            f"{self.base_url}/route/v1/driving/"
            f"{origin_lon:.6f},{origin_lat:.6f};{dest_lon:.6f},{dest_lat:.6f}"
            "?overview=full&geometries=geojson"
        )
        req = urllib.request.Request(url, headers={"Accept": "application/json"})
        try:
            with urllib.request.urlopen(req, timeout=self.timeout_seconds) as resp:
                status = getattr(resp, "status", 200)
                if status != 200:
                    raise OSRMUnavailableError(f"OSRM returned HTTP {status}.")
                raw = resp.read().decode("utf-8")
        except OSRMUnavailableError:
            raise
        except (urllib.error.URLError, TimeoutError, OSError) as exc:
            raise OSRMUnavailableError(f"OSRM connection failed: {exc}") from exc

        try:
            data = json.loads(raw)
        except (TypeError, ValueError) as exc:
            raise OSRMUnavailableError(f"OSRM returned invalid JSON: {exc}") from exc

        if not isinstance(data, dict) or data.get("code") != "Ok":
            code = data.get("code") if isinstance(data, dict) else "invalid_payload"
            raise OSRMUnavailableError(f"OSRM routing failed with code '{code}'.")

        routes = data.get("routes")
        if not isinstance(routes, list) or not routes:
            raise OSRMUnavailableError("OSRM response contained no routes.")

        first = routes[0]
        if not isinstance(first, dict):
            raise OSRMUnavailableError("OSRM route entry is not an object.")

        duration_s = first.get("duration")
        distance_m = first.get("distance")
        geom = first.get("geometry")

        if not isinstance(duration_s, (int, float)) or not math.isfinite(duration_s) or duration_s < 0:
            raise OSRMUnavailableError("OSRM route duration is missing or invalid.")
        if not isinstance(distance_m, (int, float)) or not math.isfinite(distance_m) or distance_m < 0:
            raise OSRMUnavailableError("OSRM route distance is missing or invalid.")
        if (
            not isinstance(geom, dict)
            or geom.get("type") != "LineString"
            or not isinstance(geom.get("coordinates"), list)
            or len(geom["coordinates"]) < 2
        ):
            raise OSRMUnavailableError("OSRM route geometry is missing or invalid.")

        coords: list[tuple[float, float]] = []
        for pt in geom["coordinates"]:
            if (
                not isinstance(pt, (list, tuple))
                or len(pt) != 2
                or not all(isinstance(v, (int, float)) and math.isfinite(v) for v in pt)
            ):
                raise OSRMUnavailableError("OSRM geometry contains invalid coordinate.")
            coords.append((float(pt[0]), float(pt[1])))

        return OSRMRoute(
            eta_minutes=float(duration_s) / 60.0,
            distance_meters=float(distance_m),
            geometry=tuple(coords),
        )

    def fetch_routes_for_hospitals(
        self,
        origin_lat: float,
        origin_lon: float,
        hospitals: Iterable[HasCoordsAndCode],
    ) -> dict[str, OSRMRoute]:
        results: dict[str, OSRMRoute] = {}
        for hosp in hospitals:
            results[hosp.code] = self.fetch_route(
                origin_lat=origin_lat,
                origin_lon=origin_lon,
                dest_lat=hosp.lat,
                dest_lon=hosp.lon,
            )
        return results
