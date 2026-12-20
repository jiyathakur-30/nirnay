"""Configure public judge demo access safely without resetting the database.

- Keeps existing accounts intact (never creates demo_* accounts, never deletes users).
- Sets the shared public DEMO_USER_PASSWORD ONLY on:
    dispatcher, crew, hospital_H01, hospital_H02
  and enforces is_staff=False, is_superuser=False on all four.
- Rotates `admin` to private ADMIN_USER_PASSWORD (must differ from DEMO_USER_PASSWORD
  and be at least 12 characters) and revokes existing admin DRF tokens on rotation.
- Locks hospital_H03..hospital_H12 (unusable password unless NON_PUBLIC_HOSPITAL_PASSWORD
  is explicitly set and differs from DEMO_USER_PASSWORD) and revokes their existing tokens.
- Never prints password values to stdout/logs.
"""

from __future__ import annotations

import os

from django.contrib.auth import get_user_model
from django.core.management.base import BaseCommand, CommandError
from django.db import transaction
from rest_framework.authtoken.models import Token

PUBLIC_DEMO_USERNAMES = ("dispatcher", "crew", "hospital_H01", "hospital_H02")
LOCKED_HOSPITAL_CODES = tuple(f"H{i:02d}" for i in range(3, 13))
MIN_ADMIN_PASSWORD_LENGTH = 12


class Command(BaseCommand):
    help = (
        "Safely configure public judge demo accounts, rotate admin password "
        "(revoking old admin tokens), and block public password access on H03..H12."
    )

    def add_arguments(self, parser) -> None:
        parser.add_argument(
            "--dry-run",
            action="store_true",
            help="Validate env vars and report planned account actions without writing to the DB.",
        )

    def handle(self, *args, **options) -> None:
        dry_run = bool(options.get("dry_run"))
        demo_password = os.getenv("DEMO_USER_PASSWORD", "")
        admin_password = os.getenv("ADMIN_USER_PASSWORD", "")
        non_public_hosp_password = os.getenv("NON_PUBLIC_HOSPITAL_PASSWORD", "")

        if not demo_password:
            raise CommandError("DEMO_USER_PASSWORD must be set.")
        if not admin_password:
            raise CommandError("ADMIN_USER_PASSWORD must be set.")
        if admin_password == demo_password:
            raise CommandError("ADMIN_USER_PASSWORD must be different from DEMO_USER_PASSWORD.")
        if len(admin_password) < MIN_ADMIN_PASSWORD_LENGTH:
            raise CommandError(
                f"ADMIN_USER_PASSWORD must be at least {MIN_ADMIN_PASSWORD_LENGTH} characters."
            )
        if non_public_hosp_password and non_public_hosp_password == demo_password:
            raise CommandError(
                "NON_PUBLIC_HOSPITAL_PASSWORD must be different from DEMO_USER_PASSWORD."
            )

        user_model = get_user_model()
        missing_users: list[str] = []
        for uname in (*PUBLIC_DEMO_USERNAMES, "admin"):
            if not user_model.objects.filter(username=uname).exists():
                missing_users.append(uname)
        if missing_users:
            raise CommandError(
                f"Expected existing accounts missing ({', '.join(missing_users)}). "
                "Run seed_demo first."
            )

        if dry_run:
            self.stdout.write(
                "DRY RUN OK: would configure public accounts "
                f"{', '.join(PUBLIC_DEMO_USERNAMES)} (non-admin), rotate admin password "
                "and revoke old tokens if changed, and lock hospital_H03..hospital_H12."
            )
            return

        with transaction.atomic():
            # 1. Public judge accounts (existing accounts, strictly non-admin)
            for uname in PUBLIC_DEMO_USERNAMES:
                user = user_model.objects.select_for_update().get(username=uname)
                changed_fields: list[str] = []
                if user.is_staff:
                    user.is_staff = False
                    changed_fields.append("is_staff")
                if user.is_superuser:
                    user.is_superuser = False
                    changed_fields.append("is_superuser")
                if not user.check_password(demo_password):
                    user.set_password(demo_password)
                    changed_fields.append("password")
                if changed_fields:
                    user.save(update_fields=changed_fields)
                Token.objects.get_or_create(user=user)

            # 2. Private admin account: rotate password and revoke old DRF tokens on change
            admin_user = user_model.objects.select_for_update().get(username="admin")
            admin_rotated = False
            if not admin_user.check_password(admin_password):
                admin_user.set_password(admin_password)
                admin_user.save(update_fields=["password"])
                Token.objects.filter(user=admin_user).delete()
                admin_rotated = True

            # 3. Non-public hospitals H03..H12: block shared public demo password
            locked_count = 0
            for code in LOCKED_HOSPITAL_CODES:
                uname = f"hospital_{code}"
                user = user_model.objects.select_for_update().filter(username=uname).first()
                if user is None:
                    continue
                changed_fields = []
                if user.is_staff:
                    user.is_staff = False
                    changed_fields.append("is_staff")
                if user.is_superuser:
                    user.is_superuser = False
                    changed_fields.append("is_superuser")
                if non_public_hosp_password:
                    if not user.check_password(non_public_hosp_password):
                        user.set_password(non_public_hosp_password)
                        changed_fields.append("password")
                        Token.objects.filter(user=user).delete()
                else:
                    if user.has_usable_password():
                        user.set_unusable_password()
                        changed_fields.append("password")
                        Token.objects.filter(user=user).delete()
                if changed_fields:
                    user.save(update_fields=changed_fields)
                locked_count += 1

        admin_note = "rotated (old tokens revoked)" if admin_rotated else "unchanged (already matches)"
        hosp_mode = "separate password" if non_public_hosp_password else "unusable password + tokens revoked"
        self.stdout.write(
            self.style.SUCCESS(
                f"Demo access configured: public={list(PUBLIC_DEMO_USERNAMES)} (non-admin), "
                f"admin={admin_note}, locked_hospitals={locked_count} ({hosp_mode})."
            )
        )
