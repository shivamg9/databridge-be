"""Internal API (/internal/v1/) for databridge-jobs: read configuration, change a batch status,
report stage counts, save checkpoints and job-run state. Every write is safe to repeat."""

from django.db import transaction
from django.shortcuts import get_object_or_404
from drf_spectacular.openapi import AutoSchema
from drf_spectacular.utils import extend_schema
from rest_framework import generics, status
from rest_framework import serializers as drf_serializers
from rest_framework.exceptions import NotFound
from rest_framework.response import Response
from rest_framework.views import APIView

from apps.batches import batch_hash, deliveries, operations
from apps.batches.approval import reconcile_load_triggers
from apps.batches.models import Batch, BatchCheckpoint, BatchEvent
from apps.batches.models import NsrDelivery
from apps.batches.serializers import (
    InternalAttemptResultSerializer,
    InternalDeliverySerializer,
    InternalDeliveryStoreSerializer,
    BatchSerializer,
    CheckpointSerializer,
    InternalBatchSerializer,
    StatusChangeResultSerializer,
    StatusChangeSerializer,
)
from apps.batches.status import Actor, transition
from apps.settings.service import values as setting_values
from apps.sources.models import Destination, Source
from apps.sources.serializers import DestinationSerializer, MappingSerializer

from .auth import IsService, ServiceTokenAuthentication
from .models import JobRun
from .serializers import BatchHashSerializer, JobRunSerializer, JobRunUpdateSerializer, ReconcileResultSerializer

SERVICE_SECURITY = [{"serviceToken": []}]


class InternalAutoSchema(AutoSchema):
    def get_operation_id(self):
        return "internal_" + super().get_operation_id()


class InternalView:
    authentication_classes = [ServiceTokenAuthentication]
    permission_classes = [IsService]
    pagination_class = None
    schema = InternalAutoSchema()


def service_actor(request) -> Actor:
    return Actor(service=request.user.name, origin="jobs")


@extend_schema(tags=["internal"], auth=SERVICE_SECURITY)
class InternalDestinationListView(InternalView, generics.ListAPIView):
    serializer_class = DestinationSerializer

    def get_queryset(self):
        return Destination.objects.filter(enabled=True).order_by("name")


@extend_schema(tags=["internal"], auth=SERVICE_SECURITY)
class InternalSourceMappingView(InternalView, APIView):
    """The published mapping of a source (by code)."""

    @extend_schema(responses=MappingSerializer)
    def get(self, request, code: str):
        source = get_object_or_404(Source, code=code)
        mapping = source.current_mapping
        if mapping is None:
            raise NotFound("This source has no published mapping.")
        return Response(MappingSerializer(mapping).data)


@extend_schema(tags=["internal"], auth=SERVICE_SECURITY)
class InternalSettingsView(InternalView, APIView):
    @extend_schema(responses={200: {"type": "object", "additionalProperties": True}})
    def get(self, request):
        return Response(setting_values())


@extend_schema(tags=["internal"], auth=SERVICE_SECURITY)
class InternalBatchDetailView(InternalView, generics.RetrieveAPIView):
    queryset = Batch.objects.select_related("source", "submitted_by", "decided_by")
    serializer_class = InternalBatchSerializer


@extend_schema(tags=["internal"], auth=SERVICE_SECURITY)
class InternalBatchMappingView(InternalView, APIView):
    """The mapping version this batch was received with (not necessarily the latest)."""

    @extend_schema(responses=MappingSerializer)
    def get(self, request, pk):
        batch = get_object_or_404(Batch.objects.select_related("mapping"), pk=pk)
        if batch.mapping is None:
            raise NotFound("This batch has no mapping.")
        return Response(MappingSerializer(batch.mapping).data)


@extend_schema(tags=["internal"], auth=SERVICE_SECURITY)
class InternalBatchStatusView(InternalView, APIView):
    """Change a batch status. 409 if the transition table does not allow it; the current status is a no-op."""

    @extend_schema(request=StatusChangeSerializer, responses={200: StatusChangeResultSerializer})
    def post(self, request, pk):
        body = StatusChangeSerializer(data=request.data)
        body.is_valid(raise_exception=True)
        data = body.validated_data
        result = transition(pk, data["to"], service_actor(request), reason=data["reason"],
                            stage_counts=data["stage_counts"], detail=data["detail"])
        return Response({"changed": result.changed, "from_status": result.from_status,
                         "batch": BatchSerializer(result.batch).data})


@extend_schema(tags=["internal"], auth=SERVICE_SECURITY)
class InternalStageReportView(InternalView, APIView):
    """Report stage counts without changing the status (progress while a step runs)."""

    @extend_schema(request={"application/json": {"type": "object", "properties": {
        "stage": {"type": "string"}, "counts": {"type": "object"}}, "required": ["stage", "counts"]}},
        responses={204: None})
    def post(self, request, pk):
        stage, counts = request.data.get("stage"), request.data.get("counts")
        if not isinstance(stage, str) or not isinstance(counts, dict):
            return Response({"detail": "stage (text) and counts (object) are required.", "code": "invalid"}, status=400)
        with transaction.atomic():
            batch = Batch.objects.select_for_update().filter(pk=pk).first()
            if batch is None:
                raise NotFound("Batch not found.")
            batch.stage_counts = {**(batch.stage_counts or {}), stage: counts}
            batch.save(update_fields=["stage_counts"])
            BatchEvent.objects.create(batch=batch, kind=BatchEvent.Kind.STAGE, actor_label=request.user.name,
                                      detail={"stage": stage, "counts": counts})
        return Response(status=status.HTTP_204_NO_CONTENT)


@extend_schema(tags=["internal"], auth=SERVICE_SECURITY)
class InternalCheckpointView(InternalView, APIView):
    """Read or save the last chunk done for one batch and step."""

    @extend_schema(responses=CheckpointSerializer)
    def get(self, request, pk, step: str):
        get_object_or_404(Batch, pk=pk)
        cp = BatchCheckpoint.objects.filter(batch_id=pk, step=step).first()
        if cp is None:
            return Response({"step": step, "last_chunk_done": -1, "detail": {}, "updated_at": None})
        return Response(CheckpointSerializer(cp).data)

    @extend_schema(request=CheckpointSerializer, responses=CheckpointSerializer)
    def put(self, request, pk, step: str):
        get_object_or_404(Batch, pk=pk)
        body = CheckpointSerializer(data=request.data)
        body.is_valid(raise_exception=True)
        cp, _ = BatchCheckpoint.objects.update_or_create(
            batch_id=pk, step=step,
            defaults={"last_chunk_done": body.validated_data["last_chunk_done"],
                      "detail": body.validated_data.get("detail", {})},
        )
        return Response(CheckpointSerializer(cp).data)


@extend_schema(tags=["internal"], auth=SERVICE_SECURITY)
class InternalJobRunView(InternalView, APIView):
    """Read or update the state of one DAG run (by run_id)."""

    @extend_schema(responses=JobRunSerializer)
    def get(self, request, run_id: str):
        return Response(JobRunSerializer(get_object_or_404(JobRun, run_id=run_id)).data)

    @extend_schema(request=JobRunUpdateSerializer, responses=JobRunSerializer)
    def patch(self, request, run_id: str):
        run = get_object_or_404(JobRun, run_id=run_id)
        body = JobRunUpdateSerializer(run, data=request.data, partial=True)
        body.is_valid(raise_exception=True)
        body.save()
        return Response(JobRunSerializer(run).data)


@extend_schema(tags=["internal"], auth=SERVICE_SECURITY)
class InternalBatchHashView(InternalView, APIView):
    """The batch hash stored when the batch was checked, and the hash of what is staged now. cct_load checks
    `matches` before it sends anything."""

    @extend_schema(responses=BatchHashSerializer)
    def get(self, request, pk):
        batch = get_object_or_404(Batch, pk=pk)
        current, households = batch_hash.compute(batch.pk, batch_hash.chunk_rows_for(batch))
        return Response({"stored": batch.batch_hash, "current": current, "households": households,
                         "matches": bool(batch.batch_hash) and current == batch.batch_hash})


@extend_schema(tags=["internal"], auth=SERVICE_SECURITY)
class InternalLoadTriggerReconcileView(InternalView, APIView):
    """Hand cct_load to Airflow for approved batches whose trigger never got through (called every few minutes by
    cct_trigger_reconciler). Never starts a second run: the run ID is cct_load__<batch_id>."""

    @extend_schema(request=None, responses=ReconcileResultSerializer)
    def post(self, request):
        return Response(reconcile_load_triggers(service_actor(request)))



class _DeliveryListQuery(drf_serializers.Serializer):
    light = drf_serializers.BooleanField(required=False, default=False)
    status = drf_serializers.CharField(required=False, allow_blank=True)


@extend_schema(tags=["internal"], auth=SERVICE_SECURITY)
class InternalBatchDeliveriesView(InternalView, APIView):
    """GET: the batch's deliveries in order. PUT: store the packed deliveries once (a repeat with the same households
    returns what is stored; different households give 409)."""

    @extend_schema(parameters=[_DeliveryListQuery], responses=InternalDeliverySerializer(many=True))
    def get(self, request, pk):
        """?light=true: id, seq, status and counts only (no households), for batches with thousands of messages."""
        get_object_or_404(Batch, pk=pk)
        q = _DeliveryListQuery(data=request.query_params)
        q.is_valid(raise_exception=True)
        qs = NsrDelivery.objects.filter(batch_id=pk).order_by("seq")
        if q.validated_data.get("status"):
            qs = qs.filter(status__in=q.validated_data["status"].split(","))
        if q.validated_data.get("light"):
            rows = list(qs.values("id", "seq", "status", "household_count", "record_count", "correlation_id"))
            return Response([{**r, "id": str(r["id"])} for r in rows])
        return Response(InternalDeliverySerializer(qs.prefetch_related("households"), many=True).data)

    @extend_schema(request=InternalDeliveryStoreSerializer, responses=InternalDeliverySerializer(many=True))
    def put(self, request, pk):
        """Store a page of packed deliveries (any number of pages); returns that page as stored."""
        batch = get_object_or_404(Batch, pk=pk)
        body = InternalDeliveryStoreSerializer(data=request.data)
        body.is_valid(raise_exception=True)
        made, created = deliveries.store(batch, body.validated_data["destination"], body.validated_data["deliveries"])
        qs = NsrDelivery.objects.filter(pk__in=[d.pk for d in made]).prefetch_related("households").order_by("seq")
        return Response(InternalDeliverySerializer(qs, many=True).data, status=201 if created else 200)


@extend_schema(tags=["internal"], auth=SERVICE_SECURITY)
class InternalBatchDeliverySummaryView(InternalView, APIView):
    """Counts for reconciliation: deliveries and people by status, and the deliveries not received."""

    @extend_schema(responses={200: {"type": "object"}})
    def get(self, request, pk):
        get_object_or_404(Batch, pk=pk)
        return Response(deliveries.summary(pk))


@extend_schema(tags=["internal"], auth=SERVICE_SECURITY)
class InternalDeliveryView(InternalView, APIView):
    @extend_schema(responses=InternalDeliverySerializer)
    def get(self, request, delivery_id):
        d = get_object_or_404(NsrDelivery.objects.prefetch_related("households"), pk=delivery_id)
        return Response(InternalDeliverySerializer(d).data)


def _delivery(d) -> Response:
    d = NsrDelivery.objects.prefetch_related("households").get(pk=d.pk)
    return Response(InternalDeliverySerializer(d).data)


@extend_schema(tags=["internal"], auth=SERVICE_SECURITY)
class InternalDeliveryAttemptStartView(InternalView, APIView):
    """Record that an attempt is about to leave (SENDING). 409 unless the delivery may be sent now."""

    @extend_schema(request=None, responses=InternalDeliverySerializer)
    def post(self, request, delivery_id):
        return _delivery(deliveries.attempt_start(delivery_id))


@extend_schema(tags=["internal"], auth=SERVICE_SECURITY)
class InternalDeliveryAttemptResultView(InternalView, APIView):
    """The answer to the attempt in progress, classified by the connector."""

    @extend_schema(request=InternalAttemptResultSerializer, responses=InternalDeliverySerializer)
    def post(self, request, delivery_id):
        body = InternalAttemptResultSerializer(data=request.data)
        body.is_valid(raise_exception=True)
        return _delivery(deliveries.attempt_result(delivery_id, **body.validated_data))


@extend_schema(tags=["internal"], auth=SERVICE_SECURITY)
class InternalDeliveryCloseView(InternalView, APIView):
    """The send step ended: SENDING becomes CONFIRMATION_PENDING, never-attempted becomes DELIVERY_FAILED."""

    @extend_schema(request=None, responses=InternalDeliverySerializer)
    def post(self, request, delivery_id):
        return _delivery(deliveries.close(delivery_id))


# ---- scheduled operations (cct_retention, cct_send_retry) ----------------------------------------------------------

class _LimitSerializer(drf_serializers.Serializer):
    limit = drf_serializers.IntegerField(min_value=1, max_value=10000, default=100)


class _PurgedSerializer(drf_serializers.Serializer):
    what = drf_serializers.ChoiceField(choices=["landing", "rejects", "staging"])
    rows = drf_serializers.IntegerField(min_value=0)


class _AutoRetrySerializer(drf_serializers.Serializer):
    max_rounds = drf_serializers.IntegerField(min_value=0, max_value=100)
    limit = drf_serializers.IntegerField(min_value=1, max_value=10000, default=100)


@extend_schema(tags=["internal"], auth=SERVICE_SECURITY)
class InternalRetentionDueView(InternalView, APIView):
    """Batches whose landing, rejects or staging rows are due for removal (ended at least N days ago, N from the
    retention settings, not purged yet). control and loaded are never listed."""

    @extend_schema(parameters=[_LimitSerializer], responses={200: {"type": "object"}})
    def get(self, request):
        body = _LimitSerializer(data=request.query_params)
        body.is_valid(raise_exception=True)
        return Response(operations.retention_due(body.validated_data["limit"]))


@extend_schema(tags=["internal"], auth=SERVICE_SECURITY)
class InternalBatchPurgedView(InternalView, APIView):
    """The jobs engine removed one store's rows of an ended batch. Safe to repeat: the first report is kept."""

    @extend_schema(request=_PurgedSerializer, responses={200: {"type": "object"}})
    def post(self, request, pk):
        body = _PurgedSerializer(data=request.data)
        body.is_valid(raise_exception=True)
        get_object_or_404(Batch, pk=pk)
        try:
            batch, changed = operations.record_purge(pk, body.validated_data["what"], body.validated_data["rows"])
        except ValueError as e:
            return Response({"detail": str(e), "code": "not_due"}, status=status.HTTP_409_CONFLICT)
        return Response({"purged": batch.purged, "changed": changed})


@extend_schema(tags=["internal"], auth=SERVICE_SECURITY)
class InternalRetentionFilesView(InternalView, APIView):
    """Delete the stored files that are due (only the backend writes the file store)."""

    @extend_schema(request=_LimitSerializer, responses={200: {"type": "object"}})
    def post(self, request):
        body = _LimitSerializer(data=request.data)
        body.is_valid(raise_exception=True)
        return Response({"purged": operations.purge_files(body.validated_data["limit"])})


@extend_schema(tags=["internal"], auth=SERVICE_SECURITY)
class InternalDeliveryAutoRetryView(InternalView, APIView):
    """Queue (RESEND_REQUESTED) the DELIVERY_FAILED deliveries that never reached the destination, at most
    max_rounds times each. Never touches CONFIRMATION_PENDING or a configuration fault."""

    @extend_schema(request=_AutoRetrySerializer, responses={200: {"type": "object"}})
    def post(self, request):
        body = _AutoRetrySerializer(data=request.data)
        body.is_valid(raise_exception=True)
        picked = operations.auto_retry(body.validated_data["max_rounds"], body.validated_data["limit"])
        return Response({"deliveries": [{"id": str(d.pk), "batch": str(d.batch_id), "connector_type": d.destination.connector_type,
                                         "round": d.auto_resends} for d in picked]})
