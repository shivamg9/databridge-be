from datetime import timedelta

from django.utils import timezone

from apps.accounts.roles import Role
from apps.batches.models import Batch


def test_batches_are_paginated_8_per_page_newest_first(users, client_for, batch_factory):
    now = timezone.now()
    for i in range(10):
        batch_factory(file_name=f"file-{i}.xlsx", submitted_at=now - timedelta(minutes=i))
    batch_factory(file_name="test-batch", origin=Batch.Origin.TEST, submitted_at=now + timedelta(minutes=1))

    client = client_for(users[Role.READ_ONLY])
    first = client.get("/api/v1/batches/").json()
    assert first["count"] == 10 and first["pages"] == 2 and first["page_size"] == 8
    assert [b["file_name"] for b in first["results"]] == [f"file-{i}.xlsx" for i in range(8)]
    second = client.get("/api/v1/batches/?page=2").json()
    assert [b["file_name"] for b in second["results"]] == ["file-8.xlsx", "file-9.xlsx"]


def test_batch_detail_and_timeline(users, client_for, batch_factory):
    from apps.batches.status import Actor, transition

    batch = batch_factory()
    transition(batch.pk, "LANDED", Actor(service="databridge-jobs"))
    client = client_for(users[Role.OPERATOR])
    detail = client.get(f"/api/v1/batches/{batch.pk}/").json()
    assert detail["status"] == "LANDED" and detail["status_label"] == "Checking"
    events = client.get(f"/api/v1/batches/{batch.pk}/events/").json()["results"]
    assert events[0]["to_status"] == "LANDED"
