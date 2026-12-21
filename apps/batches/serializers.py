from drf_spectacular.utils import extend_schema_field
from rest_framework import serializers

from .models import Batch, BatchCheckpoint, BatchEvent, NsrDelivery, NsrDeliveryHousehold


class BatchSerializer(serializers.ModelSerializer):
    status_label = serializers.CharField(source="get_status_display", read_only=True)
    origin_label = serializers.CharField(source="get_origin_display", read_only=True)
    source_name = serializers.CharField(source="source.name", read_only=True, allow_null=True, default=None)
    submitted_by = serializers.CharField(source="submitted_by.email", read_only=True, allow_null=True, default=None)
    decided_by = serializers.CharField(source="decided_by.email", read_only=True, allow_null=True, default=None)

    class Meta:
        model = Batch
        fields = ["id", "source", "source_name", "mapping", "origin", "origin_label", "status", "status_label",
                  "status_changed_at", "file_name", "file_checksum", "file_size", "stage_counts", "stop_reason",
                  "submitted_by", "submitted_at", "decided_by", "decided_at", "decision_reason", "reject_route",
                  "parent_batch_id", "destination_name"]
        read_only_fields = fields

    parent_batch_id = serializers.UUIDField(source="parent_id", read_only=True, allow_null=True)
    destination_name = serializers.CharField(source="destination.name", read_only=True, allow_null=True, default=None)


class BatchEventSerializer(serializers.ModelSerializer):
    class Meta:
        model = BatchEvent
        fields = ["id", "at", "kind", "from_status", "to_status", "actor_label", "detail"]
        read_only_fields = fields


class CheckpointSerializer(serializers.ModelSerializer):
    class Meta:
        model = BatchCheckpoint
        fields = ["step", "last_chunk_done", "detail", "updated_at"]
        read_only_fields = ["step", "updated_at"]


class StatusChangeSerializer(serializers.Serializer):
    to = serializers.CharField(max_length=20)
    reason = serializers.CharField(max_length=2000, required=False, allow_blank=True, default="")
    stage_counts = serializers.DictField(required=False, default=dict)
    detail = serializers.DictField(required=False, default=dict)


class StatusChangeResultSerializer(serializers.Serializer):
    changed = serializers.BooleanField()
    from_status = serializers.CharField(allow_null=True)
    batch = BatchSerializer()


class TimelineStageSerializer(serializers.Serializer):
    status = serializers.CharField()
    label = serializers.CharField()
    note = serializers.CharField()
    state = serializers.ChoiceField(choices=["done", "current", "running", "stopped", "waiting"])
    at = serializers.DateTimeField(allow_null=True)


class RejectReasonSerializer(serializers.Serializer):
    rule = serializers.CharField()
    label = serializers.CharField()
    rows = serializers.IntegerField()
    households = serializers.IntegerField()
    example = serializers.CharField(allow_null=True)
    first_row = serializers.IntegerField(allow_null=True)


class CorrectionSerializer(serializers.Serializer):
    id = serializers.UUIDField()
    parent_batch_id = serializers.UUIDField(allow_null=True)
    status = serializers.CharField()
    status_label = serializers.CharField()
    file_name = serializers.CharField(allow_blank=True)
    submitted_at = serializers.DateTimeField()
    households = serializers.IntegerField(help_text="Households of the first batch this correction brings back.")


class CorrectionsAccountSerializer(serializers.Serializer):
    root_batch_id = serializers.UUIDField(help_text="The first batch of the chain.")
    households_first = serializers.IntegerField()
    accepted_first = serializers.IntegerField(help_text="Households of the first batch that passed (0 if it was returned).")
    to_correct = serializers.IntegerField()
    corrections = CorrectionSerializer(many=True)
    still_open = serializers.IntegerField()


class LoadRunSerializer(serializers.Serializer):
    run_id = serializers.CharField()
    state = serializers.CharField()
    last_error = serializers.CharField(allow_blank=True)
    updated_at = serializers.DateTimeField()


class BatchDetailSerializer(BatchSerializer):
    """One batch for its page: stage counts, the stage timeline and the reject reasons grouped by rule."""

    timeline = serializers.SerializerMethodField()
    reject_reasons = serializers.SerializerMethodField()
    can_restart = serializers.SerializerMethodField()

    class Meta(BatchSerializer.Meta):
        fields = BatchSerializer.Meta.fields + ["timeline", "reject_reasons", "can_restart", "corrections",
                                                "load_run", "can_start_load"]
        read_only_fields = fields

    corrections = serializers.SerializerMethodField()
    load_run = serializers.SerializerMethodField()
    can_start_load = serializers.SerializerMethodField()

    @extend_schema_field(CorrectionsAccountSerializer())
    def get_corrections(self, obj):
        from .corrections import account

        return CorrectionsAccountSerializer(account(obj)).data

    def _load_run(self, obj):
        from apps.orchestration.models import JobRun

        from .approval import load_run_id

        return JobRun.objects.filter(run_id=load_run_id(obj.pk)).first()

    @extend_schema_field(LoadRunSerializer(allow_null=True))
    def get_load_run(self, obj):
        job = self._load_run(obj)
        return LoadRunSerializer(job).data if job else None

    @extend_schema_field(serializers.BooleanField())
    def get_can_start_load(self, obj) -> bool:
        """Approved, and cct_load was never handed to Airflow (the trigger failed or did not happen)."""
        from .approval import STARTED_STATES

        job = self._load_run(obj)
        return obj.status == "APPROVED" and (job is None or job.state not in STARTED_STATES)

    @extend_schema_field(TimelineStageSerializer(many=True))
    def get_timeline(self, obj):
        from .report import timeline

        return TimelineStageSerializer(timeline(obj), many=True).data

    @extend_schema_field(RejectReasonSerializer(many=True))
    def get_reject_reasons(self, obj):
        from .report import reject_reasons

        return RejectReasonSerializer(reject_reasons(obj.pk), many=True).data

    @extend_schema_field(serializers.BooleanField())
    def get_can_restart(self, obj) -> bool:
        from apps.orchestration.models import JobRun

        return obj.status == "RECEIVED" and bool(obj.file_key) and not obj.job_runs.exclude(state=JobRun.State.FAILED).exists()


class UploadRequestSerializer(serializers.Serializer):
    source = serializers.SlugField(help_text="The source code, e.g. nassco-nsr.")
    file = serializers.FileField()
    parent_batch_id = serializers.UUIDField(required=False, allow_null=True,
                                            help_text="For a corrected file: the batch it corrects.")


class UploadResultSerializer(serializers.Serializer):
    batch = BatchSerializer()
    started = serializers.BooleanField()
    note = serializers.CharField(allow_blank=True)


class StartResultSerializer(serializers.Serializer):
    started = serializers.BooleanField()
    note = serializers.CharField(allow_blank=True)


class InternalDestinationSerializer(serializers.Serializer):
    id = serializers.IntegerField()
    code = serializers.CharField()
    name = serializers.CharField()
    connector_type = serializers.CharField()
    endpoint = serializers.CharField(allow_blank=True)
    enabled = serializers.BooleanField()
    config = serializers.DictField()


class InternalBatchSerializer(BatchSerializer):
    """The batch as the jobs engine sees it: also where its file is stored and where it goes."""

    source_code = serializers.CharField(source="source.code", read_only=True, allow_null=True, default=None)
    destination = InternalDestinationSerializer(read_only=True, allow_null=True)

    class Meta(BatchSerializer.Meta):
        fields = BatchSerializer.Meta.fields + ["source_code", "file_key", "destination"]
        read_only_fields = fields


class DecisionRequestSerializer(serializers.Serializer):
    decision = serializers.ChoiceField(choices=["APPROVE", "RETURN"])
    route = serializers.ChoiceField(choices=["WRONG_FILE", "BAD_VALUES"], required=False, allow_blank=True,
                                    help_text="Required to return for correction.")
    reason = serializers.CharField(required=False, allow_blank=True, max_length=2000,
                                   help_text="Required to return for correction.")


class DecisionResultSerializer(serializers.Serializer):
    batch = BatchSerializer()
    load_started = serializers.BooleanField(allow_null=True, help_text="Approve only: cct_load was handed to Airflow.")
    note = serializers.CharField(allow_blank=True)


class SampleColumnSerializer(serializers.Serializer):
    name = serializers.CharField()
    label = serializers.CharField()


class SampleRowSerializer(serializers.Serializer):
    row_no = serializers.IntegerField()
    household = serializers.CharField()
    values = serializers.DictField(help_text="Masked values by field name.")


class ApprovalViewSerializer(serializers.Serializer):
    """What the approver sees: the batch and its file, counts, reasons and a masked sample of people."""

    batch = BatchSerializer()
    counts = serializers.DictField()
    reject_reasons = RejectReasonSerializer(many=True)
    sample_columns = SampleColumnSerializer(many=True)
    sample = SampleRowSerializer(many=True)
    is_uploader = serializers.BooleanField(help_text="The current user sent this batch, so cannot decide it.")
    can_decide = serializers.BooleanField()


class DeliverySerializer(serializers.ModelSerializer):
    """One message to the destination, for Send History. Never the payload."""

    status_label = serializers.CharField(source="get_status_display", read_only=True)
    batch_file_name = serializers.CharField(source="batch.file_name", read_only=True)
    destination_name = serializers.CharField(source="destination.name", read_only=True)
    households = serializers.SerializerMethodField()
    can_send_again = serializers.SerializerMethodField()
    can_mark_received = serializers.SerializerMethodField()

    class Meta:
        model = NsrDelivery
        fields = ["id", "batch", "batch_file_name", "destination_name", "seq", "message_id", "format", "status",
                  "status_label", "household_count", "record_count", "body_bytes", "households", "attempt_count",
                  "first_attempt_at", "last_attempt_at", "last_reason", "correlation_id", "reconciliation",
                  "manual_resends", "created_at", "updated_at", "can_send_again", "can_mark_received"]
        read_only_fields = fields

    @extend_schema_field(serializers.ListField(child=serializers.CharField()))
    def get_households(self, obj) -> list[str]:
        """Household serials in message order."""
        return [h.serial for h in obj.households.all()]

    @extend_schema_field(serializers.BooleanField())
    def get_can_send_again(self, obj) -> bool:
        return obj.status in (NsrDelivery.Status.CONFIRMATION_PENDING, NsrDelivery.Status.DELIVERY_FAILED)

    @extend_schema_field(serializers.BooleanField())
    def get_can_mark_received(self, obj) -> bool:
        return obj.status == NsrDelivery.Status.CONFIRMATION_PENDING


class DeliveryAttemptSerializer(serializers.Serializer):
    n = serializers.IntegerField()
    at = serializers.CharField()
    outcome = serializers.CharField()
    http_status = serializers.IntegerField(allow_null=True)
    duration_ms = serializers.IntegerField(allow_null=True)
    error_code = serializers.CharField(allow_null=True)
    reason = serializers.CharField(allow_blank=True)
    response_excerpt = serializers.CharField(allow_null=True, required=False,
                                             help_text="What NSIPA Registry answered: at most a few KB, no signature, no personal fields")


class DeliveryDetailSerializer(DeliverySerializer):
    attempts = DeliveryAttemptSerializer(many=True, read_only=True)
    ack = serializers.JSONField(read_only=True, allow_null=True, help_text="The acknowledgement fields, redacted")

    class Meta(DeliverySerializer.Meta):
        fields = DeliverySerializer.Meta.fields + ["attempts", "ack"]
        read_only_fields = fields


class SendAgainSerializer(serializers.Serializer):
    confirm_not_received = serializers.BooleanField(help_text="You checked with the NSIPA Registry: it did not receive this message.")
    note = serializers.CharField(max_length=300, help_text="What you checked (at least 10 characters).")


class MarkReceivedSerializer(serializers.Serializer):
    note = serializers.CharField(max_length=300, help_text="What you checked (at least 10 characters).")
    correlation_id = serializers.CharField(max_length=200, required=False, allow_blank=True)


class DeliveryActionResultSerializer(serializers.Serializer):
    delivery = DeliverySerializer()
    started = serializers.BooleanField(help_text="The jobs engine was asked to act on it.")
    note = serializers.CharField(allow_blank=True)


# ---- internal: what the jobs engine sends and reads ------------------------------------------------------------

class InternalDeliveryHouseholdSerializer(serializers.ModelSerializer):
    class Meta:
        model = NsrDeliveryHousehold
        fields = ["position", "serial", "content_hash", "idempotency_key", "member_count", "status", "reason", "correlation_id"]
        read_only_fields = ["status", "reason", "correlation_id"]
        # Uniqueness is the database's job; a repeated store must reach store(), which returns what is there.
        extra_kwargs = {"idempotency_key": {"validators": []}}


class InternalDeliverySerializer(serializers.ModelSerializer):
    households = InternalDeliveryHouseholdSerializer(many=True)

    class Meta:
        model = NsrDelivery
        fields = ["id", "batch", "destination", "seq", "idempotency_key", "message_id", "message_timestamp", "format",
                  "household_count", "record_count", "body_bytes", "status", "attempt_count", "retry_budget_from",
                  "correlation_id", "last_reason", "households"]
        read_only_fields = ["id", "batch", "destination", "household_count", "record_count", "status", "attempt_count",
                            "retry_budget_from", "correlation_id", "last_reason"]
        extra_kwargs = {"idempotency_key": {"validators": []}, "message_id": {"validators": []}}


class InternalDeliveryStoreSerializer(serializers.Serializer):
    destination = serializers.IntegerField()
    deliveries = InternalDeliverySerializer(many=True)


class InternalAttemptResultSerializer(serializers.Serializer):
    outcome = serializers.ChoiceField(choices=["ACCEPTED", "REJECTED", "UNCERTAIN", "FAILED", "RETRY"])
    final = serializers.BooleanField(default=False, help_text="RETRY only: retries used up, so the delivery is not sent.")
    http_status = serializers.IntegerField(required=False, allow_null=True)
    duration_ms = serializers.IntegerField(required=False, allow_null=True)
    error_code = serializers.CharField(required=False, allow_blank=True, allow_null=True, default="")
    reason = serializers.CharField(required=False, allow_blank=True, default="")
    ack = serializers.DictField(required=False, allow_null=True)
    response_excerpt = serializers.CharField(required=False, allow_null=True, allow_blank=True, default=None,
                                             help_text="The answer's body, redacted by the jobs engine")
