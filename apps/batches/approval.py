"""Approval: the decision on a checked batch, and the start of cct_load that follows it.

Rules that are not configurable:
- Only a batch awaiting approval can be decided. A second click finds it decided and gets 409, so nothing runs twice.
- The person who sent a batch never decides it (403, audited; also a database check).
- The households must be the ones that were checked: the batch hash is computed again and must match the one
  stored at TRANSFORMED. A mismatch blocks approval (409, audited).
- Return for correction needs a route (WRONG_FILE or BAD_VALUES) and a reason. REJECTED is final for that batch:
  the corrected file comes back as a new batch linked to it.

Approve sets APPROVED, writes the audit entry and records the cct_load run as REQUESTED in one transaction. The
trigger itself is sent after that commit, with the deterministic run ID cct_load__<batch_id>; Airflow refuses a
second run with the same ID, so a retry, the console button or the reconciler can never start the load twice.
If the trigger fails, the batch stays APPROVED and the job_run row says why.
"""

import logging
import time
from dataclasses import dataclass
from datetime import timedelta

from django.conf import settings
from django.db import transaction
from django.db.models import Q
from django.utils import timezone
from rest_framework.exceptions import NotFound, PermissionDenied, ValidationError

from apps.audit.service import audit
from apps.common.exceptions import Conflict
from apps.orchestration.airflow import AirflowError, client
from apps.orchestration.models import JobRun

from . import batch_hash
from .models import Batch, BatchEvent, RejectRoute
from .status import Actor, Status, transition

APPROVE = "APPROVE"
RETURN = "RETURN"
DECISIONS = (APPROVE, RETURN)

# Load runs in these states exist in Airflow (or have finished): never ask again.
STARTED_STATES = (JobRun.State.QUEUED, JobRun.State.RUNNING, JobRun.State.SUCCESS, JobRun.State.FAILED)

BATCH_CHANGED = ("The stored households are not the ones that were checked. This batch cannot be approved; "
                 "return it for correction and upload the file again.")

log = logging.getLogger(__name__)


def load_run_id(batch_id) -> str:
    return f"{settings.AIRFLOW['load_dag_id']}__{batch_id}"


@dataclass
class Denied(Exception):
    """A refused decision. Raised after the transaction, so the audit entry of the refusal is kept."""

    exc: Exception
    code: str
    detail: dict


@dataclass
class Decision:
    batch: Batch
    started: bool | None = None  # APPROVE only: whether cct_load was handed to Airflow
    note: str = ""


def blocker(batch: Batch) -> tuple[str, str] | None:
    """Why this batch cannot be approved now, or None. Checked at decision time, under the row lock."""
    current, households = batch_hash.compute(batch.pk, batch_hash.chunk_rows_for(batch))
    if households == 0:
        return "nothing_to_load", "No household in this batch passed the checks, so there is nothing to approve."
    if not batch.batch_hash or current != batch.batch_hash:
        return "batch_changed", BATCH_CHANGED
    return None


def _deny(code: str, message: str, exc_cls, decision: str) -> Denied:
    exc = exc_cls(message, code=code)
    return Denied(exc=exc, code=code, detail={"decision": decision, "code": code, "reason": message})


def decide(batch_id, user, decision: str, *, route: str = "", reason: str = "", origin: str = "console") -> Decision:
    reason = (reason or "").strip()
    if decision not in DECISIONS:
        raise ValidationError({"decision": [f"Choose one of {', '.join(DECISIONS)}."]})
    if decision == RETURN:
        problems = {}
        if route not in RejectRoute.values:
            problems["route"] = [f"Choose one of {', '.join(RejectRoute.values)}."]
        if not reason:
            problems["reason"] = ["Say what needs correcting."]
        if problems:
            raise ValidationError(problems)

    actor = Actor(user=user, origin=origin)
    try:
        with transaction.atomic():
            batch = Batch.objects.select_for_update().filter(pk=batch_id).first()
            if batch is None:
                raise NotFound("Batch not found.")
            if batch.status != Status.PENDING_APPROVAL:
                raise Conflict(f"This batch was already decided (it is {batch.get_status_display()}).",
                               code="already_decided")
            if batch.submitted_by_id is not None and batch.submitted_by_id == user.pk:
                raise _deny("same_person",
                            "You sent this batch. Another person must decide it.", PermissionDenied, decision)
            if decision == APPROVE:
                why = blocker(batch)
                if why:
                    raise _deny(why[0], why[1], Conflict, decision)
                if batch.destination_id is None:
                    from .ingest import default_destination

                    dest = default_destination(batch.source) if batch.source_id else None
                    if dest is None:
                        raise Conflict("No enabled destination is set for this batch. Ask a Platform Admin to enable one.",
                                       code="no_destination")
                    Batch.objects.filter(pk=batch.pk).update(destination=dest)
                transition(batch.pk, Status.APPROVED, actor, reason=reason, detail={"batch_hash": batch.batch_hash})
                run_id = load_run_id(batch.pk)
                JobRun.objects.get_or_create(
                    run_id=run_id, defaults={"batch": batch, "dag_id": settings.AIRFLOW["load_dag_id"]})
            else:
                transition(batch.pk, Status.REJECTED, actor, reason=reason, detail={"route": route})
                Batch.objects.filter(pk=batch.pk).update(reject_route=route)
    except Denied as d:
        audit("BATCH_APPROVAL_DENIED", actor=user, actor_label=user.email, role=user.role, target_type="batch",
              target_id=str(batch_id), outcome="DENIED", detail=d.detail, origin=origin)
        raise d.exc from None

    batch = Batch.objects.get(pk=batch_id)
    if decision == RETURN:
        return Decision(batch=batch)
    pause = settings.AIRFLOW.get("trigger_delay_seconds", 0)
    if pause:  # test only (chaos test 3): the approval is committed, the trigger not yet sent
        time.sleep(pause)
    started, note = start_load(batch, Actor(user=user, origin=origin))
    return Decision(batch=Batch.objects.get(pk=batch_id), started=started, note=note)


def start_load(batch: Batch, actor: Actor) -> tuple[bool, str]:
    """Asks Airflow for run cct_load__<batch_id> unless it was already handed over. Safe to call any number of times:
    the job_run row is locked while asking, and Airflow refuses a second run with the same ID (409 counts as started).
    """
    if batch.status != Status.APPROVED:
        raise Conflict(f"Only an approved batch can be sent (this one is {batch.get_status_display()}).",
                       code="not_approved")
    dag_id = settings.AIRFLOW["load_dag_id"]
    run_id = load_run_id(batch.pk)
    JobRun.objects.get_or_create(run_id=run_id, defaults={"batch": batch, "dag_id": dag_id})
    with transaction.atomic():
        job = JobRun.objects.select_for_update().get(run_id=run_id)
        if job.state in STARTED_STATES:
            return True, "The send to the NSIPA Registry was already started."
        try:
            result = client().trigger(dag_id, run_id, {"batch_id": str(batch.pk)})
        except AirflowError as e:
            log.warning("cct_load trigger for batch %s failed: %s", batch.pk, str(e)[:300])
            job.state = JobRun.State.TRIGGER_FAILED
            job.last_error = str(e)[:2000]
            job.save(update_fields=["state", "last_error", "updated_at"])
            note = ("The batch is approved, but the jobs engine could not be reached. "
                    "The transfer starts again automatically, or use Start Transfer Again on the batch page.")
            BatchEvent.objects.create(batch=batch, kind=BatchEvent.Kind.STAGE, actor_label=actor.label,
                                      detail={"stage": "load_trigger", "note": note, "run_id": run_id})
            audit("LOAD_TRIGGER_FAILED", actor=actor.user, actor_label=actor.label, role=actor.role,
                  target_type="batch", target_id=str(batch.pk), outcome="FAILURE",
                  detail={"run_id": run_id, "error": str(e)[:300]}, origin=actor.origin)
            return False, note
        job.state = JobRun.State.QUEUED
        job.last_error = ""
        job.save(update_fields=["state", "last_error", "updated_at"])
        BatchEvent.objects.create(
            batch=batch, kind=BatchEvent.Kind.STAGE, actor_label=actor.label,
            detail={"stage": "load_trigger", "run_id": run_id,
                    "note": f"Run {run_id} started" if result.created else f"Run {run_id} was already started"})
        audit("LOAD_TRIGGERED", actor=actor.user, actor_label=actor.label, role=actor.role, target_type="batch",
              target_id=str(batch.pk), detail={"run_id": run_id, "created": result.created}, origin=actor.origin)
    return True, "" if result.created else "The send to the NSIPA Registry was already started."


def reconcile_load_triggers(actor: Actor) -> dict:
    """Approved batches whose cct_load was never handed to Airflow: the trigger failed, or the backend stopped
    between the approval and the trigger. A REQUESTED row younger than the grace period may still be in flight."""
    cfg = settings.AIRFLOW
    cutoff = timezone.now() - timedelta(seconds=cfg["load_trigger_grace_seconds"])
    dag_id = cfg["load_dag_id"]
    started = JobRun.objects.filter(dag_id=dag_id, state__in=STARTED_STATES).values("batch_id")
    fresh = JobRun.objects.filter(dag_id=dag_id, state=JobRun.State.REQUESTED, created_at__gt=cutoff).values("batch_id")
    due = (Batch.objects.filter(status=Status.APPROVED, status_changed_at__lte=cutoff)
           .exclude(Q(pk__in=started) | Q(pk__in=fresh)).order_by("status_changed_at")[: cfg["reconcile_batch_limit"]])
    out = {"checked": 0, "started": [], "failed": []}
    for batch in due:
        out["checked"] += 1
        try:
            ok, _ = start_load(batch, actor)
        except Conflict:  # moved on since it was listed
            continue
        (out["started"] if ok else out["failed"]).append(str(batch.pk))
    retry_dag = cfg["retry_dag_id"]
    lost = JobRun.objects.filter(dag_id=retry_dag).filter(
        Q(state=JobRun.State.TRIGGER_FAILED) | Q(state=JobRun.State.REQUESTED, created_at__lte=cutoff))
    for job in lost.order_by("created_at")[: cfg["reconcile_batch_limit"]]:
        parts = job.run_id.split("__")
        if len(parts) != 3:
            continue
        out["checked"] += 1
        try:
            client().trigger(retry_dag, job.run_id, {"batch_id": str(job.batch_id), "delivery_id": parts[1]})
        except AirflowError as e:
            JobRun.objects.filter(pk=job.pk).update(state=JobRun.State.TRIGGER_FAILED, last_error=str(e)[:2000], updated_at=timezone.now())
            out["failed"].append(job.run_id)
            continue
        JobRun.objects.filter(pk=job.pk).update(state=JobRun.State.QUEUED, last_error="", updated_at=timezone.now())
        out["started"].append(job.run_id)
    return out
