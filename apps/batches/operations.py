"""Scheduled operations the jobs engine asks for: retention and the automatic retry of deliveries that never reached
the destination.

Retention (cct_retention, nightly): the backend says which batches are due and the jobs engine deletes their rows in
the record schemas it owns, then reports back; files are deleted here, because only the backend writes the file
store. Due means: the batch has ended (RECONCILED, REJECTED or STOPPED) at least N days ago, N being the business
setting for that store, and was not purged yet. A PARTIALLY_LOADED batch is never due: its rows may still be sent.
The control and loaded schemas are never purged.

Automatic retry (cct_send_retry, every few minutes): a DELIVERY_FAILED delivery is sent again only when it certainly
never reached the destination: its last attempt was a pre-send failure (connect error, 408, 429, 502, 503) with the
retries used up, or the send step ended before it was attempted at all. A configuration fault (401, 403, 404, TLS) is
left for a person; a CONFIRMATION_PENDING delivery is never touched. Each delivery is retried at most `max_rounds`
times this way.
"""

from __future__ import annotations

from datetime import timedelta

from django.db import transaction
from django.utils import timezone

from apps.audit.service import audit
from apps.settings.service import values as setting_values

from . import filestore
from .models import Batch, BatchEvent, NsrDelivery, NsrDeliveryHousehold
from .status import Status

D = NsrDelivery.Status
H = NsrDeliveryHousehold.Status

ENDED = (Status.RECONCILED, Status.REJECTED, Status.STOPPED)
# store -> the business setting with its days
RETENTION = {
    "landing": "landing_retention_days",
    "rejects": "rejects_retention_days",
    "staging": "staging_retention_days",
    "file": "file_retention_days",
}
ACTOR = "databridge-jobs"


def _due(what: str, limit: int, now=None):
    days = int(setting_values()[RETENTION[what]])
    cutoff = (now or timezone.now()) - timedelta(days=days)
    qs = (Batch.objects.filter(status__in=ENDED, status_changed_at__lte=cutoff).exclude(origin=Batch.Origin.TEST)
          .exclude(purged__has_key=what).order_by("status_changed_at", "id"))
    if what == "file":
        qs = qs.exclude(file_key="")
    return qs[:limit], days


def retention_due(limit: int, now=None) -> dict:
    """{landing|rejects|staging: {days, batches: [ids]}} for the jobs engine (files are purged here)."""
    out = {}
    for what in ("landing", "rejects", "staging"):
        batches, days = _due(what, limit, now)
        out[what] = {"days": days, "batches": [str(b.pk) for b in batches]}
    return out


def record_purge(batch_id, what: str, rows: int) -> tuple[Batch, bool]:
    """The jobs engine removed a batch's rows from one store. Safe to repeat: the first report is kept."""
    if what not in ("landing", "rejects", "staging"):
        raise ValueError("what must be landing, rejects or staging")
    with transaction.atomic():
        batch = Batch.objects.select_for_update().get(pk=batch_id)
        if what in (batch.purged or {}):
            return batch, False
        if batch.status not in ENDED:
            raise ValueError(f"A {batch.status} batch is not purged.")
        batch.purged = {**(batch.purged or {}), what: {"at": timezone.now().isoformat(), "rows": int(rows)}}
        batch.save(update_fields=["purged"])
        BatchEvent.objects.create(batch=batch, kind=BatchEvent.Kind.STAGE, actor_label=ACTOR,
                                  detail={"stage": "retention", "note": f"{rows} {what} rows removed by retention"})
        audit("RETENTION_PURGED", actor_label=ACTOR, origin="jobs", target_type="batch", target_id=str(batch.pk),
              detail={"store": what, "rows": int(rows)})
        return batch, True


def purge_files(limit: int, now=None) -> list[str]:
    """Deletes the stored files that are due. A file already gone counts as deleted."""
    batches, days = _due("file", limit, now)
    done = []
    for b in batches:
        key = b.file_key
        try:
            filestore.delete(key)
        except Exception as e:  # noqa: BLE001 - a missing object is fine; anything else is retried next night
            if "NoSuchKey" not in type(e).__name__ and "404" not in str(e):
                continue
        with transaction.atomic():
            batch = Batch.objects.select_for_update().get(pk=b.pk)
            if "file" in (batch.purged or {}):
                continue
            batch.purged = {**(batch.purged or {}), "file": {"at": timezone.now().isoformat(), "days": days}}
            batch.file_key = ""
            batch.save(update_fields=["purged", "file_key"])
            audit("RETENTION_PURGED", actor_label=ACTOR, origin="jobs", target_type="batch", target_id=str(batch.pk),
                  detail={"store": "file", "days": days})
        done.append(str(b.pk))
    return done


def _retriable(d: NsrDelivery) -> bool:
    if (d.reconciliation or {}).get("outcome") == "CLOSED_NOT_SENT":  # a person closed it: never automatic
        return False
    if d.attempt_count == d.retry_budget_from:  # closed before it was attempted (since it was last queued)
        return True
    last = (d.attempts or [{}])[-1]
    return last.get("outcome") == "RETRY"


def auto_retry(max_rounds: int, limit: int) -> list[NsrDelivery]:
    """Queues the deliveries that never reached the destination for one more round. Returns them."""
    picked = []
    candidates = (NsrDelivery.objects.filter(status=D.DELIVERY_FAILED, auto_resends__lt=max_rounds,
                                             batch__status=Status.PARTIALLY_LOADED)
                  .order_by("created_at", "seq").values_list("pk", flat=True)[: limit * 4])
    for pk in candidates:
        if len(picked) >= limit:
            break
        with transaction.atomic():
            d = NsrDelivery.objects.select_for_update().select_related("destination").get(pk=pk)
            if d.status != D.DELIVERY_FAILED or d.auto_resends >= max_rounds or not _retriable(d):
                continue
            d.status = D.RESEND_REQUESTED
            d.auto_resends += 1
            d.retry_budget_from = d.attempt_count
            d.save(update_fields=["status", "auto_resends", "retry_budget_from", "updated_at"])
            NsrDeliveryHousehold.objects.filter(delivery=d).update(status=H.PENDING, reason="", updated_at=timezone.now())
            BatchEvent.objects.create(batch_id=d.batch_id, kind=BatchEvent.Kind.STAGE, actor_label=ACTOR,
                                      detail={"stage": "delivery", "delivery_id": str(d.pk),
                                              "note": f"Message {d.seq} is sent again automatically: it never reached the "
                                                      f"destination (round {d.auto_resends} of {max_rounds})."})
            audit("NSR_AUTO_RETRY", actor_label=ACTOR, origin="jobs", target_type="delivery", target_id=str(d.pk),
                  detail={"batch": str(d.batch_id), "round": d.auto_resends, "message_id": d.message_id})
            picked.append(d)
    return picked
