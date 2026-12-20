"""Explicitly guarded demo reset-and-seed command for NIRNAY.

Deletes ONLY NIRNAY demo workflow records (cases, snapshots, decisions,
pre-alerts, fallback proposals, crew events, reliability outcomes, feedback
flags, readiness reports, and audit events) inside a single transaction,
resets demo ambulance route state, and invokes ``seed_demo`` to restore the
exact baseline demo dataset.

Never drops tables or databases, never deletes auth users or password hashes,
and never touches unrelated Docker projects or databases.
"""

from __future__ import annotations

from django.core.management import call_command
from django.core.management.base import BaseCommand, CommandError
from django.db import transaction

from dispatch.models import (
    Ambulance,
    AuditEvent,
    CrewEvent,
    DispatchCandidate,
    DispatchDecision,
    EmergencyCase,
    FallbackProposal,
    HospitalReliabilityOutcome,
    PreAlert,
    RankingSnapshot,
    ReadinessFeedbackFlag,
    ReadinessReport,
)


class Command(BaseCommand):
    help = (
        "Reset NIRNAY demo workflow records and re-seed baseline demo data. "
        "Requires --confirm-reset-demo."
    )

    def add_arguments(self, parser) -> None:
        parser.add_argument(
            "--confirm-reset-demo",
            action="store_true",
            help="Required safety flag confirming deletion of NIRNAY demo workflow records.",
        )

    def handle(self, *args, **options) -> None:
        if not options.get("confirm_reset_demo"):
            raise CommandError(
                "Refusing to reset demo data without --confirm-reset-demo. "
                "This command deletes ONLY NIRNAY demo workflow records "
                "(cases, rankings, pre-alerts, fallback proposals, crew events, "
                "feedback flags, reliability outcomes, readiness reports, and audit events) "
                "and then re-runs seed_demo."
            )

        with transaction.atomic():
            # Delete in strict FK-safe order (PROTECT constraints first).
            # QuerySet.delete() is intentionally used for AuditEvent ONLY inside
            # this explicitly guarded reset command; instance AuditEvent.delete()
            # remains blocked at the application level.
            deleted_counts = {
                "fallback_proposals": FallbackProposal.objects.all().delete()[0],
                "crew_events": CrewEvent.objects.all().delete()[0],
                "reliability_outcomes": HospitalReliabilityOutcome.objects.all().delete()[0],
                "feedback_flags": ReadinessFeedbackFlag.objects.all().delete()[0],
                "pre_alerts": PreAlert.objects.all().delete()[0],
                "dispatch_decisions": DispatchDecision.objects.all().delete()[0],
                "dispatch_candidates": DispatchCandidate.objects.all().delete()[0],
                "audit_events": AuditEvent.objects.all().delete()[0],
                "ranking_snapshots": RankingSnapshot.objects.all().delete()[0],
                "emergency_cases": EmergencyCase.objects.all().delete()[0],
                "readiness_reports": ReadinessReport.objects.all().delete()[0],
            }

            # Clear simulated route progression state on demo ambulances.
            Ambulance.objects.all().update(
                route_geometry=[],
                route_progress_index=0,
                route_progress_pct=0.0,
                route_destination=None,
                status="IDLE",
            )

            # Re-seed baseline verified hospitals, simulated capabilities/readiness/priors,
            # demo ambulances, active config version, and RBAC users.
            call_command("seed_demo", stdout=self.stdout)

        summary = ", ".join(f"{k}={v}" for k, v in deleted_counts.items())
        self.stdout.write(
            self.style.SUCCESS(
                f"Demo reset complete (SIMULATED operational data restored). Cleared: {summary}."
            )
        )
