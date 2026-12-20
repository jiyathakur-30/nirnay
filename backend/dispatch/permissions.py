"""Role-based and object-level DRF permissions for NIRNAY (Spec §4, §15.2)."""

from __future__ import annotations

from rest_framework.permissions import BasePermission

from dispatch.models import EmergencyCase, Hospital, UserProfile


def get_user_profile(user) -> UserProfile | None:
    if not user or not user.is_authenticated:
        return None
    try:
        return user.profile
    except UserProfile.DoesNotExist:
        return None


def _is_dispatcher_or_admin(user) -> bool:
    if not user or not user.is_authenticated:
        return False
    if user.is_superuser:
        return True
    profile = get_user_profile(user)
    return profile is not None and profile.role in {
        UserProfile.Role.DISPATCHER,
        UserProfile.Role.ADMIN,
    }


class IsDispatcherOrAdmin(BasePermission):
    """Restrict access to Dispatcher and Admin roles."""

    message = "Dispatcher or Admin role required."

    def has_permission(self, request, view) -> bool:
        return _is_dispatcher_or_admin(request.user)


class CanAccessCase(BasePermission):
    """Dispatchers/Admins can access all cases; Hospital users only their assigned hospital's cases."""

    message = "You do not have permission to access this case."

    def has_permission(self, request, view) -> bool:
        return bool(request.user and request.user.is_authenticated)

    def has_object_permission(self, request, view, obj: EmergencyCase) -> bool:
        if _is_dispatcher_or_admin(request.user):
            return True
        profile = get_user_profile(request.user)
        if profile is None:
            return False
        if profile.role == UserProfile.Role.HOSPITAL:
            return (
                obj.selected_hospital_id is not None
                and obj.selected_hospital_id == profile.hospital_id
            )
        return False


class IsHospitalUser(BasePermission):
    """Restrict access strictly to authenticated Hospital users assigned to a hospital."""

    message = "Hospital user role required."

    def has_permission(self, request, view) -> bool:
        profile = get_user_profile(request.user)
        return (
            profile is not None
            and profile.role == UserProfile.Role.HOSPITAL
            and profile.hospital_id is not None
        )


class IsCrewUser(BasePermission):
    """Restrict access strictly to Crew / Attendant role."""

    message = "Crew role required."

    def has_permission(self, request, view) -> bool:
        profile = get_user_profile(request.user)
        return profile is not None and profile.role == UserProfile.Role.CREW


class IsDispatcherAdminOrCrew(BasePermission):
    """Allow Dispatcher, Admin, or Crew roles."""

    message = "Dispatcher, Admin, or Crew role required."

    def has_permission(self, request, view) -> bool:
        if _is_dispatcher_or_admin(request.user):
            return True
        profile = get_user_profile(request.user)
        return profile is not None and profile.role == UserProfile.Role.CREW


class CanAccessHospital(BasePermission):
    """Dispatchers/Admins can view all hospitals; Hospital users only their own hospital."""

    message = "You do not have permission to access another hospital's record."

    def has_permission(self, request, view) -> bool:
        return bool(request.user and request.user.is_authenticated)

    def has_object_permission(self, request, view, obj: Hospital) -> bool:
        if _is_dispatcher_or_admin(request.user):
            return True
        profile = get_user_profile(request.user)
        if profile is None:
            return False
        if profile.role == UserProfile.Role.HOSPITAL:
            return obj.pk == profile.hospital_id
        return False
