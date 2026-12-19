from rest_framework import serializers

from .models import AuditEntry


class AuditEntrySerializer(serializers.ModelSerializer):
    class Meta:
        model = AuditEntry
        fields = ["id", "at", "actor_label", "role", "action", "target_type", "target_id", "outcome", "detail", "origin"]
        read_only_fields = fields
