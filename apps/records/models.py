"""Record data, one PostgreSQL schema per stage.

The backend owns these tables (Django migrations); databridge-jobs writes them in bulk with SQLAlchemy Core
through the `jobs_rw` role, which can reach these four schemas and nothing in `control`.
Writes are keyed by batch and row (or household serial), so a repeated chunk never duplicates rows.
"""

from django.db import models
from django.db.models.functions import Now

PROTECT = models.PROTECT


def qualified(schema: str, table: str) -> str:
    # Django quotes db_table as one identifier; this yields "schema"."table".
    return f'{schema}"."{table}'


class RawRow(models.Model):
    """landing.raw_row: the cells exactly as received. Write-once (a trigger refuses UPDATE)."""

    pk = models.CompositePrimaryKey("batch_id", "row_no")
    batch = models.ForeignKey("batches.Batch", on_delete=PROTECT, related_name="+")
    row_no = models.IntegerField()
    raw = models.JSONField()
    file_checksum = models.CharField(max_length=64, blank=True)
    received_at = models.DateTimeField(db_default=Now())

    class Meta:
        db_table = qualified("landing", "raw_row")


class StagedHousehold(models.Model):
    """staging.household: a complete, valid household waiting for approval and load."""

    class Status(models.TextChoices):
        STAGED = "STAGED", "Staged"
        QUEUED = "QUEUED", "Queued"
        ACCEPTED = "ACCEPTED", "Accepted"
        REFUSED = "REFUSED", "Refused"
        CONFIRMATION_PENDING = "CONFIRMATION_PENDING", "Confirmation pending"
        FAILED = "FAILED", "Failed"

    pk = models.CompositePrimaryKey("batch_id", "serial")
    batch = models.ForeignKey("batches.Batch", on_delete=PROTECT, related_name="+")
    serial = models.CharField(max_length=200)
    name = models.CharField(max_length=400, blank=True)
    member_count = models.IntegerField()
    content_hash = models.CharField(max_length=64)
    idempotency_key = models.CharField(max_length=200)
    status = models.CharField(max_length=30, choices=Status.choices, default=Status.STAGED)
    created_at = models.DateTimeField(db_default=Now())

    class Meta:
        db_table = qualified("staging", "household")
        indexes = [models.Index(fields=["batch", "status"], name="stg_household_status_idx")]


class StagedMember(models.Model):
    """staging.member: one valid row of a staged household, mapped to destination codes."""

    pk = models.CompositePrimaryKey("batch_id", "row_no")
    batch = models.ForeignKey("batches.Batch", on_delete=PROTECT, related_name="+")
    row_no = models.IntegerField()
    serial = models.CharField(max_length=200)
    record = models.JSONField()
    content_hash = models.CharField(max_length=64)

    class Meta:
        db_table = qualified("staging", "member")
        indexes = [models.Index(fields=["batch", "serial"], name="stg_member_household_idx")]


class RejectedHousehold(models.Model):
    """rejects.household: a household held whole because at least one member failed."""

    pk = models.CompositePrimaryKey("batch_id", "serial")
    batch = models.ForeignKey("batches.Batch", on_delete=PROTECT, related_name="+")
    serial = models.CharField(max_length=200)
    reason = models.CharField(max_length=60)
    row_count = models.IntegerField()
    failed_rows = models.IntegerField()
    created_at = models.DateTimeField(db_default=Now())

    class Meta:
        db_table = qualified("rejects", "household")


class RejectedRow(models.Model):
    """rejects.row: every row of a held household, with the reason for each."""

    class Outcome(models.TextChoices):
        FAILED = "FAILED", "Failed a rule"
        DUPLICATE = "DUPLICATE", "Duplicate in file"
        HELD = "HELD", "Valid, household held"

    pk = models.CompositePrimaryKey("batch_id", "row_no")
    batch = models.ForeignKey("batches.Batch", on_delete=PROTECT, related_name="+")
    row_no = models.IntegerField()
    serial = models.CharField(max_length=200, blank=True)
    outcome = models.CharField(max_length=20, choices=Outcome.choices)
    issues = models.JSONField(default=list)  # [{rule, field, reason}]
    duplicate_of_row = models.IntegerField(null=True, blank=True)
    raw = models.JSONField()
    created_at = models.DateTimeField(db_default=Now())

    class Meta:
        db_table = qualified("rejects", "row")
        indexes = [models.Index(fields=["batch", "serial"], name="rej_row_household_idx")]


class LoadedRecord(models.Model):
    """loaded.record: one row per person the destination acknowledged. The delivery outcome only (which message,
    which acknowledgement, when), never the person's values. Written by the load step, upserted by batch and row.
    No duplicate check ever runs against this table."""

    pk = models.CompositePrimaryKey("batch_id", "row_no")
    batch = models.ForeignKey("batches.Batch", on_delete=PROTECT, related_name="+")
    row_no = models.IntegerField()
    serial = models.CharField(max_length=200)
    internal_record_id = models.CharField(max_length=200, blank=True)
    destination = models.ForeignKey("sources.Destination", on_delete=PROTECT, related_name="+")
    delivery_id = models.UUIDField()
    idempotency_key = models.CharField(max_length=200)  # the household's key: batch_id + household content hash
    correlation_id = models.CharField(max_length=200, blank=True)
    loaded_at = models.DateTimeField(db_default=Now())

    class Meta:
        db_table = qualified("loaded", "record")
        indexes = [models.Index(fields=["batch", "serial"], name="loaded_record_household_idx")]


class WorkRow(models.Model):
    """staging.work_row: the result of checking one landed row, written per chunk by the transform step.
    A re-run of a chunk overwrites its rows (keyed by batch and row). Removed once the batch leaves LANDED."""

    class Status(models.TextChoices):
        VALID = "VALID", "Passed its own checks"
        FAILED = "FAILED", "Failed a rule"

    pk = models.CompositePrimaryKey("batch_id", "row_no")
    batch = models.ForeignKey("batches.Batch", on_delete=PROTECT, related_name="+")
    row_no = models.IntegerField()
    serial = models.CharField(max_length=200)
    status = models.CharField(max_length=10, choices=Status.choices)
    issues = models.JSONField(default=list)
    warnings = models.JSONField(default=list)
    record = models.JSONField(null=True, blank=True)
    primary_key = models.CharField(max_length=64, null=True, blank=True)  # keyed hash of the duplicate key
    fallback_key = models.CharField(max_length=64, null=True, blank=True)

    class Meta:
        db_table = qualified("staging", "work_row")
        indexes = [models.Index(fields=["batch", "serial", "row_no"], name="stg_work_household_idx")]
