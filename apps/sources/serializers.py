from rest_framework import serializers

from .models import Destination, Mapping, Source


class SourceSerializer(serializers.ModelSerializer):
    current_mapping_version = serializers.SerializerMethodField()

    class Meta:
        model = Source
        fields = ["id", "code", "name", "kind", "description", "enabled", "display_order", "config",
                  "current_mapping_version", "updated_at"]
        read_only_fields = ["id", "current_mapping_version", "updated_at"]

    def get_current_mapping_version(self, obj: Source) -> int | None:
        m = obj.current_mapping
        return m.version if m else None


class DestinationSerializer(serializers.ModelSerializer):
    class Meta:
        model = Destination
        fields = ["id", "code", "name", "connector_type", "endpoint", "enabled", "config", "updated_at"]
        read_only_fields = ["id", "updated_at"]

    def validate_config(self, value):
        # Credentials are referenced, never stored.
        auth = value.get("auth") or {}
        for key in auth:
            if key not in {"type", "token_env", "vault_ref", "header", "connection_id"}:
                raise serializers.ValidationError("config.auth may only name where the secret is kept, never hold it.")
        return value


class MappingSummarySerializer(serializers.ModelSerializer):
    source_code = serializers.CharField(source="source.code", read_only=True)
    field_count = serializers.SerializerMethodField()

    class Meta:
        model = Mapping
        fields = ["id", "source", "source_code", "version", "status", "note", "field_count", "created_at", "published_at"]
        read_only_fields = fields

    def get_field_count(self, obj: Mapping) -> int:
        return len((obj.config or {}).get("fields", []))


class MappingSerializer(MappingSummarySerializer):
    class Meta(MappingSummarySerializer.Meta):
        fields = MappingSummarySerializer.Meta.fields + ["config"]
        read_only_fields = fields
