from django.db import transaction
from django.shortcuts import get_object_or_404
from drf_spectacular.types import OpenApiTypes
from drf_spectacular.utils import extend_schema
from rest_framework import generics
from rest_framework.exceptions import NotFound
from rest_framework.views import APIView

from apps.accounts.roles import Perm
from apps.audit.service import audit

from .models import Destination, Mapping, Source
from .serializers import DestinationSerializer, MappingSerializer, MappingSummarySerializer, SourceSerializer


class AuditedSaveMixin:
    audit_create: str = ""
    audit_update: str = ""
    target_type: str = ""

    @transaction.atomic
    def perform_create(self, serializer):
        obj = serializer.save(updated_by=self.request.user)
        audit(self.audit_create, actor=self.request.user, target_type=self.target_type, target_id=obj.code,
              detail={"fields": sorted(serializer.validated_data)})

    @transaction.atomic
    def perform_update(self, serializer):
        obj = serializer.save(updated_by=self.request.user)
        audit(self.audit_update, actor=self.request.user, target_type=self.target_type, target_id=obj.code,
              detail={"fields": sorted(serializer.validated_data)})


class SourceListView(AuditedSaveMixin, generics.ListCreateAPIView):
    queryset = Source.objects.all()
    serializer_class = SourceSerializer
    required_permissions = {"GET": Perm.VIEW, "POST": Perm.SOURCE_EDIT}
    audit_create, target_type = "SOURCE_CREATED", "source"


class SourceDetailView(AuditedSaveMixin, generics.RetrieveUpdateAPIView):
    queryset = Source.objects.all()
    serializer_class = SourceSerializer
    required_permissions = {"GET": Perm.VIEW, "PATCH": Perm.SOURCE_EDIT}
    http_method_names = ["get", "patch", "head", "options"]
    audit_update, target_type = "SOURCE_UPDATED", "source"


class DestinationListView(AuditedSaveMixin, generics.ListCreateAPIView):
    queryset = Destination.objects.all()
    serializer_class = DestinationSerializer
    required_permissions = {"GET": Perm.VIEW, "POST": Perm.DESTINATION_EDIT}
    audit_create, target_type = "DESTINATION_CREATED", "destination"


class DestinationDetailView(AuditedSaveMixin, generics.RetrieveUpdateAPIView):
    queryset = Destination.objects.all()
    serializer_class = DestinationSerializer
    required_permissions = {"GET": Perm.VIEW, "PATCH": Perm.DESTINATION_EDIT}
    http_method_names = ["get", "patch", "head", "options"]
    audit_update, target_type = "DESTINATION_UPDATED", "destination"


class MappingListView(generics.ListAPIView):
    serializer_class = MappingSummarySerializer
    required_permissions = {"GET": Perm.VIEW}

    def get_queryset(self):
        qs = Mapping.objects.select_related("source").order_by("-created_at", "-id")
        if self.request.query_params.get("source"):
            qs = qs.filter(source__code=self.request.query_params["source"])
        return qs


class MappingDetailView(generics.RetrieveAPIView):
    queryset = Mapping.objects.select_related("source")
    serializer_class = MappingSerializer
    required_permissions = {"GET": Perm.VIEW}


class SourceSampleView(APIView):
    """A sample file for a source, built from its published mapping: template, valid, duplicates, schema-mismatch or
    malicious. All people in it are synthetic."""

    required_permissions = {"GET": Perm.BATCH_UPLOAD}

    @extend_schema(responses={(200, "application/vnd.openxmlformats-officedocument.spreadsheetml.sheet"): OpenApiTypes.BINARY})
    def get(self, request, code: str, kind: str):
        from django.http import HttpResponse

        from .samples import build

        source = get_object_or_404(Source, code=code)
        mapping = source.current_mapping
        if mapping is None:
            raise NotFound("This source has no published mapping.")
        try:
            name, data, ctype = build(mapping.config or {}, kind, source.code)
        except KeyError:
            raise NotFound("No such sample.") from None
        response = HttpResponse(data, content_type=ctype)
        response["Content-Disposition"] = f'attachment; filename="{name}"'
        return response
