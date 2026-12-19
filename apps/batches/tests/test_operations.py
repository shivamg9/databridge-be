"""Scheduled operations: retention (what is due, purge reports, files) and the automatic retry of deliveries that
never reached the destination."""

from datetime import timedelta

import pytest
from django.utils import timezone

from apps.audit.models import AuditEntry
from apps.batches import operations
from apps.batches.models import Batch, NsrDelivery

from .test_deliveries import destination, packed, result, start, store  # noqa: F401 (fixtures)


def ended(batch_factory, status, days_ago, **kw):
    b = batch_factory(status, **kw)
    Batch.objects.filter(pk=b.pk).update(status_changed_at=timezone.now() - timedelta(days=days_ago), file_key=f"k/{b.pk}.csv")
    return Batch.objects.get(pk=b.pk)


def test_only_ended_batches_past_their_retention_are_due(service_client, batch_factory):
    old = ended(batch_factory, "RECONCILED", 100)
    rejected = ended(batch_factory, "REJECTED", 40)  # staging (30 days) due, landing/rejects (90) not yet
    ended(batch_factory, "PARTIALLY_LOADED", 400)  # may still be sent: never due
    ended(batch_factory, "RECONCILED", 5)
    r = service_client.get("/internal/v1/retention/due/?limit=50")
    assert r.status_code == 200
    due = r.json()
    assert due["landing"] == {"days": 90, "batches": [str(old.pk)]}
    assert due["rejects"]["batches"] == [str(old.pk)]
    assert set(due["staging"]["batches"]) == {str(old.pk), str(rejected.pk)}


def test_a_purge_report_is_kept_once_audited_and_stops_the_batch_being_due(service_client, batch_factory):
    old = ended(batch_factory, "RECONCILED", 100)
    url = f"/internal/v1/batches/{old.pk}/purged/"
    r = service_client.post(url, {"what": "landing", "rows": 1000}, format="json")
    assert r.status_code == 200 and r.json()["changed"] is True
    again = service_client.post(url, {"what": "landing", "rows": 5}, format="json")
    assert again.json()["changed"] is False and again.json()["purged"]["landing"]["rows"] == 1000
    assert AuditEntry.objects.filter(action="RETENTION_PURGED", target_id=str(old.pk)).count() == 1
    assert service_client.get("/internal/v1/retention/due/").json()["landing"]["batches"] == []


def test_a_running_batch_cannot_be_reported_purged(service_client, batch_factory):
    b = batch_factory("LOADING")
    r = service_client.post(f"/internal/v1/batches/{b.pk}/purged/", {"what": "staging", "rows": 1}, format="json")
    assert r.status_code == 409


def test_files_are_deleted_by_the_backend_once(service_client, batch_factory, monkeypatch):
    deleted = []
    monkeypatch.setattr("apps.batches.filestore.delete", lambda key: deleted.append(key))
    old = ended(batch_factory, "STOPPED", 100)
    ended(batch_factory, "RECONCILED", 10)
    r = service_client.post("/internal/v1/retention/files/", {"limit": 10}, format="json")
    assert r.json() == {"purged": [str(old.pk)]} and deleted == [f"k/{old.pk}.csv"]
    b = Batch.objects.get(pk=old.pk)
    assert b.file_key == "" and "file" in b.purged
    assert service_client.post("/internal/v1/retention/files/", {}, format="json").json() == {"purged": []}


def test_retention_needs_the_service_token(client, db):
    assert client.get("/internal/v1/retention/due/").status_code in (401, 403)


@pytest.fixture
def partly(batch_factory, destination):  # noqa: F811
    return batch_factory("LOADING", destination=destination)


def test_auto_retry_picks_only_deliveries_that_never_reached_the_destination(service_client, partly, destination):  # noqa: F811
    ids = [d["id"] for d in store(service_client, partly, packed(partly, n=4), destination).json()]
    retry, fault, pending, never = ids
    start(service_client, retry)
    result(service_client, retry, outcome="RETRY", final=True, reason="NSIPA Registry is temporarily unavailable (HTTP 503)")
    start(service_client, fault)
    result(service_client, fault, outcome="FAILED", reason="HTTP 401")
    start(service_client, pending)
    result(service_client, pending, outcome="UNCERTAIN", reason="timeout")
    service_client.post(f"/internal/v1/deliveries/{never}/close/")  # the send step ended before it was attempted
    Batch.objects.filter(pk=partly.pk).update(status="PARTIALLY_LOADED")

    r = service_client.post("/internal/v1/deliveries/auto-retry/", {"max_rounds": 2, "limit": 10}, format="json")
    assert r.status_code == 200
    got = {d["id"] for d in r.json()["deliveries"]}
    assert got == {retry, never}
    assert r.json()["deliveries"][0]["connector_type"] == "nsipa_registry"
    statuses = dict(NsrDelivery.objects.filter(batch=partly).values_list("id", "status"))
    assert {str(k): v for k, v in statuses.items()} == {retry: "RESEND_REQUESTED", never: "RESEND_REQUESTED",
                                                        fault: "DELIVERY_FAILED", pending: "CONFIRMATION_PENDING"}
    assert AuditEntry.objects.filter(action="NSR_AUTO_RETRY").count() == 2
    # Already queued: a second call picks nothing.
    assert service_client.post("/internal/v1/deliveries/auto-retry/", {"max_rounds": 2}, format="json").json() == {"deliveries": []}


def test_auto_retry_stops_after_max_rounds(service_client, partly, destination):  # noqa: F811
    (d,) = [x["id"] for x in store(service_client, partly, packed(partly, n=1), destination).json()]
    Batch.objects.filter(pk=partly.pk).update(status="PARTIALLY_LOADED")
    for _ in range(2):
        start(service_client, d)
        result(service_client, d, outcome="RETRY", final=True, reason="503")
        assert len(operations.auto_retry(2, 10)) == 1
    start(service_client, d)
    result(service_client, d, outcome="RETRY", final=True, reason="503")
    assert operations.auto_retry(2, 10) == []
    assert NsrDelivery.objects.get(pk=d).auto_resends == 2


def test_auto_retry_leaves_a_batch_still_loading(service_client, partly, destination):  # noqa: F811
    (d,) = [x["id"] for x in store(service_client, partly, packed(partly, n=1), destination).json()]
    service_client.post(f"/internal/v1/deliveries/{d}/close/")
    assert operations.auto_retry(3, 10) == []
