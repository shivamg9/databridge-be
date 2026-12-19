from django.http import FileResponse
from drf_spectacular.types import OpenApiTypes
from drf_spectacular.utils import OpenApiResponse, extend_schema
from rest_framework import generics, status
from rest_framework.parsers import MultiPartParser
from rest_framework.response import Response
from rest_framework.views import APIView

from apps.accounts.roles import Perm
from apps.audit.service import audit
from apps.common.exceptions import Conflict

from .approval import decide, start_load
from .ingest import UploadRefused, receive_upload, start_ingest
from .models import Batch, BatchEvent
from . import deliveries
from .models import NsrDelivery
from .serializers import (
    DeliveryActionResultSerializer,
    DeliveryDetailSerializer,
    DeliverySerializer,
    MarkReceivedSerializer,
    SendAgainSerializer,
    ApprovalViewSerializer,
    DecisionRequestSerializer,
    DecisionResultSerializer,
    BatchDetailSerializer,
    BatchEventSerializer,
    BatchSerializer,
    StartResultSerializer,
    UploadRequestSerializer,
    UploadResultSerializer,
)
from .status import Actor, Status


class BatchListView(generics.ListAPIView):
    """Batches, newest first. Filter with ?status=. Connection-test batches are left out."""

    serializer_class = BatchSerializer
    required_permissions = {"GET": Perm.VIEW}

    def get_queryset(self):
        qs = (Batch.objects.select_related("source", "submitted_by", "decided_by")
              .exclude(origin=Batch.Origin.TEST).order_by("-submitted_at", "-id"))
        status_filter = self.request.query_params.get("status")
        if status_filter:
            qs = qs.filter(status__in=status_filter.split(","))
        return qs


class BatchDetailView(generics.RetrieveAPIView):
    """One batch: stage counts, the stage timeline and the reject reasons grouped by rule."""

    queryset = Batch.objects.select_related("source", "submitted_by", "decided_by", "mapping")
    serializer_class = BatchDetailSerializer
    required_permissions = {"GET": Perm.VIEW}


class BatchEventListView(generics.ListAPIView):
    """The batch timeline, newest first."""

    serializer_class = BatchEventSerializer
    required_permissions = {"GET": Perm.VIEW}

    def get_queryset(self):
        return BatchEvent.objects.filter(batch_id=self.kwargs["pk"]).order_by("-at", "-id")


class UploadView(APIView):
    """Upload a CSV or XLSX file for a source. The file is checked and stored, a batch is created and cct_ingest is
    started. A file that matches an earlier upload, or fails the checks, is recorded as a stopped batch."""

    parser_classes = [MultiPartParser]
    required_permissions = {"POST": Perm.BATCH_UPLOAD}

    @extend_schema(request={"multipart/form-data": UploadRequestSerializer},
                   responses={201: UploadResultSerializer, 400: OpenApiResponse(description="Refused"),
                              413: OpenApiResponse(description="File too large"),
                              422: OpenApiResponse(description="The batch it corrects was not found or is from another source")})
    def post(self, request):
        data = UploadRequestSerializer(data=request.data)
        data.is_valid(raise_exception=True)
        try:
            received = receive_upload(data.validated_data["file"], data.validated_data["source"], request.user,
                                      data.validated_data.get("parent_batch_id"))
        except UploadRefused as e:
            audit("UPLOAD_REFUSED", actor=request.user, target_type="source", target_id=data.validated_data["source"],
                  detail={"code": e.code, "reason": e.message})
            return Response({"detail": e.message, "code": e.code}, status=e.status)
        audit("UPLOAD_RECEIVED", actor=request.user, target_type="batch", target_id=str(received.batch.pk),
              detail={"file_name": received.batch.file_name, "file_size": received.batch.file_size,
                      "status": received.batch.status, "started": received.started})
        body = UploadResultSerializer({"batch": received.batch, "started": received.started, "note": received.note}).data
        return Response(body, status=status.HTTP_201_CREATED)


class StartIngestView(APIView):
    """Start cct_ingest again for a received batch whose start did not reach the jobs engine. Never starts a second run."""

    required_permissions = {"POST": Perm.BATCH_UPLOAD}

    @extend_schema(request=None, responses={200: StartResultSerializer})
    def post(self, request, pk):
        batch = generics.get_object_or_404(Batch, pk=pk)
        if batch.status != Status.RECEIVED or not batch.file_key:
            raise Conflict("Only a received batch with a stored file can be started.", code="not_startable")
        started, note = start_ingest(batch)
        audit("INGEST_STARTED", actor=request.user, target_type="batch", target_id=str(batch.pk), detail={"started": started})
        return Response({"started": started, "note": note})


class RejectsDownloadView(APIView):
    """The held rows of a batch as XLSX, in the template layout, with the reason per row."""

    required_permissions = {"GET": Perm.BATCH_UPLOAD}

    @extend_schema(responses={(200, "application/vnd.openxmlformats-officedocument.spreadsheetml.sheet"): OpenApiTypes.BINARY})
    def get(self, request, pk):
        from .report import rejects_workbook

        batch = generics.get_object_or_404(Batch.objects.select_related("mapping"), pk=pk)
        audit("REJECTS_DOWNLOADED", actor=request.user, target_type="batch", target_id=str(batch.pk))
        name = f"rejects-{str(batch.pk)[:8]}-{(batch.file_name or 'batch').rsplit('.', 1)[0]}.xlsx"
        return FileResponse(rejects_workbook(batch), as_attachment=True, filename=name,
                            content_type="application/vnd.openxmlformats-officedocument.spreadsheetml.sheet")


class ApprovalListView(generics.ListAPIView):
    """Checked batches waiting for a decision, newest first."""

    serializer_class = BatchSerializer
    required_permissions = {"GET": Perm.VIEW}

    def get_queryset(self):
        return (Batch.objects.select_related("source", "submitted_by", "decided_by")
                .filter(status=Status.PENDING_APPROVAL).exclude(origin=Batch.Origin.TEST).order_by("-submitted_at", "-id"))


class ApprovalView(APIView):
    """GET: what the approver sees of one batch, with a masked sample. POST: the decision.

    APPROVE needs another person than the one who sent the batch (403) and households unchanged since the checks
    (409). RETURN needs a route (WRONG_FILE or BAD_VALUES) and a reason, and is final for the batch. A batch that is
    no longer awaiting approval gives 409, so a second click does nothing."""

    required_permissions = {"GET": Perm.VIEW, "POST": Perm.BATCH_APPROVE}

    @extend_schema(responses={200: ApprovalViewSerializer})
    def get(self, request, pk):
        from .review import approver_view

        batch = generics.get_object_or_404(
            Batch.objects.select_related("source", "submitted_by", "decided_by", "mapping"), pk=pk)
        return Response(ApprovalViewSerializer({"batch": batch, **approver_view(batch, request.user)}).data)

    @extend_schema(request=DecisionRequestSerializer,
                   responses={200: DecisionResultSerializer, 403: OpenApiResponse(description="You sent this batch"),
                              409: OpenApiResponse(description="Already decided, nothing to load, or the households changed")})
    def post(self, request, pk):
        data = DecisionRequestSerializer(data=request.data)
        data.is_valid(raise_exception=True)
        v = data.validated_data
        result = decide(pk, request.user, v["decision"], route=v.get("route", ""), reason=v.get("reason", ""))
        return Response(DecisionResultSerializer(
            {"batch": result.batch, "load_started": result.started, "note": result.note}).data)


class StartLoadView(APIView):
    """Hand cct_load to Airflow again for an approved batch whose trigger did not get through. Never starts a second
    run: the run ID is cct_load__<batch_id>."""

    required_permissions = {"POST": Perm.SEND_START}

    @extend_schema(request=None, responses={200: StartResultSerializer})
    def post(self, request, pk):
        batch = generics.get_object_or_404(Batch, pk=pk)
        started, note = start_load(batch, Actor(user=request.user, origin="console"))
        return Response({"started": started, "note": note})


class DeliveryListView(generics.ListAPIView):
    """Send History: every message to a destination, newest first. Filter with ?batch= and ?status=."""

    serializer_class = DeliverySerializer
    required_permissions = {"GET": Perm.VIEW}

    def get_queryset(self):
        qs = (NsrDelivery.objects.select_related("batch", "destination").prefetch_related("households")
              .order_by("-created_at", "-seq"))
        batch = self.request.query_params.get("batch")
        if batch:
            qs = qs.filter(batch_id=batch)
        status_filter = self.request.query_params.get("status")
        if status_filter:
            qs = qs.filter(status__in=status_filter.split(","))
        return qs


class DeliveryDetailView(generics.RetrieveAPIView):
    """One message with every attempt. The payload is never returned."""

    queryset = NsrDelivery.objects.select_related("batch", "destination").prefetch_related("households")
    serializer_class = DeliveryDetailSerializer
    required_permissions = {"GET": Perm.VIEW}


class DeliverySendAgainView(APIView):
    """Send again manually: for a message awaiting confirmation (after checking the NSIPA Registry did not receive
    it) or not sent. The jobs engine sends it once more, with the same message ID."""

    required_permissions = {"POST": Perm.SEND_START}

    @extend_schema(request=SendAgainSerializer, responses={200: DeliveryActionResultSerializer})
    def post(self, request, pk):
        body = SendAgainSerializer(data=request.data)
        body.is_valid(raise_exception=True)
        d, started, note = deliveries.send_again(pk, request.user, **body.validated_data)
        return Response(DeliveryActionResultSerializer({"delivery": d, "started": started, "note": note}).data)


class DeliveryMarkReceivedView(APIView):
    """Mark as received: the NSIPA Registry confirmed it has the households of a message awaiting confirmation."""

    required_permissions = {"POST": Perm.SEND_START}

    @extend_schema(request=MarkReceivedSerializer, responses={200: DeliveryActionResultSerializer})
    def post(self, request, pk):
        body = MarkReceivedSerializer(data=request.data)
        body.is_valid(raise_exception=True)
        d, started, note = deliveries.mark_received(pk, request.user, **body.validated_data)
        return Response(DeliveryActionResultSerializer({"delivery": d, "started": started, "note": note}).data)
