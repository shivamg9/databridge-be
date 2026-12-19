from rest_framework import generics

from apps.accounts.roles import Perm

from .models import AuditEntry
from .serializers import AuditEntrySerializer


class AuditListView(generics.ListAPIView):
    """The audit log, newest first. Filter with ?action=, ?target_id=, ?actor=."""

    serializer_class = AuditEntrySerializer
    required_permissions = {"GET": Perm.AUDIT_VIEW}

    def get_queryset(self):
        qs = AuditEntry.objects.all().order_by("-at", "-id")
        params = self.request.query_params
        if params.get("action"):
            qs = qs.filter(action=params["action"])
        if params.get("target_id"):
            qs = qs.filter(target_id=params["target_id"])
        if params.get("actor"):
            qs = qs.filter(actor_label__icontains=params["actor"])
        return qs
