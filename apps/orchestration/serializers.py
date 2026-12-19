from rest_framework import serializers

from .models import JobRun


class JobRunSerializer(serializers.ModelSerializer):
    class Meta:
        model = JobRun
        fields = ["batch", "dag_id", "run_id", "state", "started", "ended", "last_error", "created_at", "updated_at"]
        read_only_fields = ["created_at", "updated_at"]


class JobRunUpdateSerializer(serializers.ModelSerializer):
    class Meta:
        model = JobRun
        fields = ["state", "started", "ended", "last_error"]


class BatchHashSerializer(serializers.Serializer):
    stored = serializers.CharField(allow_blank=True, help_text="Computed when the batch was checked (TRANSFORMED).")
    current = serializers.CharField(allow_blank=True, help_text="Computed now over the staged households.")
    households = serializers.IntegerField()
    matches = serializers.BooleanField()


class ReconcileResultSerializer(serializers.Serializer):
    checked = serializers.IntegerField()
    started = serializers.ListField(child=serializers.CharField(), help_text="Batches whose cct_load was handed to Airflow.")
    failed = serializers.ListField(child=serializers.CharField(), help_text="Batches the jobs engine still could not take.")
