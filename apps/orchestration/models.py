from django.db import models


class JobRun(models.Model):
    """One Airflow DAG run for a batch. run_id is deterministic (e.g. cct_ingest__<batch_id>), so the
    same run is never started twice."""

    class State(models.TextChoices):
        REQUESTED = "REQUESTED", "Requested"
        QUEUED = "QUEUED", "Queued"
        RUNNING = "RUNNING", "Running"
        SUCCESS = "SUCCESS", "Succeeded"
        FAILED = "FAILED", "Failed"
        # Airflow could not be asked to start the run. Retried by the console button or the reconciler.
        TRIGGER_FAILED = "TRIGGER_FAILED", "Could not start"

    batch = models.ForeignKey("batches.Batch", on_delete=models.PROTECT, related_name="job_runs")
    dag_id = models.CharField(max_length=250)
    run_id = models.CharField(max_length=250, unique=True)
    state = models.CharField(max_length=20, choices=State.choices, default=State.REQUESTED)
    started = models.DateTimeField(null=True, blank=True)
    ended = models.DateTimeField(null=True, blank=True)
    last_error = models.TextField(blank=True)
    created_at = models.DateTimeField(auto_now_add=True)
    updated_at = models.DateTimeField(auto_now=True)

    class Meta:
        db_table = "job_run"
        ordering = ["-created_at"]
        indexes = [models.Index(fields=["batch", "dag_id"], name="job_run_batch_dag_idx"),
                   # cct_trigger_reconciler: runs of one DAG by state, every few minutes.
                   models.Index(fields=["dag_id", "state"], name="job_run_dag_state_idx")]
