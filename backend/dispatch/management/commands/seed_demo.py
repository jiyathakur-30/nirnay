"""Idempotent demo seed command for NIRNAY Phase 2.

Seeds:
- Active ConfigVersion from config/default_v1.json (with SHA-256 hash)
- 12 verified Mumbai hospitals from data/hospitals.json (real names/coords)
- SIMULATED static capabilities, readiness reports, and acceptance priors
- 3 SIMULATED demo ambulances
- Demo RBAC users (dispatcher, admin, crew, hospital_H01..H12) with DRF tokens

Safe to run repeatedly: never deletes data and never creates duplicate rows.
ALL operational values below are synthetic/SIMULATED demonstration data —
not real hospital availability or clinical capability claims.
"""

from __future__ import annotations

import hashlib
import json
import os
from datetime import timedelta

from django.conf import settings
from django.contrib.auth import get_user_model
from django.core.management.base import BaseCommand
from django.db import transaction
from django.utils import timezone
from rest_framework.authtoken.models import Token

from dispatch.models import (
    Ambulance,
    AuditEvent,
    ConfigVersion,
    Hospital,
    HospitalCapability,
    ReadinessReport,
    UserProfile,
)

ALL_TRAUMA_ICU_CAPS = (
    "emergency_dept",
    "trauma_surgery",
    "blood_bank",
    "operation_theatre",
    "icu",
)

# Synthetic capability overrides ONLY for demonstrating filtering rules in prototype demos.
# These do NOT describe real hospital capabilities.
SIMULATED_MISSING_CAPS: dict[str, set[str]] = {
    "H05": {"trauma_surgery"},  # demonstrates baseline trauma exclusion reason
    "H12": {"icu"},             # demonstrates heavy-bleeding ICU escalation later
}

# Synthetic acceptance-prior counts (successes, trials) — strictly SIMULATED.
SIMULATED_PRIORS: dict[str, tuple[int, int]] = {
    "H01": (8, 10),
    "H02": (7, 10),
    "H03": (6, 9),
    "H04": (7, 9),
    "H05": (5, 8),
    "H06": (9, 10),
    "H07": (8, 10),
    "H08": (8, 9),
    "H09": (7, 8),
    "H10": (0, 0),  # cold start example -> Laplace prior 0.50
    "H11": (6, 8),
    "H12": (5, 8),
}

# Synthetic readiness seed (age_minutes, icu_status, specialist_status).
# None = intentionally omit report to exercise missing-readiness UNVERIFIED path.
SIMULATED_READINESS: dict[str, tuple[int, str, str] | None] = {
    "H01": (10, "Green", "Available"),       # LIVE
    "H02": (18, "Amber", "Available"),       # LIVE
    "H03": (12, "Green", "Unavailable"),     # LIVE explicit unavailable (excluded for specialist-req cases)
    "H04": (75, "Green", "Unavailable"),     # STALE unavailable (must NOT exclude)
    "H05": (15, "Green", "Available"),       # LIVE (excluded by simulated missing trauma_surgery)
    "H06": (8, "Green", "Available"),        # LIVE
    "H07": (22, "Amber", "Available"),       # LIVE
    "H08": (14, "Green", "Available"),       # LIVE
    "H09": (240, "Green", "Available"),      # UNVERIFIED (>180 min old)
    "H10": None,                             # UNVERIFIED (no report)
    "H11": (95, "Red", "Available"),         # STALE Red
    "H12": (25, "Unknown", "Available"),     # LIVE Unknown ICU
}

DEMO_AMBULANCES = (
    ("AMB-01", 19.0176, 72.8428),  # Dadar / Parel corridor (SIMULATED)
    ("AMB-02", 19.0600, 72.8362),  # Bandra corridor (SIMULATED)
    ("AMB-03", 19.0860, 72.9080),  # Ghatkopar corridor (SIMULATED)
)


class Command(BaseCommand):
    help = "Idempotently seed NIRNAY verified hospitals and SIMULATED demo records."

    @transaction.atomic
    def handle(self, *args, **options) -> None:
        now = timezone.now()
        config_obj = self._seed_config()
        hospitals = self._seed_hospitals(config_obj.version)
        self._seed_readiness(hospitals, now)
        self._seed_ambulances()
        self._seed_users(hospitals)

        AuditEvent.objects.get_or_create(
            idempotency_key=f"seed_demo:{config_obj.version}",
            defaults={
                "event_type": "DEMO_DATA_SEEDED",
                "actor_label": "seed_demo",
                "object_type": "ConfigVersion",
                "object_id": config_obj.version,
                "timestamp": now,
                "payload": {
                    "hospital_count": len(hospitals),
                    "ambulance_count": len(DEMO_AMBULANCES),
                    "operational_data_status": "SIMULATED",
                },
            },
        )
        self.stdout.write(
            self.style.SUCCESS(
                f"Seed complete (idempotent): config={config_obj.version}, "
                f"hospitals={len(hospitals)}, ambulances={len(DEMO_AMBULANCES)} [SIMULATED operational data]."
            )
        )

    def _seed_config(self) -> ConfigVersion:
        raw_text = settings.MATCHING_CONFIG_PATH.read_text(encoding="utf-8")
        payload = json.loads(raw_text)
        canonical = json.dumps(payload, sort_keys=True, separators=(",", ":")).encode("utf-8")
        digest = hashlib.sha256(canonical).hexdigest()
        version = payload["version"]

        ConfigVersion.objects.exclude(version=version).update(is_active=False)
        obj, _ = ConfigVersion.objects.update_or_create(
            version=version,
            defaults={
                "status": payload.get("status", "PROTOTYPE_ASSUMPTIONS"),
                "payload": payload,
                "sha256": digest,
                "is_active": True,
            },
        )
        return obj

    def _seed_hospitals(self, config_version: str) -> dict[str, Hospital]:
        data = json.loads(settings.HOSPITALS_DATA_PATH.read_text(encoding="utf-8"))
        seeded: dict[str, Hospital] = {}
        for row in data["hospitals"]:
            code = row["id"]
            succ, trials = SIMULATED_PRIORS.get(code, (0, 0))
            hosp, _ = Hospital.objects.update_or_create(
                code=code,
                defaults={
                    "name": row["name"],
                    "short_name": row["short_name"],
                    "sector": row["sector"],
                    "area": row["area"],
                    "ward": row.get("ward", ""),
                    "pincode": row.get("pincode", ""),
                    "address": f"{row['area']}, Mumbai {row.get('pincode', '')}".strip(", "),
                    "lat": float(row["lat"]),
                    "lon": float(row["lon"]),
                    "er_contact_demo": f"DEMO-ER-{code}",
                    "location_source": row["source"],
                    "verified_date": row["verified_date"],
                    "active": True,
                    "prior_successes": succ,
                    "prior_trials": trials,
                    "prior_simulated": True,
                },
            )
            missing = SIMULATED_MISSING_CAPS.get(code, set())
            for cap in ALL_TRAUMA_ICU_CAPS:
                HospitalCapability.objects.update_or_create(
                    hospital=hosp,
                    capability_code=cap,
                    defaults={
                        "is_available": cap not in missing,
                        "source": "SIMULATED_SEED",
                        "config_version": config_version,
                        "simulated": True,
                    },
                )
            seeded[code] = hosp
        return seeded

    def _seed_readiness(self, hospitals: dict[str, Hospital], now) -> None:
        for code, spec in SIMULATED_READINESS.items():
            if spec is None:
                continue
            hosp = hospitals[code]
            if ReadinessReport.objects.filter(hospital=hosp, updated_by="SIMULATED_SEED").exists():
                continue
            age_min, icu_status, spec_status = spec
            ReadinessReport.objects.create(
                hospital=hosp,
                icu_status=icu_status,
                specialist_status=spec_status,
                resource_statuses={},
                reported_at=now - timedelta(minutes=age_min),
                updated_by="SIMULATED_SEED",
                simulated=True,
            )

    def _seed_ambulances(self) -> None:
        for call_sign, lat, lon in DEMO_AMBULANCES:
            Ambulance.objects.update_or_create(
                call_sign=call_sign,
                defaults={
                    "current_lat": lat,
                    "current_lon": lon,
                    "status": "IDLE",
                    "simulated": True,
                },
            )

    def _seed_users(self, hospitals: dict[str, Hospital]) -> None:
        user_model = get_user_model()
        demo_password = os.getenv("DEMO_USER_PASSWORD")
        if not demo_password:
            if not settings.DEBUG:
                raise RuntimeError("DEMO_USER_PASSWORD must be set when DEBUG is False.")
            demo_password = "nirnay-local-demo-only"

        def _ensure_user(
            username: str,
            role: str,
            hospital: Hospital | None = None,
            ambulance: Ambulance | None = None,
            is_staff: bool = False,
        ):
            user, created = user_model.objects.get_or_create(
                username=username,
                defaults={"is_staff": is_staff, "is_superuser": False},
            )
            if created:
                user.set_password(demo_password)
                user.save(update_fields=["password"])
            UserProfile.objects.update_or_create(
                user=user,
                defaults={"role": role, "hospital": hospital, "ambulance": ambulance},
            )
            Token.objects.get_or_create(user=user)

        amb_01 = Ambulance.objects.filter(call_sign="AMB-01").first()
        _ensure_user("dispatcher", UserProfile.Role.DISPATCHER)
        _ensure_user("admin", UserProfile.Role.ADMIN, is_staff=True)
        _ensure_user("crew", UserProfile.Role.CREW, ambulance=amb_01)
        for code, hosp in hospitals.items():
            _ensure_user(f"hospital_{code}", UserProfile.Role.HOSPITAL, hospital=hosp)
