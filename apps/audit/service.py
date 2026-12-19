"""Write audit entries. Callers inside a transaction get the entry in the same transaction."""

from typing import Any

# Keys never written to the audit detail, whatever a caller passes.
SECRET_KEYS = {"password", "token", "access", "refresh", "secret", "authorization", "api_key"}


def _clean(detail: dict[str, Any] | None) -> dict[str, Any]:
    if not detail:
        return {}
    return {k: ("[redacted]" if k.lower() in SECRET_KEYS else v) for k, v in detail.items()}


def audit(
    action: str,
    *,
    actor=None,
    actor_label: str | None = None,
    role: str | None = None,
    target_type: str = "",
    target_id: str = "",
    outcome: str = "SUCCESS",
    detail: dict[str, Any] | None = None,
    origin: str = "console",
):
    from .models import AuditEntry

    user = actor if getattr(actor, "pk", None) is not None and hasattr(actor, "email") else None
    label = actor_label or (user.email if user else getattr(actor, "name", None) or "system")
    return AuditEntry.objects.create(
        actor=user,
        actor_label=str(label)[:254],
        role=role or (user.role if user else getattr(actor, "role", "")),
        action=action,
        target_type=target_type,
        target_id=str(target_id)[:200],
        outcome=outcome,
        detail=_clean(detail),
        origin=getattr(actor, "origin", None) or origin,
    )
