import React, { useEffect, useMemo, useRef } from "react";
import L from "leaflet";
import {
  MapContainer,
  Marker,
  Polyline,
  Popup,
  TileLayer,
  Tooltip,
  useMap,
  useMapEvents,
} from "react-leaflet";

const MUMBAI_CENTER = [19.045, 72.86];
const MUMBAI_ZOOM = 11;

function PickupClickHandler({ onSelectPickup }) {
  useMapEvents({
    click(e) {
      onSelectPickup({
        lat: Number(e.latlng.lat.toFixed(6)),
        lon: Number(e.latlng.lng.toFixed(6)),
      });
    },
  });
  return null;
}

function FitRouteController({ routePositions, pickupLat, pickupLon, validPickup, resetCounter }) {
  const map = useMap();
  const prevKeyRef = useRef("");

  useEffect(() => {
    if (resetCounter > 0 && prevKeyRef.current !== `reset:${resetCounter}`) {
      prevKeyRef.current = `reset:${resetCounter}`;
      map.setView(MUMBAI_CENTER, MUMBAI_ZOOM, { animate: false });
      return;
    }

    if (routePositions.length >= 2) {
      const first = routePositions[0];
      const last = routePositions[routePositions.length - 1];
      const key = `route:${routePositions.length}:${first[0].toFixed(4)}:${last[0].toFixed(4)}`;
      if (prevKeyRef.current === key) return;
      prevKeyRef.current = key;

      const pts = validPickup
        ? [[pickupLat, pickupLon], ...routePositions]
        : routePositions;
      const bounds = L.latLngBounds(pts);
      map.fitBounds(bounds, {
        paddingTopLeft: [60, 56],
        paddingBottomRight: [60, 56],
        maxZoom: 14,
        animate: false,
      });
    }
  }, [map, routePositions, pickupLat, pickupLon, validPickup, resetCounter]);

  return null;
}

function makeHospitalIcon(code, variant, isSelected) {
  const classes = ["hosp-badge", `hosp-badge-${variant}`];
  if (isSelected) classes.push("hosp-badge-selected");
  return L.divIcon({
    className: "hosp-icon-wrapper",
    html: `<div class="${classes.join(" ")}">${code}</div>`,
    iconSize: variant === "plan-a" || variant === "plan-b" ? [38, 22] : [32, 18],
    iconAnchor: variant === "plan-a" || variant === "plan-b" ? [19, 11] : [16, 9],
  });
}

function makePickupIcon() {
  return L.divIcon({
    className: "hosp-icon-wrapper",
    html: `<div class="pickup-pin"><span class="pickup-dot"></span></div>`,
    iconSize: [20, 20],
    iconAnchor: [10, 10],
  });
}

function makeAmbulanceIcon(callSign) {
  return L.divIcon({
    className: "hosp-icon-wrapper",
    html: `<div class="amb-badge">${callSign}</div>`,
    iconSize: [48, 20],
    iconAnchor: [24, 10],
  });
}

/**
 * Pick non-overlapping tooltip directions for Pickup, Plan A, and Plan B
 * based on their relative screen positions (lat = north/south, lon = east/west).
 */
function computeLabelDirections(pickup, planA, planB) {
  const dirs = { pickup: "bottom", planA: "top", planB: "right" };
  const pts = [];
  if (pickup) pts.push({ key: "pickup", lat: pickup.lat, lon: pickup.lon });
  if (planA) pts.push({ key: "planA", lat: planA.lat, lon: planA.lon });
  if (planB) pts.push({ key: "planB", lat: planB.lat, lon: planB.lon });

  if (pts.length >= 2) {
    // Sort north-to-south to separate top/bottom cleanly
    const byLat = [...pts].sort((a, b) => b.lat - a.lat);
    dirs[byLat[0].key] = "top";
    dirs[byLat[byLat.length - 1].key] = "bottom";
    if (byLat.length === 3) {
      const mid = byLat[1];
      const othersAvgLon = (byLat[0].lon + byLat[2].lon) / 2;
      dirs[mid.key] = mid.lon < othersAvgLon ? "left" : "right";
    }
  }
  return dirs;
}

function offsetForDirection(dir) {
  if (dir === "top") return [0, -14];
  if (dir === "bottom") return [0, 14];
  if (dir === "left") return [-22, 0];
  return [22, 0];
}

export default function MumbaiMap({
  hospitals,
  pickup,
  onSelectPickup,
  ranking,
  selectedHospitalCode,
  onSelectHospital,
  ambulance,
}) {
  const [resetCounter, setResetCounter] = React.useState(0);

  const {
    planACode,
    planBCode,
    eligibleCodes,
    excludedCodes,
    routePositions,
    routeTarget,
  } = useMemo(() => {
    if (!ranking) {
      return {
        planACode: null,
        planBCode: null,
        eligibleCodes: new Set(),
        excludedCodes: new Set(),
        routePositions: [],
        routeTarget: null,
      };
    }
    const pA = ranking.plan_a?.hospital_code || null;
    const pB = ranking.plan_b?.hospital_code || null;
    const elig = new Set((ranking.eligible || []).map((c) => c.hospital_code));
    const excl = new Set((ranking.excluded || []).map((c) => c.hospital_code));

    const targetCode = selectedHospitalCode || pA;
    const allRows = [...(ranking.eligible || []), ...(ranking.excluded || [])];
    const chosen = allRows.find((r) => r.hospital_code === targetCode);
    const geom = chosen?.route_geometry || [];
    // OSRM returns [lon, lat]; Leaflet expects [lat, lon]
    const positions = geom.map(([lon, lat]) => [lat, lon]);
    return {
      planACode: pA,
      planBCode: pB,
      eligibleCodes: elig,
      excludedCodes: excl,
      routePositions: positions,
      routeTarget: chosen || null,
    };
  }, [ranking, selectedHospitalCode]);

  const pickupLat = Number(pickup.lat);
  const pickupLon = Number(pickup.lon);
  const validPickup = Number.isFinite(pickupLat) && Number.isFinite(pickupLon);

  const labelDirs = useMemo(
    () =>
      computeLabelDirections(
        validPickup ? { lat: pickupLat, lon: pickupLon } : null,
        ranking?.plan_a ? { lat: ranking.plan_a.lat, lon: ranking.plan_a.lon } : null,
        ranking?.plan_b ? { lat: ranking.plan_b.lat, lon: ranking.plan_b.lon } : null
      ),
    [validPickup, pickupLat, pickupLon, ranking]
  );

  const pickupIcon = useMemo(() => makePickupIcon(), []);
  const ambulanceIcon = useMemo(
    () => (ambulance?.call_sign ? makeAmbulanceIcon(ambulance.call_sign) : null),
    [ambulance?.call_sign]
  );
  const ambRoutePositions = useMemo(() => {
    const g = ambulance?.route_geometry || [];
    return g.length >= 2 ? g.map(([lon, lat]) => [lat, lon]) : [];
  }, [ambulance?.route_geometry]);
  const displayRoutePositions =
    ambRoutePositions.length >= 2 &&
    (!selectedHospitalCode || selectedHospitalCode === ambulance?.route_destination_code)
      ? ambRoutePositions
      : routePositions;

  return (
    <section className="map-panel">
      <div className="map-toolbar">
        <div className="legend">
          <span className="legend-item">
            <span className="swatch" style={{ background: "#c8ad7f" }} />
            Plan A
          </span>
          <span className="legend-item">
            <span className="swatch" style={{ background: "#74a0bc" }} />
            Plan B
          </span>
          <span className="legend-item">
            <span className="swatch" style={{ background: "#6da882" }} />
            Eligible
          </span>
          <span className="legend-item">
            <span className="swatch swatch-excluded" />
            Excluded
          </span>
          <span className="legend-item">
            <span className="swatch swatch-pickup" />
            Pickup
          </span>
          <span className="legend-item">
            <span className="swatch-line" />
            Route
          </span>
        </div>
        <div style={{ display: "flex", alignItems: "center", gap: "0.5rem" }}>
          <span>
            {routeTarget
              ? `${routeTarget.hospital_code} · ${routeTarget.hospital_short_name} (${Number(
                  routeTarget.eta_minutes
                ).toFixed(1)} min static)`
              : "Click map to set pickup"}
          </span>
          <button
            type="button"
            className="btn btn-ghost"
            style={{ padding: "0.18rem 0.5rem", fontSize: "11px" }}
            onClick={() => setResetCounter((c) => c + 1)}
          >
            All Mumbai
          </button>
        </div>
      </div>

      <MapContainer
        center={MUMBAI_CENTER}
        zoom={MUMBAI_ZOOM}
        className="map-container"
        scrollWheelZoom
      >
        <TileLayer
          url="https://{s}.tile.openstreetmap.org/{z}/{x}/{y}.png"
          attribution='&copy; <a href="https://www.openstreetmap.org/copyright">OpenStreetMap</a> contributors'
        />
        <PickupClickHandler onSelectPickup={onSelectPickup} />
        <FitRouteController
          routePositions={routePositions}
          pickupLat={pickupLat}
          pickupLon={pickupLon}
          validPickup={validPickup}
          resetCounter={resetCounter}
        />

        {/* Selected OSRM route: dark casing underneath + prominent muted champagne-gold line */}
        {displayRoutePositions.length >= 2 && (
          <>
            <Polyline
              positions={displayRoutePositions}
              pathOptions={{
                color: "#0e1013",
                weight: 9,
                opacity: 0.85,
                lineCap: "round",
                lineJoin: "round",
              }}
            />
            <Polyline
              positions={displayRoutePositions}
              pathOptions={{
                color: "#c8ad7f",
                weight: 5,
                opacity: 0.96,
                lineCap: "round",
                lineJoin: "round",
              }}
            />
          </>
        )}

        {ambulance &&
          ambulanceIcon &&
          Number.isFinite(Number(ambulance.current_lat)) &&
          Number.isFinite(Number(ambulance.current_lon)) &&
          ambRoutePositions.length >= 2 && (
            <Marker
              position={[Number(ambulance.current_lat), Number(ambulance.current_lon)]}
              icon={ambulanceIcon}
              zIndexOffset={950}
            >
              <Tooltip direction="top" offset={[0, -12]} className="hospital-marker-label">
                {ambulance.call_sign} · {Number(ambulance.route_progress_pct || 0).toFixed(0)}% (SIMULATED)
              </Tooltip>
              <Popup>
                <strong>{ambulance.call_sign} (SIMULATED)</strong>
                <br />
                Status: {ambulance.status}
                <br />
                Progress: {Number(ambulance.route_progress_pct || 0).toFixed(0)}% along OSRM route
                <br />
                <em>Not live GPS.</em>
              </Popup>
            </Marker>
          )}

        {validPickup && (
          <Marker position={[pickupLat, pickupLon]} icon={pickupIcon} zIndexOffset={900}>
            <Tooltip
              permanent
              direction={labelDirs.pickup}
              offset={offsetForDirection(labelDirs.pickup)}
              className="role-tag role-tag-pickup"
            >
              Pickup
            </Tooltip>
            <Popup>
              <strong>Pickup</strong>
              <br />
              {pickupLat.toFixed(6)}, {pickupLon.toFixed(6)}
            </Popup>
          </Marker>
        )}

        {hospitals.map((h) => {
          const isA = h.code === planACode;
          const isB = h.code === planBCode;
          const isExcl = excludedCodes.has(h.code);
          const isElig = eligibleCodes.has(h.code);
          const isSel = h.code === selectedHospitalCode;

          let variant = "neutral";
          let zIndex = 200;
          if (isA) {
            variant = "plan-a";
            zIndex = 800;
          } else if (isB) {
            variant = "plan-b";
            zIndex = 700;
          } else if (isElig) {
            variant = "eligible";
            zIndex = 400;
          } else if (isExcl) {
            variant = "excluded";
            zIndex = 300;
          }
          if (isSel) zIndex += 50;

          return (
            <Marker
              key={h.code}
              position={[h.lat, h.lon]}
              icon={makeHospitalIcon(h.code, variant, isSel)}
              zIndexOffset={zIndex}
              eventHandlers={{
                click: () => onSelectHospital(h.code),
              }}
            >
              {isA && (
                <Tooltip
                  permanent
                  direction={labelDirs.planA}
                  offset={offsetForDirection(labelDirs.planA)}
                  className="role-tag role-tag-plan-a"
                >
                  Plan A · {h.short_name}
                </Tooltip>
              )}
              {isB && (
                <Tooltip
                  permanent
                  direction={labelDirs.planB}
                  offset={offsetForDirection(labelDirs.planB)}
                  className="role-tag role-tag-plan-b"
                >
                  Plan B · {h.short_name}
                </Tooltip>
              )}
              {!isA && !isB && (
                <Tooltip direction="top" offset={[0, -10]} className="hospital-marker-label">
                  {h.code} · {h.short_name}
                  {isExcl ? " (Excluded)" : ""}
                </Tooltip>
              )}
              <Popup>
                <strong>
                  {h.code} · {h.name}
                </strong>
                <br />
                {h.area}
                <br />
                {h.lat.toFixed(5)}, {h.lon.toFixed(5)}
                <br />
                <em>Readiness &amp; capabilities: SIMULATED</em>
              </Popup>
            </Marker>
          );
        })}
      </MapContainer>
    </section>
  );
}
