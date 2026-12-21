"""Batch statuses and the only table of allowed changes.

Every change goes through `transition()`: checked against TRANSITIONS, made under a row lock in one
transaction together with a batch event and an audit entry. A change the table does not allow is
refused with 409. Asking for the status the batch already has is a no-op, so a retried task is safe.
"""

from dataclasses import dataclass, field
from typing import Any

from django.db import models, transaction
from django.utils import timezone

from apps.audit.service import audit
from apps.common.exceptions import Conflict
from rest_framework.exceptions import NotFound, PermissionDenied


class Status(models.TextChoices):
    RECEIVED = "RECEIVED", "Received"
    LANDED = "LANDED", "Checking"
    TRANSFORMED = "TRANSFORMED", "Checked"
    PENDING_APPROVAL = "PENDING_APPROVAL", "Awaiting approval"
    APPROVED = "APPROVED", "Approved"
    REJECTED = "REJECTED", "Returned for correction"
    LOADING = "LOADING", "Sending"
    ACKNOWLEDGED = "ACKNOWLEDGED", "Received by NSIPA Registry"
    LOADED = "LOADED", "Loaded"
    PARTIALLY_LOADED = "PARTIALLY_LOADED", "Partly loaded"
    RECONCILED = "RECONCILED", "Reconciled"
    STOPPED = "STOPPED", "Stopped"


S = Status
TRANSITIONS: dict[str, frozenset[str]] = {
    S.RECEIVED: frozenset({S.LANDED, S.STOPPED}),
    S.LANDED: frozenset({S.TRANSFORMED, S.STOPPED}),
    S.TRANSFORMED: frozenset({S.PENDING_APPROVAL}),
    S.PENDING_APPROVAL: frozenset({S.APPROVED, S.REJECTED}),
    S.APPROVED: frozenset({S.LOADING, S.STOPPED}),  # STOPPED: withdrawn before any load, Platform Admin only
    S.REJECTED: frozenset(),  # corrected at the source and uploaded again as a new batch
    S.LOADING: frozenset({S.ACKNOWLEDGED, S.PARTIALLY_LOADED, S.STOPPED}),
    S.ACKNOWLEDGED: frozenset({S.LOADED, S.PARTIALLY_LOADED, S.RECONCILED}),
    S.LOADED: frozenset({S.RECONCILED}),
    S.PARTIALLY_LOADED: frozenset({S.RECONCILED}),
    S.RECONCILED: frozenset(),
    S.STOPPED: frozenset(),
}

# Decisions only a person may make, never the jobs engine. Maker-checker applies to them.
HUMAN_DECISIONS = frozenset({S.APPROVED, S.REJECTED})

# Changes only a Platform Admin may make, always with a reason: an approved batch that was never loaded can be
# withdrawn (for example test data that must not reach a real destination). Nothing has been sent at that point.
ADMIN_ONLY = frozenset({(S.APPROVED, S.STOPPED)})


def is_allowed(current: str, target: str) -> bool:
    return target in TRANSITIONS.get(current, frozenset())


@dataclass
class Actor:
    """Who asks for a change: a console user or the jobs engine."""

    user: Any = None
    service: str | None = None
    origin: str = "console"

    @property
    def is_person(self) -> bool:
        return self.user is not None

    @property
    def label(self) -> str:
        return self.user.email if self.user is not None else (self.service or "system")

    @property
    def role(self) -> str:
        return self.user.role if self.user is not None else "SERVICE"


@dataclass
class TransitionResult:
    batch: Any
    changed: bool
    from_status: str | None = None
    extra: dict = field(default_factory=dict)


def transition(
    batch_id,
    to: str,
    actor: Actor,
    *,
    reason: str = "",
    stage_counts: dict | None = None,
    detail: dict | None = None,
) -> TransitionResult:
    from .models import Batch, BatchEvent

    if to not in TRANSITIONS:
        raise Conflict(f"{to} is not a batch status.", code="unknown_status")

    with transaction.atomic():
        batch = Batch.objects.select_for_update().filter(pk=batch_id).first()
        if batch is None:
            raise NotFound("Batch not found.")
        current = batch.status

        if current == to:
            return TransitionResult(batch=batch, changed=False, from_status=current)
        if not is_allowed(current, to):
            raise Conflict(f"A batch cannot go from {current} to {to}.", code="status_not_allowed")
        if (current, to) in ADMIN_ONLY:
            from apps.accounts.roles import Role

            if not actor.is_person or actor.user.role != Role.PLATFORM_ADMIN:
                raise PermissionDenied(f"Only a Platform Admin can move a batch from {current} to {to}.", code="admin_required")
            if not reason.strip():
                raise Conflict("A reason is required.", code="reason_required")
        if to in HUMAN_DECISIONS:
            if not actor.is_person:
                raise PermissionDenied("Only a person can approve or reject a batch.", code="person_required")
            if batch.submitted_by_id is not None and actor.user.pk == batch.submitted_by_id:
                raise PermissionDenied("You sent this batch. Another person must approve it.", code="same_person")
            batch.decided_by = actor.user
            batch.decided_at = timezone.now()
            batch.decision_reason = reason

        batch.status = to
        batch.status_changed_at = timezone.now()
        if to == S.STOPPED:
            batch.stop_reason = reason or batch.stop_reason
        if stage_counts:
            batch.stage_counts = {**(batch.stage_counts or {}), **stage_counts}
        if to == S.TRANSFORMED:
            # What the checks produced. Computed again at decision time; a difference blocks approval.
            from django.conf import settings as dj_settings

            from .batch_hash import CHUNK_KEY, compute

            chunk = int(dj_settings.BATCH_HASH_CHUNK_ROWS)
            batch.batch_hash, _ = compute(batch.pk, chunk)
            batch.stage_counts = {**(batch.stage_counts or {}), CHUNK_KEY: chunk}
        batch.save()

        event_detail = {**(detail or {})}
        if reason:
            event_detail["reason"] = reason[:1000]
        if stage_counts:
            event_detail["stage_counts"] = stage_counts
        BatchEvent.objects.create(
            batch=batch, kind=BatchEvent.Kind.STATUS, from_status=current, to_status=to,
            actor=actor.user, actor_label=actor.label, detail=event_detail,
        )
        audit(
            f"BATCH_{to}", actor=actor.user, actor_label=actor.label, role=actor.role,
            target_type="batch", target_id=str(batch.pk), detail=event_detail, origin=actor.origin,
        )
        return TransitionResult(batch=batch, changed=True, from_status=current)


def record_created(batch, actor: Actor, detail: dict | None = None) -> None:
    """The first status of a batch that was just inserted (call inside the creating transaction)."""
    from .models import BatchEvent

    BatchEvent.objects.create(
        batch=batch, kind=BatchEvent.Kind.STATUS, from_status=None, to_status=batch.status,
        actor=actor.user, actor_label=actor.label, detail=detail or {},
    )
    audit(f"BATCH_{batch.status}", actor=actor.user, actor_label=actor.label, role=actor.role,
          target_type="batch", target_id=str(batch.pk), detail=detail, origin=actor.origin)
