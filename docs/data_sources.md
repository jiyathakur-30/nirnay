# NIRNAY Data Sources & Provenance (Phase 0)

> **Attribution:** Map and road-network data `© OpenStreetMap contributors` ([ODbL](https://www.openstreetmap.org/copyright)). Always display this attribution wherever a map is shown.

## 1. Real vs. Simulated Data Disclosure (Spec §14)

| Data category | Status | Disclosure |
|---|---|---|
| Hospital names & coordinates | Verified manually (`2026-12-20`) | Sourced from OpenStreetMap objects and cross-checked with Wikipedia/Wikidata below. |
| Road network | OpenStreetMap extract (BBBike `Bombay`) | Self-hosted OSRM (`ghcr.io/project-osrm/osrm-backend:v5.27.1`, MLD, `/opt/car.lua`). |
| ETAs & route geometry | Derived static network estimates | Free-flow OSM road speed model; **no live traffic**, no weather/waterlogging feed. |
| Hospital capabilities, readiness, priors, responses, cases, ambulance movement | **SIMULATED** | Not live hospital data and not clinically validated. |

## 2. OSM Extract & OSRM Build Provenance

- **Source URL:** `https://download.bbbike.org/osm/bbbike/Bombay/Bombay.osm.pbf`
- **Boundary polygon URL:** `https://download.bbbike.org/osm/bbbike/Bombay/Bombay.poly`
- **Checksum file URL:** `https://download.bbbike.org/osm/bbbike/Bombay/CHECKSUM.txt`
- **Download date:** `2026-12-20`
- **Upstream `Last-Modified`:** `Sat, 19 Dec 2026 16:19:25 GMT` (internal OSM timestamp: `2026-12-19T00:00:00Z`)
- **File size:** `26,776,086` bytes (`25.54 MB`)
- **MD5 checksum (verified exact match):** `0647ff75a526df9df6371e6719f3a739`
- **Local directory (gitignored):** `D:\nirnay\data\osrm\` (`157.5 MB` total after MLD preprocessing)
- **OSRM image:** `ghcr.io/project-osrm/osrm-backend:v5.27.1` (`sha256:855614a38f464b0558a2ad6eaa7cb8c139f39887da9b38b485ce453c6e6e6124`)
- **Pipeline:** `osrm-extract -p /opt/car.lua` → `osrm-partition` → `osrm-customize` → `osrm-routed --algorithm mld /data/Bombay.osrm`
- **Graph stats:** `2,518,081` raw nodes, `390,268` ways, `307` restrictions, `1,513,072` edge-based graph edges, `409,195` EBG nodes.

## 3. Point-in-Polygon Check Against `Bombay.poly`

`Bombay.poly` is a 4-vertex closed rectangle covering:
- West (`min_lon`): `72.75° E`
- East (`max_lon`): `73.16° E`
- South (`min_lat`): `18.84° N`
- North (`max_lat`): `19.36° N`

Ray-casting point-in-polygon check confirmed **12 / 12 hospitals strictly inside `Bombay.poly`**.

Inward margins (positive = strictly inside polygon edge):

| Edge | Boundary | Extreme Hospital | Value | Inward Margin |
|---|---:|---|---:|---|
| South | `18.84° N` | `H05` Bombay Hospital | `18.940767° N` | `+0.100767°` (~11.22 km inward) |
| North | `19.36° N` | `H11` Fortis Mulund | `19.161440° N` | `+0.198560°` (~22.10 km inward) |
| West | `72.75° E` | `H06` Sir HN Reliance | `72.820205° E` | `+0.070205°` (~7.39 km inward) |
| East | `73.16° E` | `H11` Fortis Mulund | `72.941656° E` | `+0.218344°` (~22.97 km inward) |

## 4. Notable Hospital Verification Notes

- **`H09` — Kokilaben Dhirubhai Ambani Hospital (OSM naming mismatch):** OpenStreetMap `way/150491113` carries the tags `amenity=hospital`, `emergency=yes`, `addr:street="Jai Prakash Road"`, `addr:postcode="400053"`, and `addr:housenumber="Kokilaben Dhirubhai Ambani Hospital,madha near gyan kendra schhool"`, **but** its `name` tag was mistakenly entered as `"sathya udaiyar"` (`operator="sathya"`, `operator:type="public"`, `fixme="strange geometry and name"`). We record the clean official hospital name and keep the verified campus coordinate (`19.131212, 72.824164`), which agrees within ~95 m of English Wikipedia (`pageid 49258534`: `19.131050, 72.825053`).
- **`H10` — Dr. R. N. Cooper Municipal General Hospital (corrected from blood bank):** Replaced the earlier blood-bank node (`node/6881057808`) with the actual main hospital building polygon **`way/356427584`** (`building=hospital`: *"Hinduhridaysamrat Balasaheb Thackeray Medical College and Dr. Rustom Narsi Cooper Municipal General Hospital"*, `19.107745, 72.836221`), cross-checked with Wikidata `Q5167777` (`19.1084, 72.8358`).
- **`H11` — Fortis Hospital, Mulund:** Verified against the hospital building polygon `way/627628780` rather than the nearby bus stop (`node/5940644285`).

## 5. OSRM Road-Snapping Verification (`2026-12-20`)

All 12 coordinates from `data/hospitals.json` were tested against `http://127.0.0.1:5000/nearest/v1/driving/{lon},{lat}?number=1`:

| ID | Hospital | Code | Snap Distance (m) | Snapped Coordinate (lat, lon) | Nearest Road Name |
|---|---|---|---:|---|---|
| `H01` | KEM Hospital | `Ok` | `113.14` | `19.001111, 72.843150` | *(unnamed road)* — large campus centroid |
| `H02` | Sion Hospital | `Ok` | `2.86` | `19.034867, 72.858241` | *(unnamed road)* |
| `H03` | BYL Nair Hospital | `Ok` | `14.19` | `18.972982, 72.822041` | *(unnamed road)* |
| `H04` | Sir JJ Hospital | `Ok` | `2.85` | `18.963893, 72.834741` | *(unnamed road)* |
| `H05` | Bombay Hospital | `Ok` | `19.89` | `18.940596, 72.828301` | *(unnamed road)* |
| `H06` | Sir HN Reliance Hospital | `Ok` | `16.47` | `18.958796, 72.820358` | Sir H N Reliance Hospital Road |
| `H07` | PD Hinduja Hospital | `Ok` | `37.29` | `19.033553, 72.839165` | Lt Prakash Kotnis Path |
| `H08` | Lilavati Hospital | `Ok` | `17.89` | `19.050906, 72.829334` | *(unnamed road)* |
| `H09` | Kokilaben Hospital | `Ok` | `36.31` | `19.130890, 72.824098` | *(unnamed road)* |
| `H10` | Cooper Hospital | `Ok` | `65.20` | `19.107156, 72.836220` | Indravadan Oza Road |
| `H11` | Fortis Mulund | `Ok` | `58.93` | `19.161607, 72.941124` | *(unnamed road)* |
| `H12` | Rajawadi Hospital | `Ok` | `39.81` | `19.078541, 72.901076` | *(unnamed road)* |

**Result:** **12 / 12** snapped successfully (max snap: `113.14 m` at `H01` KEM Hospital, whose `hospital Grounds` polygon centroid sits inside a large campus).

## 6. Bidirectional Route Verification (KEM `H01` ↔ Lilavati `H08`)

Tested with `/route/v1/driving/{lon1},{lat1};{lon2},{lat2}?overview=full&geometries=geojson`:

| Direction | Code | Free-Flow Duration | Distance | Geometry |
|---|---|---:|---:|---|
| `H01` (KEM) → `H08` (Lilavati) | `Ok` | `565.9 s` (`9.43 min`) | `8,074.7 m` (`8.07 km`) | `LineString` (`255` coords) |
| `H08` (Lilavati) → `H01` (KEM) | `Ok` | `545.7 s` (`9.10 min`) | `7,894.9 m` (`7.89 km`) | `LineString` (`237` coords) |

*Reminder: These are static free-flow OSM car-profile estimates, not real-time Mumbai ambulance travel times.*
