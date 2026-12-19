from rest_framework import serializers


class SettingSerializer(serializers.Serializer):
    key = serializers.CharField(read_only=True)
    label = serializers.CharField(read_only=True)
    description = serializers.CharField(read_only=True)
    type = serializers.CharField(read_only=True)
    min = serializers.FloatField(read_only=True, allow_null=True)
    max = serializers.FloatField(read_only=True, allow_null=True)
    default = serializers.JSONField(read_only=True)
    value = serializers.JSONField(read_only=True)
    updated_at = serializers.DateTimeField(read_only=True, allow_null=True)
    updated_by = serializers.CharField(read_only=True, allow_null=True)


class SettingChangeSerializer(serializers.Serializer):
    value = serializers.JSONField()
    reason = serializers.CharField(min_length=10, max_length=500)
