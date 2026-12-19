import uuid

from django.conf import settings
from django.db import models
from django.db.models import F, Q
from django.utils import timezone

from .status import Status


class RejectRoute(models.TextChoices):
    """Why a batch was returned for correction, and so what the operator does next."""

    WRONG_FILE = "WRONG_FILE", "Wrong file: upload the right one"
    BAD_VALUES = "BAD_VALUES", "Bad values: correct them at the source and upload again"


class Batch(models.Model):
    """One uploaded file, one source pull or one set of pushed records: processed and approved together."""

    class Origin(models.TextChoices):
        UPLOAD = "UPLOAD", "File upload"
        API_SOURCE = "API_SOURCE", "Source system"
        PUSH = "PUSH", "Push API"
        TEST = "TEST", "Connection test"

    id = models.UUIDField(primary_key=True, default=uuid.uuid4, editable=False)
    source = models.ForeignKey("sources.Source", null=True, blank=True, on_delete=models.PROTECT, related_name="batches")
    mapping = models.ForeignKey("sources.Mapping", null=True, blank=True, on_delete=models.PROTECT, related_name="batches")
    origin = models.CharField(max_length=20, choices=Origin.choices, default=Origin.UPLOAD)
    status = models.CharField(max_length=20, choices=Status.choices, default=Status.RECEIVED)
    status_changed_at = models.DateTimeField(default=timezone.now)

    file_name = models.CharField(max_length=255, blank=True)
    file_checksum = models.CharField(max_length=64, blank=True, db_index=True)  # SHA-256, hex
    file_size = models.BigIntegerField(null=True, blank=True)
    file_key = models.CharField(max_length=500, blank=True)  # object key in the file store

    stage_counts = models.JSONField(default=dict, blank=True)
    # What retention removed and when: {"landing"|"staging"|"rejects"|"file": {"at": iso, "rows": n}}. control and
    # loaded are never purged.
    purged = models.JSONField(default=dict, blank=True)
    stop_reason = models.TextField(blank=True)
    batch_hash = models.CharField(max_length=64, blank=True)

    submitted_by = models.ForeignKey(settings.AUTH_USER_MODEL, null=True, blank=True, on_delete=models.PROTECT, related_name="+")
    submitted_at = models.DateTimeField(default=timezone.now, db_index=True)
    decided_by = models.ForeignKey(settings.AUTH_USER_MODEL, null=True, blank=True, on_delete=models.PROTECT, related_name="+")
    decided_at = models.DateTimeField(null=True, blank=True)
    decision_reason = models.TextField(blank=True)
    reject_route = models.CharField(max_length=20, choices=RejectRoute.choices, blank=True)
    # A correction: this upload replaces the held or returned households of an earlier batch.
    parent = models.ForeignKey("self", null=True, blank=True, on_delete=models.PROTECT,
                               related_name="corrections", db_column="parent_batch_id")
    # Where the approved households go. Its connector type picks the code that sends them.
    destination = models.ForeignKey("sources.Destination", null=True, blank=True, on_delete=models.PROTECT,
                                    related_name="batches")

    class Meta:
        db_table = "batch"
        ordering = ["-submitted_at"]
        indexes = [models.Index(fields=["status", "-submitted_at"], name="batch_status_submitted_idx")]
        constraints = [
            models.CheckConstraint(condition=Q(status__in=Status.values), name="batch_status_valid"),
            # Maker-checker, also in the database: whoever sent a batch never decides it.
            models.CheckConstraint(
                condition=Q(decided_by__isnull=True) | Q(submitted_by__isnull=True) | ~Q(decided_by=F("submitted_by")),
                name="batch_maker_checker",
            ),
            models.CheckConstraint(condition=~Q(parent=F("id")), name="batch_not_own_parent"),
            models.CheckConstraint(
                condition=Q(reject_route="") | Q(reject_route__in=RejectRoute.values), name="batch_reject_route_valid",
            ),
        ]

    def __str__(self) -> str:
        return f"{self.pk} {self.status}"


class BatchEvent(models.Model):
    """The batch timeline: every status change and every stage report."""

    class Kind(models.TextChoices):
        STATUS = "STATUS", "Status change"
        STAGE = "STAGE", "Stage report"

    batch = models.ForeignKey(Batch, on_delete=models.PROTECT, related_name="events")
    at = models.DateTimeField(auto_now_add=True)
    kind = models.CharField(max_length=10, choices=Kind.choices)
    from_status = models.CharField(max_length=20, null=True, blank=True)
    to_status = models.CharField(max_length=20, null=True, blank=True)
    actor = models.ForeignKey(settings.AUTH_USER_MODEL, null=True, blank=True, on_delete=models.PROTECT, related_name="+")
    actor_label = models.CharField(max_length=254)
    detail = models.JSONField(default=dict, blank=True)

    class Meta:
        db_table = "batch_event"
        ordering = ["at", "id"]
        indexes = [models.Index(fields=["batch", "id"], name="batch_event_batch_idx")]


class BatchCheckpoint(models.Model):
    """The last chunk done per batch and step, so a retried task continues where it stopped."""

    batch = models.ForeignKey(Batch, on_delete=models.CASCADE, related_name="checkpoints")
    step = models.CharField(max_length=40)
    last_chunk_done = models.IntegerField(default=-1)
    detail = models.JSONField(default=dict, blank=True)
    updated_at = models.DateTimeField(auto_now=True)

    class Meta:
        db_table = "batch_checkpoint"
        constraints = [models.UniqueConstraint(fields=["batch", "step"], name="batch_checkpoint_batch_step_unique")]


class NsrDelivery(models.Model):
    """control.nsr_delivery: one message to the destination, holding up to households_per_message households.

    Built by the load step (pack) from the staged households and stored before anything is sent. The message body is
    not stored: it is rebuilt from staging with the stored message time, so it is the same on every attempt. Every
    attempt reuses message_id. Statuses:
      PENDING               stored, not sent yet (or a failure before the request reached the destination)
      SENDING               an attempt is in progress. Found like this later, the outcome is unknown
      ACCEPTED              the destination acknowledged it
      REJECTED              the destination answered and refused it
      CONFIRMATION_PENDING  it may have reached the destination (timeout or connection lost after sending, 5xx).
                            Never resent automatically: a person checks, then sends again or marks it received
      DELIVERY_FAILED       not sent: retries before sending used up, or a configuration fault (401/403/404, TLS)
      RESEND_REQUESTED      a person asked to send it again; the jobs engine picks it up
    """

    class Status(models.TextChoices):
        PENDING = "PENDING", "Waiting to send"
        SENDING = "SENDING", "Sending"
        ACCEPTED = "ACCEPTED", "Received by NSIPA Registry"
        REJECTED = "REJECTED", "Refused by NSIPA Registry"
        CONFIRMATION_PENDING = "CONFIRMATION_PENDING", "Confirmation pending"
        DELIVERY_FAILED = "DELIVERY_FAILED", "Not sent"
        RESEND_REQUESTED = "RESEND_REQUESTED", "Send again requested"

    id = models.UUIDField(primary_key=True, default=uuid.uuid4, editable=False)
    batch = models.ForeignKey(Batch, on_delete=models.PROTECT, related_name="deliveries")
    destination = models.ForeignKey("sources.Destination", on_delete=models.PROTECT, related_name="deliveries")
    seq = models.IntegerField()  # order within the batch
    idempotency_key = models.CharField(max_length=200, unique=True)
    message_id = models.CharField(max_length=100, unique=True)
    message_timestamp = models.DateTimeField()
    format = models.CharField(max_length=10)  # single | records | array
    household_count = models.IntegerField()
    record_count = models.IntegerField()
    body_bytes = models.IntegerField()
    status = models.CharField(max_length=30, choices=Status.choices, default=Status.PENDING)
    attempt_count = models.IntegerField(default=0)
    retry_budget_from = models.IntegerField(default=0)  # attempts before the last manual resend
    attempts = models.JSONField(default=list, blank=True)  # [{n, at, outcome, http_status, duration_ms, error_code, reason}]
    ack = models.JSONField(null=True, blank=True)
    correlation_id = models.CharField(max_length=200, blank=True)
    last_reason = models.TextField(blank=True)
    reconciliation = models.JSONField(null=True, blank=True)  # a person's check: {at, by, outcome, note}
    manual_resends = models.IntegerField(default=0)
    # Times cct_send_retry sent it again after a failure before it reached the destination.
    auto_resends = models.IntegerField(default=0)
    first_attempt_at = models.DateTimeField(null=True, blank=True)
    last_attempt_at = models.DateTimeField(null=True, blank=True)
    created_at = models.DateTimeField(auto_now_add=True)
    updated_at = models.DateTimeField(auto_now=True)

    class Meta:
        db_table = "nsr_delivery"
        ordering = ["-created_at", "-seq"]
        indexes = [models.Index(fields=["batch", "status"], name="nsr_delivery_batch_status_idx"),
                   models.Index(fields=["-created_at"], name="nsr_delivery_created_idx"),
                   # cct_send_retry looks for DELIVERY_FAILED deliveries across every batch every few minutes.
                   models.Index(fields=["status"], name="nsr_delivery_status_idx")]
        constraints = [
            models.UniqueConstraint(fields=["batch", "seq"], name="nsr_delivery_batch_seq_unique"),
            models.CheckConstraint(condition=Q(status__in=["PENDING", "SENDING", "ACCEPTED", "REJECTED", "CONFIRMATION_PENDING",
                                                           "DELIVERY_FAILED", "RESEND_REQUESTED"]),
                                   name="nsr_delivery_status_valid"),
        ]


class NsrDeliveryHousehold(models.Model):
    """One household in a delivery, with its idempotency key and the destination's answer for it."""

    class Status(models.TextChoices):
        PENDING = "PENDING", "Waiting"
        ACCEPTED = "ACCEPTED", "Received"
        REFUSED = "REFUSED", "Refused"
        CONFIRMATION_PENDING = "CONFIRMATION_PENDING", "Confirmation pending"
        NOT_SENT = "NOT_SENT", "Not sent"

    delivery = models.ForeignKey(NsrDelivery, on_delete=models.CASCADE, related_name="households")
    batch = models.ForeignKey(Batch, on_delete=models.PROTECT, related_name="+")
    position = models.IntegerField()  # order in the message
    serial = models.CharField(max_length=200)
    content_hash = models.CharField(max_length=64)
    idempotency_key = models.CharField(max_length=200, unique=True)  # batch_id:content_hash
    member_count = models.IntegerField()
    status = models.CharField(max_length=30, choices=Status.choices, default=Status.PENDING)
    reason = models.TextField(blank=True)
    correlation_id = models.CharField(max_length=200, blank=True)
    updated_at = models.DateTimeField(auto_now=True)

    class Meta:
        db_table = "nsr_delivery_household"
        ordering = ["delivery", "position"]
        constraints = [models.UniqueConstraint(fields=["batch", "serial"], name="nsr_delivery_household_once")]
