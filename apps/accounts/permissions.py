"""Role-based permission for every public endpoint.

Each view declares `required_permissions`, a map from HTTP method to the permission it needs.
A method that is not in the map is refused, and so is a view that declares nothing: deny by default.
"""

from rest_framework.permissions import BasePermission

from apps.audit.service import audit

SAFE_ALIASES = {"HEAD": "GET", "OPTIONS": "GET"}


def required_permission(view, method: str) -> str | None:
    perms = getattr(view, "required_permissions", None) or {}
    return perms.get(method) or perms.get(SAFE_ALIASES.get(method, ""))


class RolePermission(BasePermission):
    message = "Your role does not allow this action."

    def has_permission(self, request, view) -> bool:
        user = request.user
        if user is None or not getattr(user, "is_authenticated", False) or not hasattr(user, "has_app_perm"):
            return False
        perm = required_permission(view, request.method)
        if perm is not None and user.has_app_perm(perm):
            return True
        audit(
            "AUTHZ_DENIED",
            actor=user,
            target_type="endpoint",
            target_id=request.path[:200],
            outcome="DENIED",
            detail={"method": request.method, "needs": perm},
        )
        return False
