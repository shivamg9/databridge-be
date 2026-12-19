"""Receiving a file: check it, stream it to the file store, record the batch, start cct_ingest.

A file whose checksum matches an earlier upload (one that was not stopped) is recorded and stopped at once; a file
that fails the upload checks is recorded and stopped too, so the operator sees why. Too-large files are refused
before anything is stored.
"""

from __future__ import annotations

import logging
import uuid
from dataclasses import dataclass

from django.conf import settings
from django.db import connection, transaction
from django.utils import timezone

from apps.orchestration.airflow import AirflowError, client, ingest_run_id
from apps.orchestration.models import JobRun
from apps.settings.service import get_setting
from apps.sources.models import Mapping, Source

from . import filestore
from .models import Batch, BatchEvent
from .status import Actor, Status, record_created, transition
from .upload import HEAD_BYTES, check_upload

log = logging.getLogger(__name__)
DEFAULT_TYPES = ["csv", "xlsx"]


class UploadRefused(Exception):
    def __init__(self, status: int, code: str, message: str):
        super().__init__(message)
        self.status, self.code, self.message = status, code, message


@dataclass
class Received:
    batch: Batch
    started: bool
    note: str = ""


def published_mapping(source: Source) -> Mapping | None:
    return source.mappings.filter(status=Mapping.Status.PUBLISHED).order_by("-version").first()


def repeat_message(earlier: Batch) -> str:
    who = earlier.submitted_by.email if earlier.submitted_by else "the system"
    return f"This file was already uploaded on {timezone.localtime(earlier.submitted_at):%Y-%m-%d} by {who} as batch {earlier.pk}."


def default_destination(source: Source):
    """The source's configured destination (config.destination, a code), else the only enabled destination."""
    from apps.sources.models import Destination

    code = (source.config or {}).get("destination")
    enabled = Destination.objects.filter(enabled=True)
    if code:
        return enabled.filter(code=code).first()
    found = list(enabled[:2])
    return found[0] if len(found) == 1 else None


def check_parent(parent_batch_id, source: Source) -> Batch | None:
    """A correction names the batch it corrects. That batch must exist and come from the same source."""
    if not parent_batch_id:
        return None
    parent = Batch.objects.filter(pk=parent_batch_id).exclude(origin=Batch.Origin.TEST).first()
    if parent is None:
        raise UploadRefused(422, "parent_not_found", "The batch this file corrects was not found.")
    if parent.source_id != source.pk:
        raise UploadRefused(422, "parent_other_source", "A correction must come from the same source as the batch it corrects.")
    return parent


def receive_upload(upload, source_code: str, user, parent_batch_id=None) -> Received:
    source = Source.objects.filter(code=source_code).first()
    if source is None or not source.enabled:
        raise UploadRefused(400, "source_unavailable", "This source does not exist or is disabled.")
    parent = check_parent(parent_batch_id, source)
    mapping = published_mapping(source)
    if mapping is None:
        raise UploadRefused(400, "no_mapping", "This source has no published field mapping.")
    max_bytes = int(get_setting("max_upload_mb")) * 1024 * 1024
    if upload.size > max_bytes:
        raise UploadRefused(413, "file_too_large", f"The file is larger than {max_bytes // 1048576} MB. Split it, or ask an administrator.")
    head = upload.read(HEAD_BYTES)
    upload.seek(0)
    types = (source.config or {}).get("accepted_types") or DEFAULT_TYPES
    check = check_upload(upload.name, upload.size, upload.content_type or "", head, types, max_bytes)
    actor = Actor(user=user, origin="console")
    batch_id = uuid.uuid4()
    key = ""
    checksum, size = "", upload.size
    if check.ok:
        key = f"{settings.FILE_STORE['prefix']}/{timezone.now():%Y-%m}/{batch_id}.{check.ext}"
        try:
            checksum, size = filestore.put_stream(key, upload, max_bytes, upload.content_type)
        except filestore.TooLarge:
            raise UploadRefused(413, "file_too_large", f"The file is larger than {max_bytes // 1048576} MB.") from None

    stop_reason = "" if check.ok else f"This file was refused. {check.failures}"
    with transaction.atomic():
        if checksum:
            # One upload of a given file at a time, so two at once cannot both pass the repeat check.
            with connection.cursor() as cur:
                cur.execute("SELECT pg_advisory_xact_lock(hashtext(%s))", [f"databridge-file:{checksum}"])
            earlier = (Batch.objects.select_related("submitted_by").filter(file_checksum=checksum)
                       .exclude(status=Status.STOPPED).exclude(origin=Batch.Origin.TEST).order_by("submitted_at").first())
            if earlier:
                stop_reason = repeat_message(earlier)
        batch = Batch.objects.create(
            id=batch_id, source=source, mapping=mapping, origin=Batch.Origin.UPLOAD, status=Status.RECEIVED,
            file_name=check.safe_name, file_checksum=checksum, file_size=size, file_key="" if stop_reason else key,
            submitted_by=user, stage_counts={"upload": {"bytes": size, "checks": check.checks}}, parent=parent,
            destination=default_destination(source),
        )
        created = {"file_name": check.safe_name, "file_size": size, "checksum": checksum}
        if parent:
            created["corrects"] = str(parent.pk)
        record_created(batch, actor, created)
        if stop_reason:
            transition(batch.pk, Status.STOPPED, Actor(service="databridge-be", origin="server"), reason=stop_reason)
            batch.refresh_from_db()
    if stop_reason:
        if key:
            try:
                filestore.delete(key)  # the batch and its checksum stay as the record of it
            except Exception:  # noqa: BLE001 - the retention job removes it later
                log.warning("could not remove refused upload %s", key)
        return Received(batch=batch, started=False, note=stop_reason)
    started, note = start_ingest(batch)
    return Received(batch=batch, started=started, note=note)


def start_ingest(batch: Batch) -> tuple[bool, str]:
    """Asks Airflow for run cct_ingest__<batch_id>. Safe to call again: Airflow refuses a second run with that ID."""
    dag_id = settings.AIRFLOW["ingest_dag_id"]
    run_id = ingest_run_id(batch.pk)
    job, _ = JobRun.objects.get_or_create(run_id=run_id, defaults={"batch": batch, "dag_id": dag_id})
    try:
        result = client().trigger(dag_id, run_id, {"batch_id": str(batch.pk)})
    except AirflowError as e:
        JobRun.objects.filter(pk=job.pk).update(state=JobRun.State.FAILED, last_error=str(e)[:2000], updated_at=timezone.now())
        BatchEvent.objects.create(batch=batch, kind=BatchEvent.Kind.STAGE, actor_label="databridge-be",
                                  detail={"stage": "start", "note": "The jobs engine could not be reached. Start it again from the batch page."})
        return False, "The file is stored, but the jobs engine could not be reached. Start it again from the batch page."
    if job.state in (JobRun.State.REQUESTED, JobRun.State.FAILED):
        JobRun.objects.filter(pk=job.pk).update(state=JobRun.State.QUEUED, last_error="", updated_at=timezone.now())
    if result.created:
        BatchEvent.objects.create(batch=batch, kind=BatchEvent.Kind.STAGE, actor_label="databridge-be",
                                  detail={"stage": "start", "note": f"Run {run_id} started", "run_id": run_id})
    return True, "" if result.created else "This batch was already started."
