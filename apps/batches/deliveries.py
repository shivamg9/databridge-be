"""Deliveries to a destination (control.nsr_delivery): what the jobs engine stored, sent and was answered, and the two
actions a person takes on a delivery whose outcome is unknown.

The jobs engine owns sending; these functions own the state, so every change is checked here:
- A delivery is sent only from PENDING or RESEND_REQUESTED, and SENDING is recorded before the request leaves.
  A delivery found SENDING later (a worker stopped mid-send) becomes CONFIRMATION_PENDING, never PENDING.
- CONFIRMATION_PENDING is never sent again automatically. A person checks with the registry, then either asks to
  "Send again manually" (a cct_retry run sends it once more, with the same message ID) or marks it received.
"""

from __future__ import annotations

from django.conf import settings
from django.db import transaction
from django.utils import timezone
from rest_framework.exceptions import NotFound, ValidationError

from apps.audit.service import audit
from apps.common.exceptions import Conflict
from apps.orchestration.airflow import AirflowError, client
from apps.orchestration.models import JobRun

from .models import Batch, BatchEvent, NsrDelivery, NsrDeliveryHousehold
from .status import Actor

D = NsrDelivery.Status
H = NsrDeliveryHousehold.Status

SENDABLE = (D.PENDING, D.RESEND_REQUESTED)
# What one attempt's outcome (classified by the connector) means for the delivery and its households.
OUTCOMES = {
    "ACCEPTED": (D.ACCEPTED, H.ACCEPTED),
    "REJECTED": (D.REJECTED, H.REFUSED),
    "UNCERTAIN": (D.CONFIRMATION_PENDING, H.CONFIRMATION_PENDING),
    "FAILED": (D.DELIVERY_FAILED, H.NOT_SENT),
    "RETRY": (D.PENDING, H.PENDING),  # certainly not processed; the engine tries again, or reports final=true
}
MIN_NOTE = 10


def retry_run_id(delivery: NsrDelivery, suffix: str) -> str:
    return f"{settings.AIRFLOW['retry_dag_id']}__{delivery.pk}__{suffix}"


def _locked(delivery_id) -> NsrDelivery:
    d = NsrDelivery.objects.select_for_update().filter(pk=delivery_id).first()
    if d is None:
        raise NotFound("Delivery not found.")
    return d


def _event(batch_id, actor_label: str, note: str, **detail) -> None:
    BatchEvent.objects.create(batch_id=batch_id, kind=BatchEvent.Kind.STAGE, actor_label=actor_label,
                              detail={"stage": "delivery", "note": note, **detail})


# ---- the jobs engine -----------------------------------------------------------------------------------------

def store(batch: Batch, destination_id: int, items: list[dict]) -> tuple[list[NsrDelivery], bool]:
    """Stores a page of packed deliveries. Each delivery is keyed by (batch, seq): one already stored with the same
    idempotency key is left as it is, one with another key is refused (409), so a repeated or resumed pack can never
    create a second set of messages. Pages may come in any number of calls. Returns (this page's deliveries, created)."""
    out, created = [], False
    with transaction.atomic():
        Batch.objects.select_for_update().get(pk=batch.pk)
        have = {d.seq: d for d in NsrDelivery.objects.filter(batch=batch, seq__in=[d["seq"] for d in items])}
        for d in items:
            old = have.get(d["seq"])
            if old is not None:
                if old.idempotency_key != d["idempotency_key"]:
                    raise Conflict(f"Message {d['seq']} of this batch is already stored with other households.",
                                   code="deliveries_differ")
                out.append(old)
                continue
            delivery = NsrDelivery.objects.create(
                batch=batch, destination_id=destination_id, seq=d["seq"], idempotency_key=d["idempotency_key"],
                message_id=d["message_id"], message_timestamp=d["message_timestamp"], format=d["format"],
                household_count=len(d["households"]), record_count=sum(h["member_count"] for h in d["households"]),
                body_bytes=d["body_bytes"])
            NsrDeliveryHousehold.objects.bulk_create([NsrDeliveryHousehold(
                delivery=delivery, batch=batch, position=h["position"], serial=h["serial"], content_hash=h["content_hash"],
                idempotency_key=h["idempotency_key"], member_count=h["member_count"]) for h in d["households"]])
            out.append(delivery)
            created = True
    return out, created


def summary(batch_id) -> dict:
    """Counts for reconciliation, without the households: deliveries and people by status, and the deliveries that
    did not end received (the first 200), so the jobs engine never has to load every delivery."""
    from django.db.models import Count, Sum

    deliveries = NsrDelivery.objects.filter(batch_id=batch_id)
    by_status = dict(deliveries.values_list("status").annotate(n=Count("id")).order_by())
    members = {s: m or 0 for s, m in NsrDeliveryHousehold.objects.filter(batch_id=batch_id).values_list("status")
               .annotate(m=Sum("member_count")).order_by()}
    open_ = list(deliveries.exclude(status=D.ACCEPTED).order_by("seq")
                 .values("id", "seq", "status", "household_count", "record_count", "last_reason")[:200])
    for d in open_:
        d["id"] = str(d["id"])
    return {"deliveries": sum(by_status.values()), "by_status": by_status, "members_by_household_status": members,
            "members": sum(members.values()), "not_received": open_}


def attempt_start(delivery_id) -> NsrDelivery:
    """Records that an attempt is about to leave. Refused unless the delivery may be sent now."""
    with transaction.atomic():
        d = _locked(delivery_id)
        if d.status == D.SENDING:
            raise Conflict("An attempt for this delivery is already in progress or its outcome is unknown.", code="in_flight")
        if d.status not in SENDABLE:
            raise Conflict(f"A {d.status} delivery is not sent again automatically.", code="not_sendable")
        now = timezone.now()
        d.status = D.SENDING
        d.attempt_count += 1
        d.first_attempt_at = d.first_attempt_at or now
        d.last_attempt_at = now
        d.save(update_fields=["status", "attempt_count", "first_attempt_at", "last_attempt_at", "updated_at"])
        return d


def attempt_result(delivery_id, *, outcome: str, final: bool = False, http_status=None, duration_ms=None,
                   error_code: str = "", reason: str = "", ack: dict | None = None,
                   response_excerpt: str | None = None) -> NsrDelivery:
    """The answer to the attempt in progress. RETRY puts the delivery back to PENDING unless final (retries used
    up), which makes it DELIVERY_FAILED."""
    if outcome not in OUTCOMES:
        raise ValidationError({"outcome": [f"Choose one of {', '.join(OUTCOMES)}."]})
    with transaction.atomic():
        d = _locked(delivery_id)
        if d.status != D.SENDING:
            raise Conflict(f"No attempt is in progress for this delivery (it is {d.status}).", code="not_sending")
        status, household = OUTCOMES[outcome]
        if outcome == "RETRY" and final:
            status, household = D.DELIVERY_FAILED, H.NOT_SENT
        now = timezone.now()
        d.attempts = [*d.attempts, {"n": d.attempt_count, "at": now.isoformat(), "outcome": outcome,
                                    "http_status": http_status, "duration_ms": duration_ms,
                                    "error_code": error_code or None, "reason": reason[:300],
                                    # redacted by the jobs engine (no signature, no personal fields)
                                    "response_excerpt": (response_excerpt or "")[:settings.RESPONSE_EXCERPT_MAX_CHARS] or None}]
        d.status = status
        d.last_reason = reason[:1000]
        if ack:
            d.ack = ack
            d.correlation_id = str(ack.get("correlation_id") or d.correlation_id or "")[:200]
        d.save()
        NsrDeliveryHousehold.objects.filter(delivery=d).update(
            status=household, reason="" if household == H.ACCEPTED else reason[:1000],
            correlation_id=d.correlation_id, updated_at=now)
        return d


def close(delivery_id) -> NsrDelivery:
    """Called when the send step has ended: an attempt left SENDING may have reached the destination
    (CONFIRMATION_PENDING); a delivery never attempted was not sent (DELIVERY_FAILED, can be sent again)."""
    with transaction.atomic():
        d = _locked(delivery_id)
        if d.status == D.SENDING:
            d.status, household = D.CONFIRMATION_PENDING, H.CONFIRMATION_PENDING
            d.last_reason = "The send step stopped while this message was being sent; it may have been received."
        elif d.status in SENDABLE:
            d.status, household = D.DELIVERY_FAILED, H.NOT_SENT
            d.last_reason = "The send step ended before this message was sent."
        else:
            return d
        d.save(update_fields=["status", "last_reason", "updated_at"])
        NsrDeliveryHousehold.objects.filter(delivery=d).update(status=household, reason=d.last_reason, updated_at=timezone.now())
        return d


# ---- a person ------------------------------------------------------------------------------------------------

def _note(note: str) -> str:
    note = (note or "").strip()
    if len(note) < MIN_NOTE:
        raise ValidationError({"note": [f"Say what you checked with the NSIPA Registry (at least {MIN_NOTE} characters)."]})
    return note[:300]


def _trigger_retry(d: NsrDelivery, run_id: str, conf: dict, actor: Actor) -> tuple[bool, str]:
    dag_id = settings.AIRFLOW["retry_dag_id"]
    job, _ = JobRun.objects.get_or_create(run_id=run_id, defaults={"batch": d.batch, "dag_id": dag_id})
    try:
        client().trigger(dag_id, run_id, conf)
    except AirflowError as e:
        JobRun.objects.filter(pk=job.pk).update(state=JobRun.State.TRIGGER_FAILED, last_error=str(e)[:2000], updated_at=timezone.now())
        return False, "Saved, but the jobs engine could not be reached. It is picked up when the jobs engine is back."
    JobRun.objects.filter(pk=job.pk, state__in=[JobRun.State.REQUESTED, JobRun.State.TRIGGER_FAILED]).update(
        state=JobRun.State.QUEUED, last_error="", updated_at=timezone.now())
    return True, ""


def send_again(delivery_id, user, *, confirm_not_received: bool, note: str) -> tuple[NsrDelivery, bool, str]:
    if confirm_not_received is not True:
        raise ValidationError({"confirm_not_received": ["Check with the NSIPA Registry first. Send again only if it did not receive this message."]})
    note = _note(note)
    actor = Actor(user=user, origin="console")
    with transaction.atomic():
        d = _locked(delivery_id)
        if d.status not in (D.CONFIRMATION_PENDING, D.DELIVERY_FAILED):
            raise Conflict(f"Only a delivery awaiting confirmation or not sent can be sent again (this one is {d.get_status_display()}).",
                           code="not_resendable")
        previous = d.status
        d.status = D.RESEND_REQUESTED
        d.manual_resends += 1
        d.retry_budget_from = d.attempt_count
        d.reconciliation = {"at": timezone.now().isoformat(), "by": user.email, "outcome": "NOT_RECEIVED", "note": note}
        d.save()
        NsrDeliveryHousehold.objects.filter(delivery=d).update(status=H.PENDING, reason="", updated_at=timezone.now())
        run_id = retry_run_id(d, str(d.manual_resends))
        JobRun.objects.get_or_create(run_id=run_id, defaults={"batch": d.batch, "dag_id": settings.AIRFLOW["retry_dag_id"]})
        _event(d.batch_id, user.email, f"Message {d.seq} will be sent again (checked: not received).", delivery_id=str(d.pk))
        audit("NSR_SEND_AGAIN", actor=user, target_type="delivery", target_id=str(d.pk),
              detail={"batch": str(d.batch_id), "previous_status": previous, "message_id": d.message_id, "note": note})
    started, msg = _trigger_retry(d, run_id, {"batch_id": str(d.batch_id), "delivery_id": str(d.pk)}, actor)
    return NsrDelivery.objects.get(pk=d.pk), started, msg


def mark_received(delivery_id, user, *, note: str, correlation_id: str = "") -> tuple[NsrDelivery, bool, str]:
    note = _note(note)
    actor = Actor(user=user, origin="console")
    with transaction.atomic():
        d = _locked(delivery_id)
        if d.status != D.CONFIRMATION_PENDING:
            raise Conflict(f"Only a delivery awaiting confirmation can be marked as received (this one is {d.get_status_display()}).",
                           code="not_pending")
        d.status = D.ACCEPTED
        if correlation_id:
            d.correlation_id = correlation_id.strip()[:200]
        d.reconciliation = {"at": timezone.now().isoformat(), "by": user.email, "outcome": "ACCEPTED", "note": note}
        d.last_reason = "Marked as received after checking with the NSIPA Registry."
        d.save()
        NsrDeliveryHousehold.objects.filter(delivery=d).update(status=H.ACCEPTED, reason="", correlation_id=d.correlation_id,
                                                               updated_at=timezone.now())
        run_id = retry_run_id(d, "received")
        JobRun.objects.get_or_create(run_id=run_id, defaults={"batch": d.batch, "dag_id": settings.AIRFLOW["retry_dag_id"]})
        _event(d.batch_id, user.email, f"Message {d.seq} marked as received after checking with the NSIPA Registry.",
               delivery_id=str(d.pk))
        audit("NSR_MARKED_RECEIVED", actor=user, target_type="delivery", target_id=str(d.pk),
              detail={"batch": str(d.batch_id), "message_id": d.message_id, "note": note, "correlation_id": d.correlation_id})
    started, msg = _trigger_retry(d, run_id, {"batch_id": str(d.batch_id), "delivery_id": str(d.pk)}, actor)
    return NsrDelivery.objects.get(pk=d.pk), started, msg


CLOSED_NOT_SENT = "CLOSED_NOT_SENT"


def close_not_sent(delivery_id, user, *, note: str) -> NsrDelivery:
    """A person closes a delivery awaiting confirmation as not sent (for example test data sent only to a local
    stub). It becomes "Not sent" with the person's check recorded, is never sent again automatically, and its
    households are NOT_SENT. Only CONFIRMATION_PENDING deliveries; a note is required; audited."""
    note = _note(note)
    with transaction.atomic():
        d = _locked(delivery_id)
        if d.status != D.CONFIRMATION_PENDING:
            raise Conflict(f"Only a delivery awaiting confirmation can be closed as not sent (this one is {d.get_status_display()}).",
                           code="not_pending")
        d.status = D.DELIVERY_FAILED
        d.reconciliation = {"at": timezone.now().isoformat(), "by": user.email, "outcome": CLOSED_NOT_SENT, "note": note}
        d.last_reason = f"Closed as not sent by {user.email}: {note}"[:1000]
        d.save()
        NsrDeliveryHousehold.objects.filter(delivery=d).update(status=H.NOT_SENT, reason=d.last_reason, updated_at=timezone.now())
        _event(d.batch_id, user.email, f"Message {d.seq} closed as not sent: {note}", delivery_id=str(d.pk))
        audit("NSR_CLOSED_NOT_SENT", actor=user, target_type="delivery", target_id=str(d.pk),
              detail={"batch": str(d.batch_id), "message_id": d.message_id, "note": note})
    return NsrDelivery.objects.get(pk=d.pk)
